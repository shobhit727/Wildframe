"""Logout ends the whole session, not only the credentials it was handed."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from wildframe_auth import TokenRevokedError, ensure_not_revoked, revocation

from app.core.database import get_db
from app.main import app
from app.models import AuthSession
from app.repositories import RefreshTokenRepository
from app.security import TokenManager


def _claims(token):
    return TokenManager.verify_token(token)


class FakeRedis:
    def __init__(self):
        self.keys = {}

    async def set(self, key, value, ex):
        self.keys[key] = ex

    async def exists(self, *keys):
        return sum(key in self.keys for key in keys)


@pytest.fixture
def store(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(revocation, "_client", lambda: fake)
    return fake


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


async def _login(client):
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@example.com", "password": "SecurePassword123!"},
    )
    return response.json()


async def _refresh(client, token):
    return await client.post("/api/v1/auth/refresh", json={"refresh_token": token})


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def _assert_ended(client, *access_tokens):
    for token in access_tokens:
        assert (await client.get("/api/v1/auth/me", headers=_bearer(token))).status_code == 401
        with pytest.raises(TokenRevokedError):
            await ensure_not_revoked(token, _claims(token))


async def test_logout_with_only_the_refresh_token_ends_every_access_token(client, store):
    await _register(client)
    first = await _login(client)
    second = (await _refresh(client, first["refresh_token"])).json()

    response = await client.post(
        "/api/v1/auth/logout", json={"refresh_token": second["refresh_token"]}
    )

    assert response.status_code == 204
    await _assert_ended(client, first["access_token"], second["access_token"])


async def test_logout_with_a_replaced_refresh_token_ends_its_successors(client, store):
    """The order a refresh and a logout sent at the same moment can land in."""
    await _register(client)
    first = await _login(client)
    second = (await _refresh(client, first["refresh_token"])).json()

    response = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": first["refresh_token"]},
        headers=_bearer(first["access_token"]),
    )

    assert response.status_code == 204
    await _assert_ended(client, second["access_token"])
    assert (await _refresh(client, second["refresh_token"])).status_code == 401


async def test_logout_leaves_other_sessions_alone(client, store):
    await _register(client)
    phone, television = await _login(client), await _login(client)

    await client.post("/api/v1/auth/logout", json={"refresh_token": phone["refresh_token"]})

    headers = _bearer(television["access_token"])
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    assert (await _refresh(client, television["refresh_token"])).status_code == 200


async def test_tokens_without_a_session_id_keep_working_until_logout(client, store, db_session):
    registered = await _register(client)
    me = await client.get("/api/v1/auth/me", headers=_bearer(registered["access_token"]))
    user_id = me.json()["id"]
    access = TokenManager.create_access_token(user_id, "viewer@example.com")
    old = TokenManager.create_refresh_token(user_id)
    await RefreshTokenRepository(db_session).create(
        user_id=UUID(user_id),
        token_hash=TokenManager.hash_token(old),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    await db_session.commit()
    assert (await client.get("/api/v1/auth/me", headers=_bearer(access))).status_code == 200
    renewed = await _refresh(client, old)
    assert renewed.status_code == 200

    await client.post("/api/v1/auth/logout", json={"refresh_token": old})

    await _assert_ended(client, renewed.json()["access_token"])


async def test_an_emptied_list_is_refilled_from_the_database(client, store, db_session):
    from app.core.revocation_refill import refill_once

    await _register(client)
    session = await _login(client)
    await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": session["refresh_token"]},
        headers=_bearer(session["access_token"]),
    )
    store.keys.clear()
    await ensure_not_revoked(session["access_token"], _claims(session["access_token"]))

    await refill_once(db_session)

    with pytest.raises(TokenRevokedError):
        await ensure_not_revoked(session["access_token"], _claims(session["access_token"]))
    assert len(store.keys) == 2
    assert max(store.keys.values()) <= 16 * 60


async def test_a_session_begun_by_registering_ends_the_same_way(client, store):
    registered = await _register(client)
    renewed = (await _refresh(client, registered["refresh_token"])).json()

    await client.post("/api/v1/auth/logout", json={"refresh_token": renewed["refresh_token"]})

    await _assert_ended(client, registered["access_token"], renewed["access_token"])


async def test_each_sign_in_is_one_session_row(client, store, db_session):
    registered = await _register(client)
    signed_in = await client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@example.com", "password": "SecurePassword123!"},
        headers={"User-Agent": "living-room-tv"},
    )
    await _refresh(client, signed_in.json()["refresh_token"])

    await client.post("/api/v1/auth/logout", json={"refresh_token": registered["refresh_token"]})

    rows = (await db_session.execute(select(AuthSession))).scalars().all()
    by_device = {row.device: row for row in rows}
    assert len(rows) == 2
    assert by_device["living-room-tv"].amr == ["pwd"]
    assert by_device["living-room-tv"].auth_time is not None
    assert by_device["living-room-tv"].ended_at is None
    assert [row.ended_at is not None for row in rows if row.device != "living-room-tv"] == [True]


async def test_changing_the_password_ends_every_session(client, store, db_session):
    registered = await _register(client)

    response = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "SecurePassword123!", "new_password": "OtherPassword456!"},
        headers=_bearer(registered["access_token"]),
    )

    assert response.status_code < 300, response.text
    (row,) = (await db_session.execute(select(AuthSession))).scalars().all()
    await db_session.refresh(row)
    assert row.ended_at is not None
