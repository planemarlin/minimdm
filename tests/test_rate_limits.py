"""Rate limiting and the client IP it is keyed on.

The test app runs with RATE_LIMIT_ENABLED=false; the `rate_limited` fixture switches the
limiter on for one test and clears its counters again afterwards.
"""
import os

import pytest
from sqlalchemy import text
from starlette.requests import Request

from app.config import settings
from app.core.limiter import limiter
from app.core.network import client_ip

needs_db = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL not set",
)


@pytest.fixture
def rate_limited(monkeypatch):
    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def behind_proxy(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy", True)


def _request(*forwarded: str, peer: str = "10.0.0.1") -> Request:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


# ---------------------------------------------------------------------------
# client_ip
# ---------------------------------------------------------------------------

def test_forwarded_header_ignored_without_trusted_proxy(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy", False)
    assert client_ip(_request("1.2.3.4")) == "10.0.0.1"


@pytest.mark.parametrize("lines", [
    ("203.0.113.9",),
    ("1.2.3.4, 203.0.113.9",),  # proxy appended to what the client sent
    ("1.2.3.4", "203.0.113.9"),  # proxy added its own header line
])
def test_client_ip_is_the_entry_added_by_the_proxy(behind_proxy, lines):
    assert client_ip(_request(*lines)) == "203.0.113.9"


@pytest.mark.parametrize("lines", [(), ("",), ("1.2.3.4, ",)])
def test_client_ip_falls_back_to_the_peer(behind_proxy, lines):
    assert client_ip(_request(*lines)) == "10.0.0.1"


# ---------------------------------------------------------------------------
# Login and password reset
# ---------------------------------------------------------------------------

def _bad_login(client, forwarded: str):
    return client.post(
        "/api/auth/login",
        json={"username": "nobody", "password": "wrong-password"},
        headers={"X-Forwarded-For": forwarded},
    )


@needs_db
def test_login_limit_is_per_client_behind_a_proxy(client, rate_limited, behind_proxy):
    for _ in range(10):
        assert _bad_login(client, "203.0.113.1").status_code == 401
    assert _bad_login(client, "203.0.113.1").status_code == 429
    # Another client behind the same proxy is not locked out.
    assert _bad_login(client, "203.0.113.2").status_code == 401


@needs_db
def test_login_limit_cannot_be_dodged_with_a_made_up_header(client, rate_limited, behind_proxy):
    for i in range(10):
        assert _bad_login(client, f"198.51.100.{i}, 203.0.113.1").status_code == 401
    assert _bad_login(client, "198.51.100.99, 203.0.113.1").status_code == 429


@needs_db
def test_reset_password_is_rate_limited(client, rate_limited):
    body = {"token": "no-such-token", "password": "long-enough-password"}
    for _ in range(10):
        assert client.post("/api/auth/reset-password", json=body).status_code == 400
    assert client.post("/api/auth/reset-password", json=body).status_code == 429


# ---------------------------------------------------------------------------
# Failed inbound authentication
# ---------------------------------------------------------------------------

INBOUND_URL = "/api/inbound/test/company"


def _failed_audit_entries(client) -> int:
    engine = client.app.state.table_manager.engine
    with engine.connect() as conn:
        return conn.execute(text(
            "SELECT count(*) FROM _system.audit_log WHERE action = 'INBOUND_CALL_FAILED'"
        )).scalar_one()


@needs_db
@pytest.mark.parametrize("headers", [{}, {"X-Api-Key": "wrong-key"}], ids=["no key", "bad key"])
def test_failed_inbound_auth_is_limited_and_stops_filling_the_audit_log(
    client, rate_limited, headers
):
    before = _failed_audit_entries(client)
    codes = [client.post(INBOUND_URL, json={}, headers=headers).status_code for _ in range(25)]
    assert codes == [401] * 20 + [429] * 5
    assert _failed_audit_entries(client) - before == 20


@needs_db
def test_valid_key_is_not_blocked_by_failures_from_the_same_address(
    client, clean_records, inbound_key, rate_limited
):
    for _ in range(25):
        client.post(INBOUND_URL, json={}, headers={"X-Api-Key": "wrong-key"})
    res = client.post(
        INBOUND_URL,
        json={"erp_id": "E1", "company_name": "Acme", "company_code": "A1"},
        headers={"X-Api-Key": inbound_key},
    )
    assert res.status_code == 201
