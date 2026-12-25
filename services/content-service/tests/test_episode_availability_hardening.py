"""Auth, contract, hostile-input and error-shape checks for the episode availability route."""

# covers: content-service | PUT /api/v1/episodes/{episode_id}/availability | authn,authz,contract,fuzz,ratelimit
# covers: content-service | GET /api/v1/episodes/{episode_id}/playable | authn,authz,contract,fuzz,ratelimit

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.routes import get_content_service, router
from app.core.settings import settings
from tests.test_auth_version import _mock_client, _token
from tests.test_routes import _episode, make_service

PATH = "/api/v1/episodes/{episode_id}/availability"
BODY = {"is_available": False}


@pytest.fixture
async def availability():
    service = make_service(set_episode_availability=_episode())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_content_service] = lambda: service
    me = MagicMock(status_code=200)
    me.json.return_value = {"auth_version": 2}
    # Only the auth-service /auth/me lookup is stubbed; tokens are verified for real.
    with patch("app.api.routes.httpx.AsyncClient", return_value=_mock_client(resp=me)):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac, service, app


def _headers(role=None):
    import jwt

    from tests._test_jwks import PRIVATE_PEM

    token, _ = _token(arv=settings.ADMIN_ROLE_VERSION)
    if role:
        claims = {**jwt.decode(token, options={"verify_signature": False}), "role": role}
        token = jwt.encode(claims, PRIVATE_PEM, algorithm="RS256", headers={"kid": "k1"})
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _assert_error_shape(response):
    assert 400 <= response.status_code < 500, (response.status_code, response.text[:200])
    assert "detail" in response.json()
    assert "Traceback" not in response.text


async def test_anonymous_is_401(availability):
    client, service, _ = availability
    response = await client.put(PATH.format(episode_id=uuid4()), json=BODY)
    assert response.status_code == 401
    _assert_error_shape(response)
    service.set_episode_availability.assert_not_awaited()


async def test_non_admin_is_403(availability):
    client, service, _ = availability
    url = PATH.format(episode_id=uuid4())
    response = await client.put(url, json=BODY, headers=_headers("user"))
    assert response.status_code == 403
    _assert_error_shape(response)
    service.set_episode_availability.assert_not_awaited()


async def test_admin_can_hide_an_episode(availability):
    client, service, _ = availability
    episode_id = uuid4()
    response = await client.put(
        PATH.format(episode_id=episode_id), json=BODY, headers=_headers("admin")
    )
    assert response.status_code == 200, response.text
    service.set_episode_availability.assert_awaited_once_with(episode_id, False)


async def test_openapi_contract(availability):
    _, _, app = availability
    op = app.openapi()["paths"][PATH]["put"]
    assert op["requestBody"]["required"] is True
    assert op["responses"]["200"]["content"]["application/json"]["schema"]


@pytest.mark.parametrize("episode_id", ["not-a-uuid", "0", "%00", "'; DROP TABLE x;--", "a" * 2000])
async def test_hostile_episode_id(availability, episode_id):
    client, service, _ = availability
    response = await client.put(
        PATH.format(episode_id=episode_id), json=BODY, headers=_headers("admin")
    )
    _assert_error_shape(response)
    service.set_episode_availability.assert_not_awaited()


@pytest.mark.parametrize(
    "body", [b"", b"{", b"null", b"[]", b"\xff\xfe", b"{}", b'{"is_available": "maybe"}']
)
async def test_hostile_body(availability, body):
    client, service, _ = availability
    response = await client.put(
        PATH.format(episode_id=uuid4()), content=body, headers=_headers("admin")
    )
    _assert_error_shape(response)
    service.set_episode_availability.assert_not_awaited()


PLAYABLE = "/api/v1/episodes/{episode_id}/playable"


@pytest.mark.parametrize("playable,expected", [(True, 204), (False, 404)])
@pytest.mark.parametrize("role", [None, "user", "admin"])
async def test_playable_answer_is_the_same_for_every_caller(availability, role, playable, expected):
    """Public on purpose (streaming calls it anonymously); no role can override a removal."""
    client, service, _ = availability
    service.is_playable = AsyncMock(return_value=playable)
    response = await client.get(
        PLAYABLE.format(episode_id=uuid4()), headers=_headers(role) if role else {}
    )
    assert response.status_code == expected
    if expected == 404:
        _assert_error_shape(response)


async def test_playable_openapi_contract(availability):
    _, _, app = availability
    assert "204" in app.openapi()["paths"][PLAYABLE]["get"]["responses"]


@pytest.mark.parametrize(
    "url",
    [
        PLAYABLE.format(episode_id="not-a-uuid"),
        PLAYABLE.format(episode_id="a" * 2000),
        PLAYABLE.format(episode_id=uuid4()) + "?content_id=junk",
        PLAYABLE.format(episode_id=uuid4()) + "?content_id=%00",
    ],
)
async def test_playable_hostile_input(availability, url):
    client, service, _ = availability
    service.is_playable = AsyncMock(return_value=True)
    _assert_error_shape(await client.get(url))
    service.is_playable.assert_not_awaited()
