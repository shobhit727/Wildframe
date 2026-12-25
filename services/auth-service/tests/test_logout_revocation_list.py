"""Logout adds the access token to the list every other service reads."""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from wildframe_auth import TokenRevokedError, ensure_not_revoked, revocation

from app.api.routes.dsar_verify import DSARVerifyRequest, verify_dsar_identity
from app.core.database import get_db
from app.main import app
from app.security import TokenManager


def _claims(token):
    return TokenManager.verify_token(token)


class FakeRedis:
    def __init__(self, broken=False):
        self.keys, self.broken = set(), broken

    async def set(self, key, value, ex):
        if self.broken:
            raise ConnectionError("down")
        self.keys.add(key)

    async def exists(self, *keys):
        return sum(key in self.keys for key in keys)


@pytest.fixture
async def client(db_session):
    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _register(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "viewer@example.com", "password": "SecurePassword123!"},
    )
    return response.json()


async def test_logout_reaches_the_shared_list(client, monkeypatch):
    store = FakeRedis()
    monkeypatch.setattr(revocation, "_client", lambda: store)
    token = (await _register(client))["access_token"]
    await ensure_not_revoked(token, _claims(token))

    response = await client.post(
        "/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 204
    with pytest.raises(TokenRevokedError):
        await ensure_not_revoked(token, _claims(token))


async def test_logout_that_cannot_reach_the_list_says_so(client, monkeypatch):
    monkeypatch.setattr(revocation, "_client", lambda: FakeRedis(broken=True))
    token = (await _register(client))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    response = await client.post("/api/v1/auth/logout", headers=headers)

    assert response.status_code == 503


async def test_identity_checks_reject_a_logged_out_token(client, monkeypatch):
    store = FakeRedis()
    monkeypatch.setattr(revocation, "_client", lambda: store)
    registered = await _register(client)
    headers = {"Authorization": f"Bearer {registered['access_token']}"}
    await client.post("/api/v1/auth/logout", headers=headers)

    me = await client.get("/api/v1/auth/me", headers=headers)
    request = DSARVerifyRequest(
        user_id=uuid4(), email="viewer@example.com", verification_method="email_otp"
    )
    with pytest.raises(HTTPException) as exc:
        await verify_dsar_identity(request, None, headers["Authorization"])

    assert (me.status_code, exc.value.status_code) == (401, 401)
