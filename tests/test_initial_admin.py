"""The first admin account, created from ADMIN_USERNAME / ADMIN_PASSWORD."""
import logging

import pytest

from app import main
from app.config import settings


@pytest.fixture
def created(monkeypatch):
    """Run admin creation against an empty user table, without a database."""
    users = []
    monkeypatch.setattr(main, "count_users", lambda engine: len(users))
    monkeypatch.setattr(
        main, "create_user",
        lambda engine, username, password, is_admin: users.append(username),
    )
    monkeypatch.setattr(settings, "admin_username", "admin")
    return users


def _errors(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("password", ["admin", "elevenchars"])
def test_weak_password_is_logged_as_an_error(created, monkeypatch, caplog, password):
    monkeypatch.setattr(settings, "admin_password", password)
    main._create_initial_admin(None)
    assert created == ["admin"]  # logged, not refused
    assert "ADMIN_PASSWORD" in _errors(caplog)[0]


def test_strong_password_logs_no_error(created, monkeypatch, caplog):
    monkeypatch.setattr(settings, "admin_password", "twelve-chars")
    main._create_initial_admin(None)
    assert created == ["admin"]
    assert not _errors(caplog)


def test_nothing_happens_when_users_exist(created, monkeypatch, caplog):
    created.append("someone")
    monkeypatch.setattr(settings, "admin_password", "admin")
    main._create_initial_admin(None)
    assert created == ["someone"]
    assert not _errors(caplog)
