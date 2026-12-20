"""Request body size limits (BodyLimitMiddleware)."""
import os

import pytest

from app.config import settings
from app.core.body_limit import body_limit

needs_db = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL not set",
)

IMPORT_URL = "/api/records/test/company/import"


@pytest.fixture
def small_limits(monkeypatch):
    monkeypatch.setattr(settings, "max_body_size", 1000)
    monkeypatch.setattr(settings, "max_upload_size", 5000)


def _chunks(size: int):
    """A body sent without Content-Length, in pieces."""
    for _ in range(size // 500):
        yield b"x" * 500


def test_import_and_inbound_get_the_upload_limit():
    assert body_limit(IMPORT_URL) > settings.max_upload_size
    assert body_limit("/api/inbound/test/company") == settings.max_upload_size
    assert body_limit("/api/auth/login") == settings.max_body_size
    assert body_limit("/api/records/test/company") == settings.max_body_size


@needs_db
@pytest.mark.parametrize("method,url", [
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/reset-password"),
    ("POST", "/api/records/test/company"),
    ("POST", "/api/admin/users"),
])
@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
def test_oversized_body_is_refused(client, small_limits, method, url, chunked):
    body = _chunks(2000) if chunked else b"x" * 2000
    res = client.request(method, url, content=body,
                         headers={"Content-Type": "application/json"})
    assert res.status_code == 413
    assert "too large" in res.json()["detail"]


@needs_db
def test_body_within_the_limit_is_accepted(client, clean_records, small_limits):
    res = client.post("/api/records/test/company", json={"code": "A1", "name": "n" * 800})
    assert res.status_code == 201


@needs_db
@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
def test_oversized_inbound_push_is_refused(
    client, clean_records, inbound_key, small_limits, chunked
):
    body = _chunks(6000) if chunked else b"x" * 6000
    res = client.post("/api/inbound/test/company", content=body,
                      headers={"X-Api-Key": inbound_key, "Content-Type": "application/json"})
    assert res.status_code == 413


@needs_db
def test_import_may_exceed_the_general_limit(client, clean_records, small_limits):
    rows = "code,name\n" + "".join(f"C{i},{'n' * 100}\n" for i in range(30))
    res = client.post(IMPORT_URL, files={"file": ("a.csv", rows, "text/csv")})
    assert res.status_code == 200, res.text


@needs_db
@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
def test_oversized_import_is_refused(client, small_limits, chunked):
    size = 100_000  # over the upload limit plus the multipart overhead
    head = (b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n'
            b"Content-Type: text/csv\r\n\r\n")
    parts = [head, *_chunks(size), b"\r\n--b--\r\n"]
    res = client.post(IMPORT_URL, content=iter(parts) if chunked else b"".join(parts),
                      headers={"Content-Type": "multipart/form-data; boundary=b"})
    assert res.status_code == 413
