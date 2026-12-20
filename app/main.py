import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.core import duplicates
from app.core.auth import (
    cleanup_expired_tokens,
    count_users,
    create_user,
    decode_token,
    get_user_auth_state,
    is_token_revoked,
)
from app.core.body_limit import BodyLimitMiddleware
from app.core.limiter import limiter
from app.core.logging import RequestIdFilter, configure_logging, new_request_id
from app.core.migrations import run_migrations
from app.core.permissions import (
    check_permission,
    get_accessible_schemas,
    get_publishable_schemas,
    get_user_permissions,
)
from app.core.schema_loader import load_config, rule_warnings, validate_config
from app.core.table_manager import TableManager
from app.database import engine

configure_logging(settings.log_format, settings.debug)
logger = logging.getLogger(__name__)

_DEFAULT_SECRET_KEY = "change-me-in-production-use-a-long-random-string"  # nosec B105 — intentional placeholder; startup warns operators to change it


_MIN_PASSWORD_LENGTH = 12  # what the API requires for every later password


def _create_initial_admin(engine) -> None:
    """Create the admin from the settings, but only while there are no users."""
    if count_users(engine) != 0:
        return
    create_user(engine, settings.admin_username, settings.admin_password, is_admin=True)
    logger.info("Created initial admin user: %s", settings.admin_username)
    if len(settings.admin_password) < _MIN_PASSWORD_LENGTH:
        logger.error(
            "The initial admin was created with a weak password: ADMIN_PASSWORD is shorter "
            "than %d characters. Change the password in the Users page.",
            _MIN_PASSWORD_LENGTH,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.secret_key == _DEFAULT_SECRET_KEY:
        logger.error(
            "SECRET_KEY is set to the default placeholder value. "
            "JWTs can be trivially forged. Set SECRET_KEY in your .env file before deploying."
        )

    if not settings.secure_cookie:
        logger.warning(
            "SECURE_COOKIE is disabled. The session cookie will be transmitted without "
            "the Secure flag. Set SECURE_COOKIE=true for any non-localhost deployment over HTTPS."
        )

    # Validate database connectivity before accepting requests
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        logger.error("Cannot connect to the database: %s", exc)
        raise RuntimeError(f"Database connection failed at startup: {exc}") from exc

    tm = TableManager(engine)

    # _system schema must exist before Alembic can write its version table into it.
    with engine.connect() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS _system"))
        conn.commit()

    # Apply any pending _system schema migrations (creates tables on first run).
    run_migrations(engine)

    # Runtime cleanup: expired JWT blocklist entries and used/expired reset tokens.
    cleanup_expired_tokens(engine)

    # Register the audit_log table in SQLAlchemy metadata so it can be queried.
    tm._ensure_audit_log_table()
    tm.metadata.create_all(engine)

    # Warn if ADMIN_USERNAME is set but ADMIN_PASSWORD is not — no admin will be created.
    if settings.admin_username and not settings.admin_password:
        logger.warning(
            "ADMIN_USERNAME is set but ADMIN_PASSWORD is empty. "
            "No initial admin user will be created. Set ADMIN_PASSWORD to create one."
        )

    # Auto-create first admin if credentials are configured and no users exist
    if settings.admin_username and settings.admin_password:
        _create_initial_admin(engine)

    app.state.table_manager = tm
    app.state.app_config = {}

    config_path = Path(settings.config_file)
    if config_path.exists():
        try:
            config = load_config(str(config_path))
            errors = validate_config(config)
            for warning in rule_warnings(config):
                logger.warning("Config warning: %s", warning)
            if errors:
                for e in errors:
                    logger.warning("Config validation: %s", e)
            else:
                tm.sync_schema(config)
                app.state.app_config = config
                logger.info("Loaded config from %s", config_path)
                duplicates.start_auto_rescan(engine, config)
        except Exception as exc:
            logger.warning("Failed to load config: %s", exc)
    else:
        logger.info(
            "No config file found at %s. Serving empty schema.", config_path
        )

    yield

    engine.dispose()


app = FastAPI(
    title="miniMDM",
    description="A minimal lightweight Master Data Management application",
    version=settings.app_version,
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
# Added first, so it is innermost: unauthenticated requests are turned away without
# reading their body, and a 413 still gets the security headers and request ID.
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(SlowAPIMiddleware)

app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")
templates.env.policies["json.dumps_kwargs"] = {"sort_keys": False}


def _can_review_pending(request: Request) -> bool:
    """Whether the top bar shows the Pending link: admins and users who can publish somewhere."""
    user = getattr(request.state, "current_user", None)
    if not user:
        return False
    if user.get("is_admin"):
        return True
    engine = request.app.state.table_manager.engine
    return bool(get_publishable_schemas(engine, user["user_id"]))


templates.env.globals["can_review_pending"] = _can_review_pending


def _writable_schemas(request: Request) -> Optional[set]:
    """Schemas the user may write to; None means all of them (admin), empty means none."""
    user = getattr(request.state, "current_user", None)
    if not user:
        return set()
    if user.get("is_admin"):
        return None
    engine = request.app.state.table_manager.engine
    return {p["schema_name"] for p in get_user_permissions(engine, user["user_id"])
            if p["can_write"]}


def _duplicate_review_objects(request: Request) -> list[dict]:
    """Objects with duplicate rules in schemas the user may review (write access).

    Each entry carries what the Duplicates page needs to draw its section: the columns to
    show (the first few attributes plus every attribute a rule uses) and the rules.
    """
    writable = _writable_schemas(request)
    if writable is not None and not writable:
        return []
    tm = request.app.state.table_manager
    objects = []
    for schema_name in tm.list_schemas():
        if writable is not None and schema_name not in writable:
            continue
        for meta in tm.list_objects(schema_name):
            obj_config = tm.get_object_config(schema_name, meta["key"]) or {}
            rules = duplicates.rules_of(obj_config)
            if not rules:
                continue
            attrs = obj_config.get("attributes") or {}
            shown = [k for k, a in attrs.items() if not a.get("reference")]
            used = {f for r in rules for f in r["fields"]}
            objects.append({
                "schema": schema_name,
                "key": meta["key"],
                "name": obj_config.get("name", meta["key"]),
                "label_key": shown[0] if shown else None,
                "require_reason": bool(obj_config.get("require_change_reason")),
                "rules": [{"name": r["name"], "fields": r["fields"]} for r in rules],
                "columns": [
                    {"key": k, "label": attrs[k].get("name", k), "rule": k in used}
                    for i, k in enumerate(shown) if i < 4 or k in used
                ],
            })
    return objects


def _can_review_duplicates(request: Request) -> bool:
    """Whether the top bar shows the Duplicates link: someone who can write to a schema
    that has duplicate rules (admins see it as soon as any object has rules)."""
    return bool(_duplicate_review_objects(request))


templates.env.globals["can_review_duplicates"] = _can_review_duplicates

# -----------------------------------------------------------------
# Auth middleware
# -----------------------------------------------------------------

_PUBLIC_PATHS = {
    "/login", "/reset-password",
    "/api/auth/login", "/api/auth/reset-password",
    "/health", "/docs", "/openapi.json", "/redoc",
}


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # Trailing slash matters: a bare startswith("/static") would also match a
        # schema named e.g. "staticdata" and skip auth for its HTML pages.
        if (
            path in _PUBLIC_PATHS
            or path == "/static"
            or path.startswith("/static/")
            or path.startswith("/api/inbound/")
        ):
            request.state.current_user = None
            return await call_next(request)

        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
        else:
            token = request.cookies.get("access_token")

        user = None
        if token:
            payload = decode_token(token)
            if payload:
                user_id = payload.get("user_id")
                jti = payload.get("jti")
                engine = request.app.state.table_manager.engine
                # Auth state comes from the database on every request, not from the
                # token: a deactivated user, a demoted admin, or a password change
                # all take effect immediately rather than when the JWT expires.
                state = get_user_auth_state(engine, user_id) if user_id else None
                if state and (not jti or not is_token_revoked(engine, jti)):
                    # Tokens issued before `pwv` existed carry no fingerprint;
                    # they stay valid until they expire (max TOKEN_EXPIRE_HOURS).
                    pwv = payload.get("pwv")
                    if pwv is None or pwv == state["pw_fingerprint"]:
                        user = {
                            "user_id": user_id,
                            "username": payload.get("sub"),
                            "is_admin": state["is_admin"],
                            "jti": jti,
                            "exp": payload.get("exp"),
                        }

        request.state.current_user = user

        if user is None:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            next_url = request.url.path
            if request.url.query:
                next_url += f"?{request.url.query}"
            return RedirectResponse(
                url=f"/login?next={next_url}", status_code=303
            )

        return await call_next(request)


app.add_middleware(AuthMiddleware)


# -----------------------------------------------------------------
# Security headers middleware
# -----------------------------------------------------------------

_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'"
)


_DOCS_PATHS = {"/docs", "/redoc", "/openapi.json"}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if request.url.path in _DOCS_PATHS:
            # Swagger/ReDoc load assets from cdn.jsdelivr.net — skip CSP for docs paths
            return response
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = _CSP
        return response


app.add_middleware(SecurityHeadersMiddleware)


# -----------------------------------------------------------------
# Request ID middleware — must be outermost so every log line gets the ID
# -----------------------------------------------------------------

class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = new_request_id()
        request.state.request_id = request_id
        RequestIdFilter.set(request_id)
        try:
            response = await call_next(request)
        finally:
            RequestIdFilter.set(None)
        response.headers["X-Request-Id"] = request_id
        return response


app.add_middleware(RequestIdMiddleware)

# -----------------------------------------------------------------
# API routers
# -----------------------------------------------------------------
from app.api import (  # noqa: E402
    admin_api,
    audit_api,
    auth_api,
    duplicates_api,
    import_export,
    inbound,
    objects,
    schemas_api,
)

# Import/export must be registered before objects to avoid /export being
# matched by the /{record_id} wildcard route.
app.include_router(auth_api.router, prefix="/api", tags=["Auth"])
app.include_router(admin_api.router, prefix="/api", tags=["Admin"])
app.include_router(inbound.router, prefix="/api", tags=["Inbound"])
app.include_router(import_export.router, prefix="/api", tags=["Import / Export"])
app.include_router(objects.router, prefix="/api", tags=["MDM Records"])
app.include_router(duplicates_api.router, prefix="/api", tags=["Duplicates"])
app.include_router(schemas_api.router, prefix="/api", tags=["Schemas"])
app.include_router(audit_api.router, prefix="/api", tags=["Audit"])


# -----------------------------------------------------------------
# Health check
# -----------------------------------------------------------------


@app.get("/health", tags=["Health"])
async def health(request: Request):
    try:
        engine = request.app.state.table_manager.engine
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        return JSONResponse(
            {"status": "unhealthy", "detail": str(exc)}, status_code=503
        )
    return {"status": "ok", "version": settings.app_version}


# -----------------------------------------------------------------
# Web UI routes
# -----------------------------------------------------------------

def _sidebar_schemas(request: Request) -> list[dict]:
    """Build the schemas list for the sidebar, filtered by user permissions."""
    tm = request.app.state.table_manager
    user = getattr(request.state, "current_user", None)
    all_schemas = tm.list_schemas()
    if user and user.get("is_admin"):
        visible = all_schemas
    elif user:
        accessible = get_accessible_schemas(tm.engine, user["user_id"])
        visible = [s for s in all_schemas if s in accessible]
    else:
        visible = []
    return [{"name": s, "objects": tm.list_objects(s)} for s in visible]



@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
async def login_page(request: Request):
    return templates.TemplateResponse(
        request, "auth/login.html", {"app_name": settings.app_name}
    )


@app.get("/reset-password", response_class=HTMLResponse, include_in_schema=False)
async def reset_password_page(request: Request, token: str = ""):
    return templates.TemplateResponse(
        request, "auth/reset_password.html",
        {"app_name": settings.app_name, "token": token}
    )


@app.get("/admin/users", response_class=HTMLResponse, include_in_schema=False)
async def admin_users(request: Request):
    user = getattr(request.state, "current_user", None)
    if not user or not user.get("is_admin"):
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "Admin access required", "app_name": settings.app_name},
            status_code=403,
        )
    tm = request.app.state.table_manager
    return templates.TemplateResponse(
        request, "admin/users.html",
        {
            "schemas": _sidebar_schemas(request),
            "all_schemas": tm.list_schemas(),
            "app_name": settings.app_name,
        },
    )


@app.get("/admin/audit", response_class=HTMLResponse, include_in_schema=False)
async def admin_audit(request: Request):
    user = getattr(request.state, "current_user", None)
    if not user or not user.get("is_admin"):
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "Admin access required", "app_name": settings.app_name},
            status_code=403,
        )
    return templates.TemplateResponse(
        request,
        "admin/audit.html",
        {
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
        },
    )


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home(request: Request):
    tm = request.app.state.table_manager
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "schemas": _sidebar_schemas(request),
            "any_schemas_configured": bool(tm.list_schemas()),
            "app_name": settings.app_name,
        },
    )


@app.get("/pending", response_class=HTMLResponse, include_in_schema=False)
async def pending_drafts(request: Request):
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    tm = request.app.state.table_manager
    user = getattr(request.state, "current_user", None)
    is_admin = user and user.get("is_admin")
    accessible = None if is_admin else get_accessible_schemas(tm.engine, user["user_id"])

    groups = []
    for schema_name in tm.list_schemas():
        if accessible is not None and schema_name not in accessible:
            continue
        for obj_meta in tm.list_objects(schema_name):
            obj_key = obj_meta["key"]
            obj_config = tm.get_object_config(schema_name, obj_key)
            try:
                table = tm.get_table(schema_name, obj_key)
            except KeyError:
                continue
            with Session(tm.engine) as db:
                rows = db.execute(
                    select(table)
                    .where(table.c._state == "draft")
                    .where(table.c._deleted_at.is_(None))
                    .order_by(table.c._updated_at.desc())
                ).mappings().all()
            if rows:
                attr_keys = list(obj_config.get("attributes", {}).keys())[:3]
                attr_labels = {
                    k: obj_config["attributes"][k].get("name", k) for k in attr_keys
                }
                groups.append({
                    "schema": schema_name,
                    "obj": obj_key,
                    "obj_name": obj_config.get("name", obj_key),
                    "attr_keys": attr_keys,
                    "attr_labels": attr_labels,
                    "rows": [dict(r) for r in rows],
                })

    return templates.TemplateResponse(
        request,
        "pending.html",
        {
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
            "groups": groups,
        },
    )


@app.get("/duplicates", response_class=HTMLResponse, include_in_schema=False)
async def duplicates_page(request: Request):
    writable = _writable_schemas(request)
    if writable is not None and not writable:
        return templates.TemplateResponse(
            request, "error.html",
            {
                "message": "Access denied: reviewing duplicates needs write access to a schema",
                "app_name": settings.app_name,
            },
            status_code=403,
        )
    objects = _duplicate_review_objects(request)
    return templates.TemplateResponse(
        request,
        "duplicates.html",
        {
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
            "duplicate_objects": objects,
            "dup_config": objects,
        },
    )


def _access_denied_page(request: Request, schema: str, write: bool = False):
    """Return a 403 error page if the user lacks (read or write) access to the schema.

    The HTML object pages render the object's config server-side, so they must
    enforce the same schema permission as the JSON API — otherwise any logged-in
    user could read the structure of schemas they were never granted. Checked
    before the object lookup so a 404 can't be used to probe which objects exist.
    """
    user = getattr(request.state, "current_user", None)
    if user and user.get("is_admin"):
        return None
    tm = request.app.state.table_manager
    if user and check_permission(tm.engine, user["user_id"], schema, write=write):
        return None
    action = "write to" if write else "read"
    return templates.TemplateResponse(
        request, "error.html",
        {
            "message": f"Access denied: you do not have permission to {action} schema '{schema}'",
            "app_name": settings.app_name,
        },
        status_code=403,
    )


@app.get("/{schema}/{obj}", response_class=HTMLResponse, include_in_schema=False)
async def object_list(request: Request, schema: str, obj: str):
    denied = _access_denied_page(request, schema)
    if denied:
        return denied
    tm = request.app.state.table_manager
    obj_config = tm.get_object_config(schema, obj)
    if not obj_config:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": f"Object '{schema}.{obj}' not found", "app_name": settings.app_name},
            status_code=404,
        )
    user = getattr(request.state, "current_user", None)
    if user and user.get("is_admin"):
        can_write = True
        can_publish = True
    elif user:
        can_write = check_permission(tm.engine, user["user_id"], schema, write=True)
        can_publish = check_permission(tm.engine, user["user_id"], schema, publish=True)
    else:
        can_write = False
        can_publish = False
    return templates.TemplateResponse(
        request,
        "objects/list.html",
        {
            "schema": schema,
            "obj": obj,
            "obj_config": obj_config,
            "can_write": can_write,
            "can_publish": can_publish,
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
        },
    )


@app.get("/{schema}/{obj}/new", response_class=HTMLResponse, include_in_schema=False)
async def object_new(request: Request, schema: str, obj: str):
    denied = _access_denied_page(request, schema, write=True)
    if denied:
        return denied
    tm = request.app.state.table_manager
    obj_config = tm.get_object_config(schema, obj)
    if not obj_config:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": f"Object '{schema}.{obj}' not found", "app_name": settings.app_name},
            status_code=404,
        )
    return templates.TemplateResponse(
        request,
        "objects/form.html",
        {
            "schema": schema,
            "obj": obj,
            "obj_config": obj_config,
            "record_id": None,
            "record": None,
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
        },
    )


@app.get("/{schema}/{obj}/{record_id}", response_class=HTMLResponse, include_in_schema=False)
async def object_detail(request: Request, schema: str, obj: str, record_id: str):
    denied = _access_denied_page(request, schema)
    if denied:
        return denied
    tm = request.app.state.table_manager
    obj_config = tm.get_object_config(schema, obj)
    if not obj_config:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": f"Object '{schema}.{obj}' not found", "app_name": settings.app_name},
            status_code=404,
        )
    user = getattr(request.state, "current_user", None)
    if user and user.get("is_admin"):
        can_write = True
        can_publish = True
    elif user:
        can_write = check_permission(tm.engine, user["user_id"], schema, write=True)
        can_publish = check_permission(tm.engine, user["user_id"], schema, publish=True)
    else:
        can_write = False
        can_publish = False
    return templates.TemplateResponse(
        request,
        "objects/detail.html",
        {
            "schema": schema,
            "obj": obj,
            "obj_config": obj_config,
            "record_id": record_id,
            "can_write": can_write,
            "can_publish": can_publish,
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
        },
    )


@app.get("/{schema}/{obj}/{record_id}/edit", response_class=HTMLResponse, include_in_schema=False)
async def object_edit(request: Request, schema: str, obj: str, record_id: str):
    denied = _access_denied_page(request, schema, write=True)
    if denied:
        return denied
    tm = request.app.state.table_manager
    obj_config = tm.get_object_config(schema, obj)
    if not obj_config:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": f"Object '{schema}.{obj}' not found", "app_name": settings.app_name},
            status_code=404,
        )
    return templates.TemplateResponse(
        request,
        "objects/form.html",
        {
            "schema": schema,
            "obj": obj,
            "obj_config": obj_config,
            "record_id": record_id,
            "record": None,  # JS will load via API
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
        },
    )


@app.get(
    "/{schema}/{obj}/{record_id}/history", response_class=HTMLResponse, include_in_schema=False
)
async def object_history(request: Request, schema: str, obj: str, record_id: str):
    denied = _access_denied_page(request, schema)
    if denied:
        return denied
    tm = request.app.state.table_manager
    obj_config = tm.get_object_config(schema, obj)
    if not obj_config:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"message": f"Object '{schema}.{obj}' not found", "app_name": settings.app_name},
            status_code=404,
        )
    user = getattr(request.state, "current_user", None)
    if user and user.get("is_admin"):
        can_write = True
    elif user:
        can_write = check_permission(tm.engine, user["user_id"], schema, write=True)
    else:
        can_write = False
    return templates.TemplateResponse(
        request,
        "objects/history.html",
        {
            "schema": schema,
            "obj": obj,
            "obj_config": obj_config,
            "record_id": record_id,
            "can_write": can_write,
            "schemas": _sidebar_schemas(request),
            "app_name": settings.app_name,
        },
    )
