from slowapi import Limiter

from app.config import settings
from app.core.network import client_ip

# Keyed on client_ip, not the TCP peer: behind a reverse proxy the peer is the
# proxy, so all users would share one limit (needs TRUSTED_PROXY=true).
limiter = Limiter(key_func=client_ip, enabled=settings.rate_limit_enabled)
