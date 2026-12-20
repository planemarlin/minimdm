# Known Issues

Design decisions that are deliberate, and open issues that are not fixed yet. Anything resolved is recorded in [Changelog.md](../Changelog.md) and does not stay here.

---

## Design Decisions

### Sorting on parent and reference columns is not supported
**Decision:** Parent and reference column headers are intentionally non-sortable. These values are resolved from other tables client-side; a correct global sort would require a SQL JOIN per relationship at query time, adding significant complexity for limited benefit. Sort on the underlying data attributes instead. This is documented in [reference.md](reference.md).

### Default secrets are logged and documented, not enforced
**Decision:** With the placeholder `SECRET_KEY` still in place, miniMDM logs an `ERROR` at startup ("JWTs can be trivially forged") and keeps running, rather than refusing to start. Failing fast would break the zero-configuration local and Docker quickstarts for the sake of a situation that is already loudly reported in the server log and listed in the pre-launch checklist in [deployment.md](deployment.md#security-checklist-before-going-live). An initial `ADMIN_PASSWORD` shorter than 12 characters is likewise logged as an `ERROR` and accepted. Changing `SECRET_KEY` and a weak admin password before exposing an instance is the operator's responsibility. The only compose file, `docker-compose.yml`, is a development setup (`--reload`, project folder mounted). Recorded by the pre-v0.8.0 security review.

### The Docker image installs the `dev` dependency group
**Decision:** The `Dockerfile` runs `uv export --frozen --no-emit-project` without `--no-dev`, so dev-only packages — pytest, Playwright and their dependencies — are present in the image although the app never imports them. This is deliberate: the full test suite is run inside the image against the compose database. If a slimmer production image is wanted, add `--no-dev` to the `uv export` and run Docker tests from a separate build target.

### Duplicate detection flags matches and does not decide
**Decision:** [Duplicate detection](reference.md#duplicate-detection) only flags records that look alike. It never blocks a save, merges records, picks a surviving value or changes data; a person resolves a flag by retiring or deleting a record, or by dismissing it. Matching is exact after normalisation (case, spacing and punctuation for text, digits only for phone numbers), so spelling variants such as `Jon` and `John` are not found. Retired and deleted records are not compared, and a golden record and its pending draft count as one record. Merge tooling, survivorship rules and similarity or ML matching would turn a lightweight register into a mastering engine and are out of scope; an installation that needs them should do that matching outside miniMDM. Rules are written by the person who owns the config, so a rule that matches too much simply produces more flags to dismiss.

### Concurrent writes of the same new value can miss each other
**Decision:** The duplicate check for a record runs inside the request that writes it, and does not take locks. If two requests write the same new value at the same moment, neither can see the other's uncommitted row, so both can finish without flagging the pair. A **Rescan** on the Duplicates page finds it. Preventing this would mean holding a lock on the matching value until commit, which makes a long bulk import block every other writer that touches the same values and can deadlock two overlapping imports; for a flag, as opposed to a unique constraint, that cost was judged not worth paying.

### Large imports are checked after the import, not during it
**Decision:** Checking a record costs roughly 10 to 25 ms, which adds minutes to an import of tens of thousands of rows. A bulk import of up to 500 rows is checked row by row; a bigger one is committed first and one set-based scan of the object runs in the background afterwards (about 12 s per million records, regardless of the import's size). Duplicates introduced by a large import are therefore flagged a moment after it finishes, not as it runs; the import response says which mode was used (`duplicate_check`). If the server stops before the scan has run, the request is stored with the imported rows and the next start repeats it.

### Duplicate indexes are built while the application starts
**Decision:** Each duplicate rule is backed by an index on the object's table, created in `sync_schema()` at startup (and dropped when the rule is removed or changed). Building it takes about 8 s per million records and delays startup by that long, once, when a rule is first added or changed. It is not created `CONCURRENTLY`, which cannot run in that transaction, and the table is not writable while the build runs. Plan the first start after adding a rule to a very large object accordingly; later starts find the index and skip it.

### Lower-casing of non-ASCII text follows the database locale
**Decision:** The `text` normaliser lower-cases with PostgreSQL's `lower()`, which depends on the database's locale. Under a UTF-8 locale (the Docker image and most installations) `Éva` and `éva` match; in a database created with the `C` locale only ASCII letters are folded, so they do not. Punctuation is matched by an explicit character list instead, so that part does not depend on the locale.

---

## Open Issues

### Editors cannot revert golden or retired records, and the UI does not say so

Reverting an *active* (golden) or *retired* record, and editing a *retired* record, rewrite the record directly instead of going through a draft. Since v0.8.0 these require Publisher (or Admin), so an Editor cannot change the golden record without approval; found by the pre-v0.8.0 security review. Editors can still revert drafts, and editing an active record still creates a draft as usual.

The history page shows the **Revert** button to everyone with write access, so an Editor who clicks it on an active or retired record's history gets a `403` from the API and only a generic "Failed to revert." alert. Edit and Delete are already hidden for retired records; Revert is not hidden or explained.

**Planned, not scheduled:** route these through a draft copy like an ordinary edit. A revert on an active record would create (or update) a draft carrying the historical values and a Publisher promotes it, so Editors keep revert and the Publisher still approves the result. Related in-place paths to consider at the same time: soft-delete of an active record by an Editor (a documented Editor capability today), and an upsert import as `active` (already Publisher-only).

### Security review findings deferred from the pre-v0.8.0 review

Low-severity items found by the pre-v0.8.0 full-project security review and deliberately not fixed in that release. None is exploitable on its own; they are hardening opportunities.

- **`POST /api/auth/reset-password` returns 500 on a non-object JSON body** (e.g. a JSON array). The 500 is a robustness issue only. Same unvalidated `await request.json()` pattern exists in the admin user endpoints.
- **Password reset tokens are stored in plaintext** in `_system.password_reset_tokens`. Someone with database read access could use an unused token, but database access already exposes everything else. Hashing them (as inbound API keys are) would be cheap defence in depth.
- **`GET /api/audit` relies solely on the auth middleware.** If `current_user` were ever `None` the handler applies no schema filter instead of denying. The middleware guarantees this cannot happen today.
- **Webhook SSRF guard is incomplete.** `_is_private_ip` in `app/core/schema_loader.py` only inspects IP *literals*, at config-load time: hostnames (including `localhost`), `0.0.0.0`, `::ffff:`-mapped IPv4 and `100.64.0.0/10` are not rejected, and it is not covered by any test. Webhook URLs come from the operator-controlled config file, so this is a misconfiguration guard, not a boundary against untrusted input.
- **`/docs`, `/redoc` and `/openapi.json` are public** (no authentication) so the full API surface can be read anonymously. Set-up is documented; consider gating them in production.
- **Inbound endpoint answers 404 for an unknown object before checking the API key**, so an unauthenticated caller can probe which `schema/object` names exist.
- **`override_reason` / `_reason` have no length limit.** Bounded in practice by the URL/body size limits, but they are written verbatim to the audit log.
- **CSP still allows `'unsafe-inline'` for scripts and styles** (tracked separately in the roadmap as the inline-script extraction backlog item).

### Improvements from 2026 codebase analysis

Identified during a full architecture/best-practices review (branch `chore/codebase-analysis-2026`). None are urgent — the codebase is already ahead of average on security and migrations — but these are worth doing deliberately.

**Tooling — high value, low effort**

1. Expand the `ruff` rule selection beyond `E, F, W, I` to include `B` (bugbear), `UP` (pyupgrade), `SIM`, `C4` — cheap to adopt given the existing lint gate in CI.
2. Add `mypy`/`pyright` as a dev dependency and CI job. Type hints are already used throughout; nothing currently enforces them.
3. Add a coverage floor to the CI test job (`pytest --cov=app --cov-fail-under=NN`); `pytest-cov` is installed but unused in CI today.
4. Simplify the Dockerfile's install step from `uv export | pip install` into system site-packages to a venv-based `uv sync --frozen`. Left alone because it changes how dependencies are installed, a bigger change than a patch release should carry. The image deliberately keeps the `dev` group (see Design Decisions), so this would not add `--no-dev`.

**Architecture — medium effort**

5. Extract the repeated "close history row → write history → audit log → commit → webhook" sequence in `app/api/objects.py` (duplicated near-identically across create/update/delete/revert/publish/retire, ~500 lines) into a single internal helper.
6. Split `app/static/js/app.js` (1755 lines, ~77 global functions) into native ES modules (`<script type="module">`, no build step needed) — e.g. `list.js`, `detail.js`, `admin.js`, `audit.js`, shared `api.js`.
7. Move business logic currently embedded in `app/main.py` route handlers (e.g. `pending_drafts()`'s per-object DB query loop) into `table_manager.py` or a small service module, consistent with how `objects.py`/`import_export.py` are already separated out.

**Decisions worth making explicitly, not urgent**

8. Decide and document an API versioning stance (`/api/` has none today) before inbound webhook integrations proliferate.
9. `check_permission()` opens a fresh SQLAlchemy session per call, up to twice per request. Fine at current scale; revisit if permission checks become a hot path.

### Validation rules: allowed-value lists and reference-state checks are not supported yet

The v0.8.0 config-based [validation rules](reference.md#validation-rules) feature was deliberately scoped to leave out two rule shapes from the original catalog. Both are intended future work; neither is scheduled to a version yet.
- **A fixed allowed-value list per attribute** (e.g. `industry: [Manufacturing, Retail, Logistics]`). Cerberus supports this natively (`allowed: [...]`), but miniMDM's config has no enum concept today — an attribute only supports `name`/`type`/`required`/`unique`/`reference`. `reference` already renders as a dropdown in `app/static/js/app.js`, but that links to *another object's records*, not a fixed list of literal values. Building this properly needs a new schema-loader config key plus a matching UI change to render it as a dropdown — a schema-loader + frontend feature, not just a validator addition, so it was kept out of the validation-rules release.
- **Referenced-record state checks** (e.g. a product's `preferred_supplier` must be `active`). Architecturally distinct from every other validation rule: it requires fetching a *different* record from the database mid-validation, which neither Cerberus nor JSON Schema do natively (both validate a single document in isolation). A different implementation shape from same-record rules entirely — likely a later phase, not decided when.

### Publish versioned container images

Raised via [#49](https://github.com/planemarlin/minimdm/issues/49). Docker deployments currently build from source (`docker compose build`) — there's no CI job that publishes tagged images to a registry (e.g. `ghcr.io/planemarlin/minimdm:vX.Y.Z`), so upgrading a Docker deployment still means a `git checkout` + rebuild, documented in [upgrading.md](upgrading.md). Adding one would need a new publish-on-tag GitHub Actions workflow; not started.

### Export builds the whole result in memory

`GET /api/records/{schema}/{obj}/export` accepts `limit` and `offset` (see [reference.md](reference.md)), but each request reads its rows into memory and builds the file as one string before sending it, so exporting a very large object without `limit` uses memory proportional to the object's size. Export in batches with `limit` and `offset` until then. Streaming the response row by row is not planned yet.

### Mobile and narrow-window layout is not yet usable

The interface is designed for desktop-width windows, and below 768px it does not behave as you would expect. For example, the sidebar is hidden with no way to open it, so the object pages cannot be reached, and the top bar wraps its labels onto two lines ("Audit Log" breaks in two). The mobile and narrow-window layout will be reviewed and updated in a future release.

### Docker Compose cannot run PostgreSQL 18 yet

`docker-compose.yml` uses `postgres:16-alpine`. miniMDM itself works on PostgreSQL 18 (the backend and browser test suites pass against it), but the `postgres:18` image exits at start-up with the compose file's volume mounted at `/var/lib/postgresql/data`: images from 18 on expect a single mount at `/var/lib/postgresql`. Simply changing the mount would leave an existing deployment's `postgres_data` volume unused, and a PostgreSQL 16 data directory cannot be opened by 18 anyway, so moving the Docker setup to 18 needs a documented dump-and-restore upgrade path. Until then, Docker deployments stay on 16; installations with their own PostgreSQL can run any version from 15 to 18. Not scheduled.

### Python 3.15 is not supported yet

miniMDM supports Python 3.11 to 3.14. On 3.15 the locked dependencies do not install: `psycopg2-binary` 2.9.11, `pydantic-core` 2.41.5 and `watchfiles` 1.1.1 have no 3.15 wheels, and building them from source fails (`pydantic-core`'s PyO3 0.26 supports at most 3.14). Support needs a refresh of `uv.lock` and a 3.15 entry in the CI test matrix once the dependencies publish wheels. `uv sync` without `--python` picks the newest interpreter installed, so on a machine that has 3.15 use `uv sync --python 3.14`.

### Python 3.16 needs a fix or replacement for slowapi

The rate limiter ([slowapi](https://github.com/laurentS/slowapi), used on login, import and the inbound endpoint) calls `asyncio.iscoroutinefunction()`, which Python 3.14 deprecates and Python 3.16 removes. slowapi 0.1.10, the latest release, still calls it. Nothing is wrong on 3.11 to 3.14: the warning appears only when running tests and is filtered in `pyproject.toml`. On 3.16 the `@limiter.limit` decorators fail when the app is imported, so the app will not start. Before 3.16 is supported, slowapi needs a release that uses `inspect.iscoroutinefunction()`, or the rate limiter has to be replaced. Python 3.16 is due in October 2027. Not scheduled.
