"""Deletion and export need the password again, not only a session."""

import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.api.routes import account


@pytest.mark.parametrize(
    "password_ok,mfa,code,expected",
    [(False, False, None, 401), (True, True, None, 400), (True, True, "000000", 401)],
)
async def test_step_up_refuses(monkeypatch, password_ok, mfa, code, expected):
    user = type("U", (), {"password_hash": "h", "mfa_enabled": mfa, "mfa_secret": None})()
    monkeypatch.setattr(account, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(account.UserRepository, "get_by_id", AsyncMock(return_value=user))
    monkeypatch.setattr(account.PasswordManager, "verify_password", lambda *_: password_ok)
    schedule = AsyncMock()
    monkeypatch.setattr(account.erasure, "schedule", schedule)
    credentials = account.Credentials(password="x", mfa_code=code)
    with pytest.raises(HTTPException) as refused:
        await account.request_deletion(credentials, uuid.uuid4(), AsyncMock())
    assert refused.value.status_code == expected
    schedule.assert_not_awaited()


def test_routes_are_mounted():
    from app.main import app

    paths = {(path, verb) for path, item in app.openapi()["paths"].items() for verb in item}
    for verb in ("post", "get", "delete"):
        assert ("/api/v1/auth/account/deletion", verb) in paths
    assert ("/api/v1/auth/account/export/download", "post") in paths
    assert ("/api/v1/auth/account/export", "get") not in paths
