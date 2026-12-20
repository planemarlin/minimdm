from fastapi import Request

from app.config import settings


def client_ip(request: Request) -> str:
    """Return the client IP address.

    Used for audit logging and as the rate limit key.

    When TRUSTED_PROXY=true in settings the *last* value of X-Forwarded-For is
    used: the one the reverse proxy in front of the app added itself. Anything
    before it was sent by the client and can be made up. Some proxies add a
    second header line instead of appending, so all lines are read. Otherwise
    the direct TCP peer address is returned, making the result resistant to
    header spoofing.
    """
    if settings.trusted_proxy:
        forwarded = ",".join(request.headers.getlist("X-Forwarded-For"))
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"
