"""Logout adds the access token to the list every other service reads."""

import pytest
from httpx import ASGITransport, AsyncClient
from wildframe_auth import TokenRevokedError, ensure_not_revoked, revocation

from app.core.database import get_db
from app.main import app


class FakeRedis:
    def __init__(self, broken=False):
        self.keys, self.broken = set(), broken

    async def set(self, key, value, ex):
        if self.broken:
            raise ConnectionError("down")
        self.keys.add(key)

    async def exists(self, key):
        return int(key in self.keys)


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
    await ensure_not_revoked(token)

    response = await client.post(
        "/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 204
    with pytest.raises(TokenRevokedError):
        await ensure_not_revoked(token)


async def test_logout_that_cannot_reach_the_list_says_so(client, monkeypatch):
    monkeypatch.setattr(revocation, "_client", lambda: FakeRedis(broken=True))
    token = (await _register(client))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    response = await client.post("/api/v1/auth/logout", headers=headers)

    assert response.status_code == 503


async def test_identity_check_rejects_a_logged_out_token(client):
    registered = await _register(client)
    token = registered["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    await client.post("/api/v1/auth/logout", headers=headers)
    me = await client.get("/api/v1/auth/me", headers=headers)
    from app.api.routes.dsar_verify import verify_dsar_identity
    from app.api.routes.dsar_verify import DSARVerifyRequest
    from fastapi import HTTPException

    request = DSARVerifyRequest(user_id=registered["user"]["id"], verification_method="email")
    db = [d async for d in app.dependency_overrides[get_db]()][0]

    with pytest.raises(HTTPException) as exc:
        await verify_dsar_identity(request, db, headers["Authorization"])

    assert (me.status_code, exc.value.status_code) == (401, 401)
