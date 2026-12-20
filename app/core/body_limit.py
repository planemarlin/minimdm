"""Reject request bodies that are too large before they are held in memory or on disk.

A plain ASGI middleware: it has to see the body as it arrives. Without it, handlers
read whatever the client sends, and the import upload is received in full before the
handler can check its size or the user's permissions.
"""
import re

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from app.config import settings

_IMPORT_PATH = re.compile(r"^/api/records/[^/]+/[^/]+/import$")

# Room for the multipart boundaries and headers around an imported file, so that a
# file of exactly MAX_UPLOAD_SIZE is still accepted.
_MULTIPART_OVERHEAD = 64 * 1024


def body_limit(path: str) -> int:
    """The largest request body accepted on `path`, in bytes."""
    if _IMPORT_PATH.match(path):
        return settings.max_upload_size + _MULTIPART_OVERHEAD
    if path.startswith("/api/inbound/"):
        return settings.max_upload_size
    return settings.max_body_size


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = body_limit(scope["path"])
        detail = f"Request body too large (max {limit // 1024} KB)"

        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            await JSONResponse({"detail": detail}, status_code=413)(scope, receive, send)
            return

        # A chunked body declares no length, so count it as it is read.
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, detail)
            return message

        await self.app(scope, limited_receive, send)
