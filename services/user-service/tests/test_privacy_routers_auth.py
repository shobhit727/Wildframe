"""Auth contract for the child-account, DSAR and privacy routers (now mounted).

Per route: 401 anonymous, 403 for another user, 2xx for the owner. Requests carry real RS256
tokens verified through the real ``get_current_user_id`` chain (JWKS stubbed, as in
``test_auth_dependencies``); only the database session is swapped for SQLite.
"""

# covers: user-service | POST /api/v1/child-accounts | authn,authz
# covers: user-service | POST /api/v1/child-accounts/{child_id}/confirm | authn,authz
# covers: user-service | DELETE /api/v1/child-accounts/{child_id} | authn,authz
# covers: user-service | POST /api/v1/child-accounts/{child_id}/verify | authn,authz
# covers: user-service | GET /api/v1/child-accounts/{user_id} | authn,authz
# covers: user-service | POST /api/v1/dsar | authn,authz
# covers: user-service | GET /api/v1/dsar/{dsar_id} | authn,authz
# covers: user-service | POST /api/v1/privacy/consent | authn,authz
# covers: user-service | GET /api/v1/privacy/consent | authn,authz
# covers: user-service | GET /api/v1/privacy/preferences | authn,authz
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
import wildframe_auth
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.routes import router as api_router
from app.core.database import get_db_session
from app.core.settings import settings
from app.models import Base
from tests._test_jwks import JWKS, PRIVATE_PEM
from wildframe_auth.verifier import clear_jwks_cache


def _token(sub, role=None) -> str:
    claims = {
        "sub": str(sub),
        "type": "access",
        "aud": settings.JWT_AUDIENCE,
        "iss": settings.JWT_ISSUER,
        "av": 0,
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "iat": datetime.now(UTC),
    }
    if role:
        claims["role"] = role
    return jwt.encode(claims, PRIVATE_PEM, algorithm="RS256", headers={"kid": "k1"})


def hdr(sub, role=None):
    return {"Authorization": f"Bearer {_token(sub, role)}"}


@pytest.fixture(autouse=True)
def _jwks(monkeypatch):
    async def fetch(url):
        return JWKS

    monkeypatch.setattr(wildframe_auth.verifier, "fetch_jwks", fetch)
    clear_jwks_cache()
    yield
    clear_jwks_cache()


@pytest_asyncio.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/auth.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    session = factory()
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = lambda: session
    with TestClient(app) as c:
        yield c
    await session.close()
    await engine.dispose()


CONSENT = {"consent_type": "marketing", "jurisdiction": "GDPR", "granted": True, "version": "1"}


def test_routes_are_mounted_on_the_real_app():
    from app.main import create_app

    paths = set(create_app().openapi()["paths"])
    for p in (
        "/api/v1/child-accounts",
        "/api/v1/child-accounts/{child_id}/verify",
        "/api/v1/child-accounts/{child_id}/confirm",
        "/api/v1/child-accounts/{user_id}",
        "/api/v1/dsar",
        "/api/v1/dsar/{dsar_id}",
        "/api/v1/privacy/consent",
        "/api/v1/privacy/preferences",
    ):
        assert p in paths, p


# ------------------------------------------------------------------ child accounts
def _link(client, parent, child):
    return client.post(
        "/api/v1/child-accounts",
        headers=hdr(parent),
        json={"child_user_id": str(child), "parent_user_id": str(parent)},
    )


def test_child_link_anonymous_401_and_not_persisted(client):
    parent, child = uuid4(), uuid4()
    body = {"child_user_id": str(child), "parent_user_id": str(parent)}
    assert client.post("/api/v1/child-accounts", json=body).status_code == 401
    assert client.get(f"/api/v1/child-accounts/{parent}").status_code == 401
    assert client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(parent)).json() == []


def test_child_link_cannot_claim_another_user_as_parent(client):
    victim_parent, attacker, child = uuid4(), uuid4(), uuid4()
    r = client.post(
        "/api/v1/child-accounts",
        headers=hdr(attacker),
        json={"child_user_id": str(child), "parent_user_id": str(victim_parent)},
    )
    assert r.status_code == 403


def test_child_link_parent_comes_from_the_token_when_body_omits_it(client):
    parent, child = uuid4(), uuid4()
    r = client.post(
        "/api/v1/child-accounts", headers=hdr(parent), json={"child_user_id": str(child)}
    )
    assert r.status_code == 201
    assert r.json()["parent_user_id"] == str(parent)
    assert r.json()["parental_consent_verified"] is False


def test_child_link_owner_201_and_only_parent_reads(client):
    parent, child, other = uuid4(), uuid4(), uuid4()
    assert _link(client, parent, child).status_code == 201
    got = client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(parent))
    assert got.status_code == 200 and [c["child_user_id"] for c in got.json()] == [str(child)]
    assert client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(other)).status_code == 403
    # admins are not parents either: reading children is parent-only
    assert (
        client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(other, "admin")).status_code
        == 403
    )


def test_child_cannot_link_self(client):
    u = uuid4()
    assert _link(client, u, u).status_code == 400


def test_new_link_is_pending_until_the_child_confirms(client):
    parent, child = uuid4(), uuid4()
    rec = _link(client, parent, child).json()
    assert rec["confirmed_at"] is None
    url = f"/api/v1/child-accounts/{rec['id']}/confirm"
    assert client.post(url).status_code == 401
    # neither the requesting parent nor a stranger can confirm on the child's behalf
    assert client.post(url, headers=hdr(parent)).status_code == 403
    assert client.post(url, headers=hdr(uuid4())).status_code == 403
    ok = client.post(url, headers=hdr(child))
    assert ok.status_code == 200 and ok.json()["confirmed_at"] is not None
    # an admin may also confirm
    other = _link(client, parent, uuid4()).json()
    assert (
        client.post(
            f"/api/v1/child-accounts/{other['id']}/confirm", headers=hdr(uuid4(), "admin")
        ).status_code
        == 200
    )


def test_parent_cannot_self_verify_consent(client):
    """The exploit: link any child_user_id, then mark parental consent verified yourself."""
    parent, child, other = uuid4(), uuid4(), uuid4()
    rec = _link(client, parent, child).json()
    client.post(f"/api/v1/child-accounts/{rec['id']}/confirm", headers=hdr(child))
    url = f"/api/v1/child-accounts/{rec['id']}/verify"
    assert client.post(url).status_code == 401
    for caller in (parent, child, other):
        r = client.post(url, headers=hdr(caller))
        assert r.status_code == 403, caller
    got = client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(parent)).json()
    assert got[0]["parental_consent_verified"] is False
    ok = client.post(url, headers=hdr(uuid4(), "admin"))
    assert ok.status_code == 200 and ok.json()["parental_consent_verified"] is True


def test_admin_cannot_verify_a_link_the_child_has_not_confirmed(client):
    parent, child = uuid4(), uuid4()
    rec = _link(client, parent, child).json()
    r = client.post(f"/api/v1/child-accounts/{rec['id']}/verify", headers=hdr(uuid4(), "admin"))
    assert r.status_code == 409


def test_squatted_pending_link_does_not_block_the_real_parent(client):
    squatter, parent, child = uuid4(), uuid4(), uuid4()
    assert _link(client, squatter, child).status_code == 201
    # an unconfirmed request from a stranger must not 409 the real parent
    assert _link(client, parent, child).status_code == 201
    # a repeat by the same requester is still a conflict
    assert _link(client, parent, child).status_code == 409


def test_child_lists_incoming_requests_and_declines_the_squatter(client):
    squatter, parent, child = uuid4(), uuid4(), uuid4()
    rec = _link(client, squatter, child).json()
    inc = f"/api/v1/child-accounts/{child}/incoming"
    assert client.get(inc).status_code == 401
    assert client.get(inc, headers=hdr(uuid4())).status_code == 403
    assert client.get(inc, headers=hdr(squatter)).status_code == 403
    got = client.get(inc, headers=hdr(child)).json()
    assert [g["id"] for g in got] == [rec["id"]]
    url = f"/api/v1/child-accounts/{rec['id']}"
    assert client.delete(url).status_code == 401
    assert client.delete(url, headers=hdr(uuid4())).status_code == 403
    assert client.delete(url, headers=hdr(child)).status_code == 204
    assert client.get(inc, headers=hdr(child)).json() == []
    assert _link(client, parent, child).status_code == 201


def test_child_confirms_only_one_link_and_confirmed_blocks_new_requests(client):
    first, second, child = uuid4(), uuid4(), uuid4()
    a = _link(client, first, child).json()
    b = _link(client, second, child).json()
    assert (
        client.post(f"/api/v1/child-accounts/{a['id']}/confirm", headers=hdr(child)).status_code
        == 200
    )
    # the second pending link cannot also be confirmed
    r = client.post(f"/api/v1/child-accounts/{b['id']}/confirm", headers=hdr(child))
    assert r.status_code == 409
    # a new request answers like any other, so it does not reveal that the child exists
    assert _link(client, uuid4(), child).status_code == 201
    # the confirmed link is still intact
    got = client.get(f"/api/v1/child-accounts/{first}", headers=hdr(first)).json()
    assert got[0]["confirmed_at"] is not None


def test_parent_can_cancel_own_pending_link(client):
    parent, child = uuid4(), uuid4()
    _link(client, parent, child)
    pend = client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(parent)).json()[0]
    assert (
        client.delete(f"/api/v1/child-accounts/{pend['id']}", headers=hdr(parent)).status_code
        == 204
    )


# ------------------------------------------------------------------------------ DSAR
def test_dsar_create_and_get_401_403_2xx(client):
    owner, other = uuid4(), uuid4()
    body = {"user_id": str(owner), "request_type": "access"}
    assert client.post("/api/v1/dsar", json=body).status_code == 401
    # another user cannot file a DSAR in the owner's name
    assert client.post("/api/v1/dsar", headers=hdr(other), json=body).status_code == 403
    r = client.post("/api/v1/dsar", headers=hdr(owner), json=body)
    assert r.status_code == 201 and r.json()["user_id"] == str(owner)
    url = f"/api/v1/dsar/{r.json()['id']}"
    assert client.get(url).status_code == 401
    denied = client.get(url, headers=hdr(other))
    assert denied.status_code == 403 and str(owner) not in denied.text
    assert client.get(url, headers=hdr(owner)).status_code == 200


def test_dsar_subject_comes_from_the_token_when_body_omits_it(client):
    owner = uuid4()
    r = client.post("/api/v1/dsar", headers=hdr(owner), json={"request_type": "deletion"})
    assert r.status_code == 201 and r.json()["user_id"] == str(owner)


def test_dsar_get_unknown_is_404_for_an_authenticated_caller(client):
    assert client.get(f"/api/v1/dsar/{uuid4()}", headers=hdr(uuid4())).status_code == 404


# --------------------------------------------------------------------------- privacy
def test_consent_create_401_403_2xx(client):
    owner, other = uuid4(), uuid4()
    body = {"user_id": str(owner), **CONSENT}
    assert client.post("/api/v1/privacy/consent", json=body).status_code == 401
    assert client.post("/api/v1/privacy/consent", headers=hdr(other), json=body).status_code == 403
    ok = client.post("/api/v1/privacy/consent", headers=hdr(owner), json=body)
    assert ok.status_code == 201 and ok.json()["user_id"] == str(owner)


@pytest.mark.parametrize("path", ["/api/v1/privacy/consent", "/api/v1/privacy/preferences"])
def test_privacy_reads_401_403_2xx_and_admin(client, path):
    owner, other, admin = uuid4(), uuid4(), uuid4()
    client.post("/api/v1/privacy/consent", headers=hdr(owner), json=CONSENT)
    q = f"{path}?user_id={owner}"
    assert client.get(q).status_code == 401
    assert client.get(q, headers=hdr(other)).status_code == 403
    assert client.get(q, headers=hdr(owner)).status_code == 200
    assert client.get(q, headers=hdr(admin, "admin")).status_code == 200
    # no user_id: always the caller's own records, never someone else's
    mine = client.get(path, headers=hdr(other))
    assert mine.status_code == 200
    assert str(owner) not in mine.text


# ------------------------------------------------------------------ repeat requests and blocking
def _incoming(client, child):
    got = client.get(f"/api/v1/child-accounts/{child}/incoming", headers=hdr(child))
    return got.json()


def _sent(client, parent):
    return client.get(f"/api/v1/child-accounts/{parent}", headers=hdr(parent)).json()


def _cancel_and_ask_again(client, parent, child, link_id):
    url = f"/api/v1/child-accounts/{link_id}"
    assert client.delete(url, headers=hdr(parent)).status_code == 204
    again = _link(client, parent, child)
    assert again.status_code == 201, again.text
    return again.json()["id"]


def test_declines_are_limited_and_invisible_to_the_requester(client):
    stranger, child = uuid4(), uuid4()
    link_id = _link(client, stranger, child).json()["id"]
    url = f"/api/v1/child-accounts/{link_id}"
    before = _sent(client, stranger)
    assert client.delete(url, headers=hdr(child)).status_code == 204
    assert _sent(client, stranger) == before  # looks exactly like a pending request
    assert _link(client, stranger, child).status_code == 409
    assert _incoming(client, child) == []
    assert client.post(f"{url}/confirm", headers=hdr(child)).status_code == 404

    _cancel_and_ask_again(client, stranger, child, link_id)  # one more chance
    assert [r["id"] for r in _incoming(client, child)] == [link_id]
    assert client.delete(url, headers=hdr(child)).status_code == 204
    for _ in range(3):
        _cancel_and_ask_again(client, stranger, child, link_id)
        assert _incoming(client, child) == []


def test_child_can_block_a_requester(client):
    stranger, child = uuid4(), uuid4()
    link_id = _link(client, stranger, child).json()["id"]
    url = f"/api/v1/child-accounts/{link_id}/block"
    assert client.post(url).status_code == 401
    assert client.post(url, headers=hdr(stranger)).status_code == 403
    assert client.post(url, headers=hdr(uuid4())).status_code == 403
    before = _sent(client, stranger)
    assert client.post(url, headers=hdr(child)).status_code == 204
    assert _sent(client, stranger) == before
    _cancel_and_ask_again(client, stranger, child, link_id)
    assert _incoming(client, child) == []


def test_blocking_a_confirmed_requester_ends_the_link(client):
    parent, child = uuid4(), uuid4()
    link_id = _link(client, parent, child).json()["id"]
    base = f"/api/v1/child-accounts/{link_id}"
    assert client.post(f"{base}/confirm", headers=hdr(child)).status_code == 200
    assert client.post(f"{base}/block", headers=hdr(child)).status_code == 204
    assert _sent(client, parent)[0]["confirmed_at"] is None


def test_a_child_is_shown_only_a_few_requests_at_once(client):
    child = uuid4()
    ids = [_link(client, uuid4(), child).json()["id"] for _ in range(7)]
    assert [r["id"] for r in _incoming(client, child)] == ids[:5]
    client.delete(f"/api/v1/child-accounts/{ids[0]}", headers=hdr(child))
    assert [r["id"] for r in _incoming(client, child)] == ids[1:6]


def test_one_account_cannot_request_endless_children(client):
    stranger = uuid4()
    first = None
    for _ in range(10):
        r = _link(client, stranger, uuid4())
        assert r.status_code == 201
        first = first or r.json()["id"]
    client.delete(f"/api/v1/child-accounts/{first}", headers=hdr(stranger))
    assert _link(client, stranger, uuid4()).status_code == 429


def test_a_child_can_page_to_a_parent_behind_strangers(client):
    child, parent = uuid4(), uuid4()
    for _ in range(5):
        _link(client, uuid4(), child)
    real = _link(client, parent, child).json()["id"]
    url = f"/api/v1/child-accounts/{child}/incoming"
    first = client.get(url, headers=hdr(child))
    assert first.headers["X-Total-Count"] == "6" and len(first.json()) == 5
    rest = client.get(url, headers=hdr(child), params={"offset": 5}).json()
    assert [r["id"] for r in rest] == [real]
    assert client.get(url, headers=hdr(child), params={"limit": 6}).status_code == 422
