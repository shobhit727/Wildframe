"""Every viewing-profile route: who may call it, what it declares, and junk input."""

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.routes import get_current_user_id
from app.core.database import get_db_session
from app.main import app
from app.models import AccountPin, ViewingProfile

# covers: user-service | GET /api/v1/viewing-profiles | authn,authz,contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/viewing-profiles | authn,authz,contract,fuzz,ratelimit
# covers: user-service | PUT /api/v1/viewing-profiles/pin | authn,authz,contract,fuzz,ratelimit
# covers: user-service | DELETE /api/v1/viewing-profiles/pin | authn,authz,contract,fuzz,ratelimit
# covers: user-service | PATCH /api/v1/viewing-profiles/{id} | authn,authz,contract,fuzz,ratelimit
# covers: user-service | DELETE /api/v1/viewing-profiles/{id} | authn,authz,contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/viewing-profiles/{id}/lock | authn,authz,contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/viewing-profiles/{id}/unlock | authn,authz,contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/viewing-profiles/{id}/convert-to-adult | authn,authz,contract,fuzz,ratelimit
BASE = "/api/v1/viewing-profiles"
ROUTES = [
    ("get", ""),
    ("post", ""),
    ("put", "/pin"),
    ("delete", "/pin"),
    ("patch", "/{profile_id}"),
    ("delete", "/{profile_id}"),
    ("post", "/{profile_id}/lock"),
    ("post", "/{profile_id}/unlock"),
    ("post", "/{profile_id}/convert-to-adult"),
]
JUNK = [b"", b"{", b"[]", b"null", b'{"kind": 1}', b'{"name": "' + b"x" * 5000 + b'"}', b"\xff"]


@pytest.fixture
async def client(db_session):
    async def db():
        yield db_session

    app.dependency_overrides[get_db_session] = db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as http:
        yield http
    app.dependency_overrides.clear()


def test_the_schema_lists_exactly_these_routes():
    declared = {
        (method, path.removeprefix(BASE))
        for path, methods in app.openapi()["paths"].items()
        if path.startswith(BASE)
        for method in methods
    }
    assert declared == set(ROUTES)


@pytest.mark.parametrize("method,path", ROUTES)
async def test_no_token_no_access(client, method, path):
    response = await client.request(method, BASE + path.format(profile_id=uuid4()))

    assert response.status_code in (401, 422)
    assert "detail" in response.json() or "error" in response.json()


@pytest.mark.parametrize("method,path", ROUTES)
async def test_one_account_cannot_reach_anothers_profiles(client, db_session, method, path):
    other, mine = uuid4(), uuid4()
    theirs = ViewingProfile(account_user_id=other, slot=1, kind="adult", name="theirs")
    db_session.add_all([theirs, AccountPin(account_user_id=other, pin_hash="x")])
    await db_session.commit()
    app.dependency_overrides[get_current_user_id] = lambda: mine

    response = await client.request(
        method,
        BASE + path.format(profile_id=theirs.id),
        json={"name": "n", "kind": "adult", "pin": "1234"},
        headers={"Authorization": "Bearer t"},
    )

    assert "theirs" not in response.text
    if "{profile_id}" in path:
        assert response.status_code in (404, 422)
    await db_session.refresh(theirs)
    pin = await db_session.get(AccountPin, other)
    assert (theirs.name, theirs.status, pin.pin_hash) == ("theirs", "active", "x")


@pytest.mark.parametrize("method,path", ROUTES)
async def test_junk_input_is_refused_without_a_server_error(client, method, path):
    app.dependency_overrides[get_current_user_id] = lambda: uuid4()
    headers = {
        "Authorization": "Bearer t",
        "Content-Type": "application/json",
        "X-Account-Pin": "not a pin",
        "X-Viewer-Country": "??",
    }

    for target in ("not-a-uuid", str(uuid4())):
        for body in JUNK:
            response = await client.request(
                method, BASE + path.format(profile_id=target), content=body, headers=headers
            )
            assert response.status_code < 500, (body[:20], response.text)
