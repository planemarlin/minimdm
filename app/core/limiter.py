from fastapi import Request
from limits import parse
from slowapi import Limiter

from app.config import settings
from app.core.network import client_ip

# Keyed on client_ip, not the TCP peer: behind a reverse proxy the peer is the
# proxy, so all users would share one limit (needs TRUSTED_PROXY=true).
limiter = Limiter(key_func=client_ip, enabled=settings.rate_limit_enabled)

# Failed inbound authentications per client. Route limits cannot cover these: they
# run after FastAPI has resolved the dependencies, and the key check is one, so a
# bad key is rejected before the route's limiter counts anything.
_FAILED_AUTH_LIMIT = parse("20/minute")


def count_failed_auth(request: Request) -> bool:
    """Count a failed authentication. False once the client is over the limit."""
    if not limiter.enabled:
        return True
    return limiter.limiter.hit(_FAILED_AUTH_LIMIT, "failed-auth", client_ip(request))
