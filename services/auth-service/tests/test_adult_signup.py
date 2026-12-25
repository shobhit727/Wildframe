"""Accounts are for adults, and a fresh sign-in can be proved to user-service."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from app.core import rate_limit
from app.core.database import get_db
from app.core.events import get_event_publisher
from app.main import app
from app.models import User
from app.security import TokenManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from wildframe_compliance.ages import today_utc

# covers: auth-service | POST /api/v1/auth/step-up/account | authn,authz,contract,fuzz,ratelimit
STEP_UP = "/api/v1/auth/step-up/account"
PASSWORD = "correct-horse-battery-staple-42!"


class FakeRedisFlags:
    def __init__(self):
        self.keys: set[str] = set()

    async def set(self, key, value, ex=None):
        self.keys.add(key)

    async def exists(self, key):
        return int(key in self.keys)


@pytest_asyncio.fixture
async def client(db_session):
    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    fake = FakeRedisFlags()
    with (
        patch("app.api.routes.auth.has_flag", new=rate_limit.has_flag),
        patch.object(rate_limit, "_get_client", return_value=fake),
    ):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http
    app.dependency_overrides.clear()


def born(years_ago: int, days_later: int = 0) -> str:
    day = today_utc()
    if (day.month, day.day) == (2, 29):
        day = day.replace(day=28)
    return (day.replace(year=day.year - years_ago) + timedelta(days=days_later)).isoformat()


async def register(client, email, birth_date, **headers):
    body = {"email": email, "password": PASSWORD}
    if birth_date is not None:
        body["birth_date"] = birth_date
    return await client.post("/api/v1/auth/register", json=body, headers=headers)


async def user_count(db_session) -> int:
    return (await db_session.execute(select(func.count(User.id)))).scalar_one()


@pytest.mark.parametrize("birth_date", [born(17), born(18, days_later=1), born(5)])
async def test_under_18_is_refused_and_no_account_exists(client, db_session, birth_date):
    response = await register(client, "young@example.com", birth_date)

    assert response.status_code == 403
    assert "teen profile" in response.text
    assert await user_count(db_session) == 0


async def test_an_older_date_cannot_be_tried_straight_after(client, db_session):
    await register(client, "retry@example.com", born(15))

    response = await register(client, "Retry@example.com", born(30))

    assert response.status_code == 403
    assert await user_count(db_session) == 0


async def test_the_18th_birthday_counts(client):
    assert (await register(client, "today@example.com", born(18))).status_code == 201


@pytest.mark.parametrize("birth_date", [None, born(-1), born(130), "yesterday"])
async def test_a_missing_or_impossible_date_is_refused(client, db_session, birth_date):
    assert (await register(client, "odd@example.com", birth_date)).status_code == 422
    assert await user_count(db_session) == 0


async def test_the_event_says_an_adult_signed_up_and_carries_no_birth_date(client):
    publish = AsyncMock()
    with patch.object(get_event_publisher(), "publish", publish):
        response = await register(
            client, "adult@example.com", born(40), **{"X-Viewer-Country": "gb"}
        )

    assert response.status_code == 201
    payload = publish.await_args.args[0].payload
    assert set(payload) == {"user_id", "email", "adult_declared", "country"}
    assert payload["adult_declared"] is True
    assert payload["country"] == "GB"


async def test_account_step_up_needs_the_password_and_opens_nothing_else(client):
    access = (await register(client, "holder@example.com", born(40))).json()["access_token"]
    headers = {"Authorization": f"Bearer {access}"}

    with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=True)):
        wrong = await client.post(
            "/api/v1/auth/step-up/account", json={"password": "not-it"}, headers=headers
        )
        right = await client.post(
            "/api/v1/auth/step-up/account", json={"password": PASSWORD}, headers=headers
        )

    assert wrong.status_code == 401
    token = right.json()["step_up_token"]
    claims = TokenManager.verify_token(token, token_type="account_step_up")
    assert claims["sub"] == TokenManager.verify_token(access)["sub"]
    assert "role" not in claims
    as_access = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert as_access.status_code == 401


async def test_step_up_attempts_are_limited(client):
    access = (await register(client, "limited@example.com", born(40))).json()["access_token"]

    with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=False)):
        response = await client.post(
            "/api/v1/auth/step-up/account",
            json={"password": PASSWORD},
            headers={"Authorization": f"Bearer {access}"},
        )

    assert response.status_code == 429


def test_the_schema_declares_the_step_up_route():
    assert list(app.openapi()["paths"][STEP_UP]) == ["post"]


async def test_step_up_needs_a_token(client):
    response = await client.post(STEP_UP, json={"password": PASSWORD})

    assert response.status_code in (401, 403)


async def test_step_up_cannot_use_another_accounts_password(client):
    first = (await register(client, "one@example.com", born(40))).json()["access_token"]
    body = {"email": "two@example.com", "birth_date": born(40)}
    await client.post("/api/v1/auth/register", json={**body, "password": "another-" + PASSWORD})

    with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=True)):
        response = await client.post(
            STEP_UP,
            json={"password": "another-" + PASSWORD},
            headers={"Authorization": f"Bearer {first}"},
        )

    assert response.status_code == 401


async def test_step_up_refuses_junk_without_a_server_error(client):
    access = (await register(client, "junk@example.com", born(40))).json()["access_token"]
    headers = {"Authorization": f"Bearer {access}", "Content-Type": "application/json"}

    with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=True)):
        for body in (b"", b"{", b"[]", b'{"password": 1}', b'{"password": ""}', b"\xff"):
            response = await client.post(STEP_UP, content=body, headers=headers)
            assert 400 <= response.status_code < 500, body
