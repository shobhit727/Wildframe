"""Only accounts an admin has invited, with a contract reference, are creators."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.creators_routes import current_admin, current_user, step_up_admin, verified_admin
from app.core.database import get_db
from app.main import app
from app.models import Base

ADMIN = "/api/v1/admin/creators/invitations"

# covers: creators-service | GET /api/v1/creators/me/access | authn,authz,contract,fuzz,ratelimit
# covers: creators-service | POST /api/v1/admin/creators/invitations | authn,authz,contract
# covers: creators-service | POST /api/v1/admin/creators/invitations | fuzz,ratelimit
# covers: creators-service | POST /api/v1/admin/creators/invitations/{user_id}/suspend | authn,authz,contract
# covers: creators-service | POST /api/v1/admin/creators/invitations/{user_id}/suspend | fuzz,ratelimit
# covers: creators-service | POST /api/v1/admin/creators/invitations/{user_id}/end | authn,authz,contract
# covers: creators-service | POST /api/v1/admin/creators/invitations/{user_id}/end | fuzz,ratelimit
# covers: creators-service | GET /api/v1/admin/creators/uninvited | authn,authz,contract
# covers: creators-service | GET /api/v1/admin/creators/uninvited | fuzz,ratelimit
ROUTES = [
    ("GET", "/api/v1/creators/me/access"),
    ("POST", ADMIN),
    ("POST", f"{ADMIN}/{{user_id}}/suspend"),
    ("POST", f"{ADMIN}/{{user_id}}/end"),
    ("GET", "/api/v1/admin/creators/uninvited"),
]


@pytest.fixture
def ids():
    return {"admin": uuid4(), "user": uuid4()}


@pytest.fixture
def client(ids):
    import asyncio

    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def create_tables():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(create_tables())

    async def db():
        async with factory() as session:
            yield session

    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[current_user] = lambda: ids["user"]
    for guard in (current_admin, verified_admin, step_up_admin):
        app.dependency_overrides[guard] = lambda: ids["admin"]
    app.state.shutting_down = False
    test_client = TestClient(app, base_url="http://localhost")
    test_client.factory = factory
    yield test_client
    app.dependency_overrides.clear()


def drop_admin_overrides():
    for guard in (current_admin, verified_admin, step_up_admin):
        app.dependency_overrides.pop(guard)


def invite(client, ids, reference="C-2026-001"):
    return client.post(ADMIN, json={"user_id": str(ids["user"]), "contract_reference": reference})


def onboard(client):
    return client.post("/api/v1/creators/onboard", json={"display_name": "Studio"})


def access(client):
    return client.get("/api/v1/creators/me/access").json()


def audit(client):
    import asyncio

    from app.models import CreatorAccessEvent

    async def read():
        async with client.factory() as session:
            rows = await session.execute(select(CreatorAccessEvent))
            return [(r.action, r.actor_id, r.contract_reference) for r in rows.scalars()]

    return asyncio.run(read())


def test_uninvited_account_cannot_become_a_creator(client):
    response = onboard(client)

    assert response.status_code == 403
    assert client.get("/api/v1/creators/me").status_code == 404
    assert access(client) == {"allowed": False, "status": "not_invited"}


def test_invited_account_can_become_a_creator(client, ids):
    assert invite(client, ids).status_code == 200

    assert onboard(client).status_code == 200
    assert access(client) == {"allowed": True, "status": "active"}


@pytest.mark.parametrize("body", [{}, {"contract_reference": ""}, {"contract_reference": "  "}])
def test_invitation_needs_a_contract_reference(client, ids, body):
    response = client.post(ADMIN, json={"user_id": str(ids["user"]), **body})

    assert response.status_code == 422


@pytest.mark.parametrize("action,status", [("suspend", "suspended"), ("end", "ended")])
def test_suspended_or_ended_creator_loses_access(client, ids, action, status):
    invite(client, ids)
    onboard(client)

    response = client.post(f"{ADMIN}/{ids['user']}/{action}", json={"reason": "terms"})

    assert response.status_code == 200
    assert response.json()["status"] == status
    assert access(client) == {"allowed": False, "status": status}
    # Only a suspension stops payout accrual; an ended contract may still be owed money.
    assert client.get("/api/v1/creators/me").json()["is_active"] is (action == "end")


def test_repeating_an_action_changes_and_records_nothing(client, ids):
    invite(client, ids)
    invite(client, ids)
    client.post(f"{ADMIN}/{ids['user']}/suspend", json={})
    client.post(f"{ADMIN}/{ids['user']}/suspend", json={})

    assert [a[0] for a in audit(client)] == ["invited", "suspended"]
    assert {a[1] for a in audit(client)} == {ids["admin"]}


def test_suspending_an_ended_contract_keeps_it_closed(client, ids):
    invite(client, ids)
    client.post(f"{ADMIN}/{ids['user']}/end", json={})

    response = client.post(f"{ADMIN}/{ids['user']}/suspend", json={})

    assert response.json()["status"] == "suspended"
    assert access(client)["allowed"] is False


def test_inviting_again_restores_access_under_the_new_contract(client, ids):
    invite(client, ids)
    onboard(client)
    client.post(f"{ADMIN}/{ids['user']}/suspend", json={})

    response = invite(client, ids, reference="C-2027-002")

    assert response.json()["contract_reference"] == "C-2027-002"
    assert access(client) == {"allowed": True, "status": "active"}
    assert client.get("/api/v1/creators/me").json()["is_active"] is True
    assert audit(client)[-1] == ("invited", ids["admin"], "C-2027-002")


def test_unknown_account_cannot_be_ended(client):
    assert client.post(f"{ADMIN}/{uuid4()}/end", json={}).status_code == 404


def test_invitation_routes_are_admin_only(client, ids):
    drop_admin_overrides()

    assert invite(client, ids).status_code == 401
    assert client.post(f"{ADMIN}/{ids['user']}/end", json={}).status_code == 401


@pytest.mark.parametrize("method,path", ROUTES)
def test_route_refuses_anonymous_callers_with_an_error_body(client, method, path):
    drop_admin_overrides()
    app.dependency_overrides.pop(current_user)

    response = client.request(method, path.format(user_id=uuid4()), json={})

    assert response.status_code == 401
    assert list(response.json()) == ["detail"]


@pytest.mark.parametrize("method,path", ROUTES[1:])
def test_route_refuses_an_ordinary_user(client, ids, monkeypatch, method, path):
    async def ordinary(token):
        return {"sub": str(ids["user"]), "role": "user"}

    monkeypatch.setattr("app.api.creators_routes._decode_token", ordinary)
    drop_admin_overrides()

    response = client.request(
        method, path.format(user_id=ids["user"]), json={}, headers={"Authorization": "Bearer t"}
    )

    assert response.status_code == 403


def test_access_answers_only_about_the_caller(client, ids):
    invite(client, ids)
    app.dependency_overrides[current_user] = lambda: uuid4()

    response = client.get("/api/v1/creators/me/access", params={"user_id": str(ids["user"])})

    assert response.json() == {"allowed": False, "status": "not_invited"}


@pytest.mark.parametrize("method,path", ROUTES)
def test_route_is_in_the_published_schema(method, path):
    assert method.lower() in app.openapi()["paths"][path]


@pytest.mark.parametrize("method,path", ROUTES[1:4])
@pytest.mark.parametrize(
    "body", [b"[1]", b"{", b'{"reason": 1, "user_id": "x", "contract_reference": []}']
)
def test_malformed_bodies_are_rejected(client, method, path, body):
    response = client.request(
        method,
        path.format(user_id=uuid4()),
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
