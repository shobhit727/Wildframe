"""Studios: the role table over every route, members, invitations and the access check.

Runs against a real PostgreSQL: the owner and single-use rules rest on row locks.
"""

import asyncio
import hashlib
import os
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import access, studio_access
from app.api import creators_routes, studio_auth
from app.api.creators_routes import current_user
from app.core.database import get_db
from app.main import app
from app.models import (
    Base,
    CreatorAccount,
    InvitationStatus,
    MemberStatus,
    Studio,
    StudioAuditEvent,
    StudioInvitation,
    StudioMember,
    StudioRole,
    StudioStatus,
    StudioTitleGrant,
)
from app.repositories import CreatorAccountRepository

# covers: creators-service | GET /api/v1/studio/me | authn,authz,contract
# covers: creators-service | POST /api/v1/studio/invitations/accept | authn,authz,contract
# covers: creators-service | GET /api/v1/studio/{studio_id}/members | authn,authz,contract
# covers: creators-service | PATCH /api/v1/studio/{studio_id}/members/{member_id} | authn,authz,contract
# covers: creators-service | DELETE /api/v1/studio/{studio_id}/members/{member_id} | authn,authz,contract
# covers: creators-service | POST /api/v1/studio/{studio_id}/invitations | authn,authz,contract
# covers: creators-service | PATCH /api/v1/studio/{studio_id}/settings | authn,authz,contract
# covers: creators-service | GET /api/v1/studio/{studio_id}/log | authn,authz,contract
# covers: creators-service | GET /internal/studio-access | authn,authz,contract
# covers: creators-service | GET /api/v1/studio/me | fuzz,ratelimit
# covers: creators-service | POST /api/v1/studio/invitations/accept | fuzz,ratelimit
# covers: creators-service | GET /api/v1/studio/{studio_id}/members | fuzz,ratelimit
# covers: creators-service | PATCH /api/v1/studio/{studio_id}/members/{member_id} | fuzz,ratelimit
# covers: creators-service | DELETE /api/v1/studio/{studio_id}/members/{member_id} | fuzz,ratelimit
# covers: creators-service | POST /api/v1/studio/{studio_id}/invitations | fuzz,ratelimit
# covers: creators-service | PATCH /api/v1/studio/{studio_id}/settings | fuzz,ratelimit
# covers: creators-service | GET /api/v1/studio/{studio_id}/log | fuzz,ratelimit
# covers: creators-service | GET /internal/studio-access | fuzz,ratelimit

STUDIO, OTHER = UUID(int=100), UUID(int=200)
ROLES = ["owner", "publisher", "uploader", "analyst", "finance"]
USERS = {name: UUID(int=i) for i, name in enumerate(ROLES, start=100)}
USERS |= {"removed": UUID(int=110), "outsider": UUID(int=111), "other_owner": OTHER}
EVERY = set(ROLES)

#: Who may take each action.
TABLE = {
    "view_titles": {"owner", "publisher", "uploader", "analyst"},
    "view_title_names": EVERY,
    "edit_content": {"owner", "publisher", "uploader"},
    "release": {"owner", "publisher"},
    "view_stats": {"owner", "publisher", "analyst", "finance"},
    "view_earnings": {"owner", "finance"},
    "change_payout": {"owner"},
    "propose_payout": {"owner", "finance"},
    "manage_members": {"owner"},
    "view_log": {"owner"},
    "answer_notices": {"owner", "publisher"},
}

BASE = "/api/v1/studio"
#: Every studio route -> (body, roles that get through, success status).
ROUTES = {
    ("GET", "/{studio_id}/members"): (None, TABLE["manage_members"], 200),
    ("PATCH", "/{studio_id}/members/{member_id}"): (
        {"role": "analyst"},
        TABLE["manage_members"],
        200,
    ),
    ("DELETE", "/{studio_id}/members/{member_id}"): (None, TABLE["manage_members"], 204),
    ("POST", "/{studio_id}/invitations"): (
        {"email": "new@example.com", "role": "analyst"},
        TABLE["manage_members"],
        200,
    ),
    ("PATCH", "/{studio_id}/settings"): (
        {"two_person_approval": True},
        TABLE["manage_members"],
        200,
    ),
    ("GET", "/{studio_id}/log"): (None, TABLE["view_log"], 200),
}
#: Not about one studio: any signed-in user.
OWN_ROUTES = {("GET", "/me"), ("POST", "/invitations/accept")}


@pytest.fixture
async def factory():
    url = os.environ.get("TEST_DATABASE_URL")
    container = None
    if not url:
        from testcontainers.postgres import PostgresContainer

        container = PostgresContainer("postgres:15")
        container.start()
        url = container.get_connection_url()
    url = url.replace("+psycopg2", "+asyncpg").replace("postgresql://", "postgresql+asyncpg://")
    name = f"studios_{uuid4().hex}"
    root = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with root.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(url.rsplit("/", 1)[0] + f"/{name}", pool_size=10)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()
    async with root.connect() as conn:
        await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await root.dispose()
    if container:
        container.stop()


@pytest.fixture
async def seeded(factory):
    """One studio with a member of each role and a removed one, and a second studio."""
    async with factory() as db:
        db.add(Studio(id=STUDIO, name="One", status=StudioStatus.ACTIVE))
        db.add(Studio(id=OTHER, name="Two", status=StudioStatus.ACTIVE))
        await db.flush()
        for role in ROLES:
            db.add(
                StudioMember(
                    studio_id=STUDIO, user_id=USERS[role], role=StudioRole(role), all_titles=True
                )
            )
        db.add(
            StudioMember(
                studio_id=STUDIO,
                user_id=USERS["removed"],
                role=StudioRole.OWNER,
                all_titles=True,
                status=MemberStatus.REMOVED,
            )
        )
        db.add(StudioMember(studio_id=OTHER, user_id=OTHER, role=StudioRole.OWNER, all_titles=True))
        await db.commit()
    return factory


@pytest.fixture
async def api(seeded, monkeypatch):
    """Signed in as ``api.user``; step-up passes unless ``api.step_up`` is False."""

    async def db():
        async with seeded() as session:
            yield session

    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = db
    app.state.shutting_down = False
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        client.user = "owner"
        client.step_up = True
        client.email = "new@example.com"
        client.verified = True

        app.dependency_overrides[current_user] = lambda: USERS.get(client.user, client.user)

        async def redeem(user_id, grant):
            if not client.step_up:
                raise HTTPException(status_code=403, detail="Step-up authentication required")

        async def account(authorization):
            user_id = USERS.get(client.user, client.user)
            return {"id": str(user_id), "email": client.email, "email_verified": client.verified}

        monkeypatch.setattr(studio_auth, "redeem_step_up", redeem)
        monkeypatch.setattr(studio_auth, "current_account", account)
        yield client
    app.dependency_overrides.clear()


def url(path, member="publisher"):
    return BASE + path.format(studio_id=STUDIO, member_id=USERS[member])


async def send(api, method, path, body=None, user="owner", member="publisher"):
    api.user = user
    return await api.request(method, url(path, member), json=body)


async def invite(api, role="analyst", email="new@example.com", **extra):
    body = {"email": email, "role": role} | extra
    return await send(api, "POST", "/{studio_id}/invitations", body)


async def accept(api, token, user=None, email="new@example.com"):
    api.user, api.email = user or uuid4(), email
    return await api.post(f"{BASE}/invitations/accept", json={"token": token})


async def member_of(factory, user_id, studio_id=STUDIO):
    async with factory() as db:
        return await db.get(StudioMember, (studio_id, user_id))


# ------------------------------------------------------------------ role table


def test_the_role_table():
    assert {a: {r.value for r in roles} for a, roles in studio_access.ROLES.items()} == TABLE


def test_every_studio_route_is_in_the_table():
    mounted = {
        (method.upper(), path.removeprefix(BASE))
        for path, methods in app.openapi()["paths"].items()
        if path.startswith(BASE)
        for method in methods
    }
    assert mounted == set(ROUTES) | OWN_ROUTES


@pytest.mark.parametrize("who", list(USERS))
@pytest.mark.parametrize("route", list(ROUTES), ids=lambda r: f"{r[0]} {r[1]}")
async def test_every_route_by_every_role(api, route, who):
    body, allowed, success = ROUTES[route]
    response = await send(api, *route, body, user=who)
    if who in allowed:
        expected = success
    elif who in ROLES:
        expected = 403
    else:  # removed, a stranger, another studio's owner
        expected = 404
    assert response.status_code == expected, response.text


@pytest.mark.parametrize("who", ROLES)
@pytest.mark.parametrize("action", list(TABLE))
async def test_the_access_check_by_every_role(api, action, who):
    api.user = who
    response = await api.get(
        "/internal/studio-access",
        params={"studio": str(STUDIO), "action": action, "content": str(uuid4())},
    )
    assert response.status_code == 200
    assert response.json()["allowed"] is (who in TABLE[action])
    assert response.headers["cache-control"] == "private, max-age=30"


@pytest.mark.parametrize(
    "who,params",
    [
        ("removed", {}),
        ("outsider", {}),
        ("other_owner", {}),
        ("owner", {"action": "no_such_action"}),
        ("owner", {"studio": str(uuid4())}),
        ("owner", {"user": str(uuid4())}),
    ],
)
async def test_the_access_check_says_no(api, who, params):
    api.user = who
    query = {"studio": str(STUDIO), "action": "view_log"} | params
    response = await api.get("/internal/studio-access", params=query)
    assert response.json() == {"allowed": False, "role": None, "all_titles": False}


async def test_the_access_check_needs_a_token(api):
    app.dependency_overrides.pop(current_user)
    response = await api.get(
        "/internal/studio-access", params={"studio": str(STUDIO), "action": "view_log"}
    )
    assert response.status_code == 401
    for method, path in list(ROUTES) + list(OWN_ROUTES):
        refused = await api.request(method, url(path), json=ROUTES.get((method, path), [None])[0])
        assert refused.status_code == 401, (method, path, refused.text)


async def test_a_title_list_limits_a_member(seeded):
    listed, unlisted = uuid4(), uuid4()
    user = USERS["uploader"]
    async with seeded() as db:
        member = await db.get(StudioMember, (STUDIO, user))
        member.all_titles = False
        db.add(StudioTitleGrant(studio_id=STUDIO, user_id=user, content_id=listed))
        await db.commit()

        async def may(action, content):
            return await studio_access.decide(db, user, STUDIO, action, content) is not None

        assert await may("edit_content", listed)
        assert not await may("edit_content", unlisted)
        assert await may("edit_content", None)  # a new draft has no id yet
        assert not await may("view_titles", None)


@pytest.mark.parametrize("status", [StudioStatus.SUSPENDED, StudioStatus.ENDED])
async def test_a_studio_that_is_not_active_changes_nothing(api, seeded, status):
    async with seeded() as db:
        await db.execute(update(Studio).where(Studio.id == STUDIO).values(status=status))
        await db.commit()
        for action in TABLE:
            allowed = await studio_access.decide(db, USERS["owner"], STUDIO, action, uuid4())
            assert (allowed is None) is (action in studio_access.NEEDS_ACTIVE_STUDIO), action
    assert (await invite(api)).status_code == 403


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/api/v1/studio/not-an-id/members", None),
        ("GET", "/api/v1/studio/not-an-id/log", None),
        ("GET", f"/api/v1/studio/{STUDIO}/log?limit=100000", None),
        ("PATCH", f"/api/v1/studio/{STUDIO}/members/not-an-id", b"{}"),
        ("DELETE", f"/api/v1/studio/{STUDIO}/members/not-an-id", None),
        ("POST", f"/api/v1/studio/{STUDIO}/invitations", b'{"email": "x", "role": "root"}'),
        ("POST", f"/api/v1/studio/{STUDIO}/invitations", b"{"),
        ("POST", "/api/v1/studio/invitations/accept", b'{"token": ""}'),
        ("PATCH", f"/api/v1/studio/{STUDIO}/settings", b"[1]"),
        ("GET", "/internal/studio-access?studio=x&action=view_log", None),
        ("GET", f"/internal/studio-access?studio={STUDIO}", None),
    ],
)
async def test_malformed_requests_are_rejected_with_an_error_body(api, method, path, body):
    headers = {"Content-Type": "application/json"}
    response = await api.request(method, path, content=body, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]


async def test_me_ignores_unknown_query_text(api):
    response = await api.get(f"{BASE}/me", params={"user_id": "' OR 1=1 --"})
    assert [s["studio_id"] for s in response.json()] == [str(STUDIO)]


# ------------------------------------------------------------------ members


async def test_step_up_is_needed_and_refusals_change_nothing(api, seeded):
    api.step_up = False
    for method, path in [
        ("PATCH", "/{studio_id}/members/{member_id}"),
        ("DELETE", "/{studio_id}/members/{member_id}"),
    ]:
        assert (await send(api, method, path, ROUTES[method, path][0])).status_code == 403
    assert (await invite(api, role="owner")).status_code == 403
    off = {"two_person_approval": False}
    assert (await send(api, "PATCH", "/{studio_id}/settings", off)).status_code == 403
    member = await member_of(seeded, USERS["publisher"])
    assert (member.role, member.status) == (StudioRole.PUBLISHER, MemberStatus.ACTIVE)
    # Inviting anyone but an owner, and switching the second approval on, do not.
    assert (await invite(api)).status_code == 200
    on = {"two_person_approval": True}
    assert (await send(api, "PATCH", "/{studio_id}/settings", on)).status_code == 200
    async with seeded() as db:
        assert (await db.get(Studio, STUDIO)).two_person_approval is True


async def test_without_a_grant_the_real_step_up_refuses(api, monkeypatch):
    monkeypatch.setattr(studio_auth, "redeem_step_up", creators_routes.redeem_step_up)
    response = await send(api, "DELETE", "/{studio_id}/members/{member_id}")
    assert response.status_code == 403
    assert response.json()["detail"] == "Step-up authentication required"


async def test_a_removed_member_is_refused_at_once(api):
    check = {"studio": str(STUDIO), "action": "edit_content", "content": str(uuid4())}
    api.user = "publisher"
    assert (await api.get("/internal/studio-access", params=check)).json()["allowed"]
    assert (await send(api, "DELETE", "/{studio_id}/members/{member_id}")).status_code == 204
    api.user = "publisher"
    assert not (await api.get("/internal/studio-access", params=check)).json()["allowed"]


@pytest.mark.parametrize("method,body", [("DELETE", None), ("PATCH", {"role": "analyst"})])
async def test_the_last_owner_stays(api, seeded, method, body):
    response = await send(api, method, "/{studio_id}/members/{member_id}", body, member="owner")
    assert response.status_code == 409
    owner = await member_of(seeded, USERS["owner"])
    assert (owner.role, owner.status) == (StudioRole.OWNER, MemberStatus.ACTIVE)


@pytest.mark.parametrize("method", ["DELETE", "PATCH"])
async def test_two_owners_removing_each_other_leave_one(seeded, method):
    """Each in its own session, as two requests are."""
    from app import studio_members

    second = USERS["publisher"]
    async with seeded() as db:
        (await db.get(StudioMember, (STUDIO, second))).role = StudioRole.OWNER
        await db.commit()

    async def act(actor, target):
        async with seeded() as db:
            if method == "DELETE":
                await studio_members.remove(db, STUDIO, actor, target)
            else:
                await studio_members.change(
                    db, STUDIO, actor, target, StudioRole.ANALYST, None, None
                )

    for _ in range(5):
        results = await asyncio.gather(
            act(USERS["owner"], second), act(second, USERS["owner"]), return_exceptions=True
        )
        assert sorted(type(r).__name__ for r in results) == ["NoneType", "StudioError"], results
        async with seeded() as db:
            stmt = select(StudioMember).where(StudioMember.studio_id == STUDIO)
            owners = [
                m
                for m in (await db.execute(stmt)).scalars()
                if m.role is StudioRole.OWNER and m.status is MemberStatus.ACTIVE
            ]
            assert len(owners) == 1
            for user in (USERS["owner"], second):
                member = await db.get(StudioMember, (STUDIO, user))
                member.role, member.status = StudioRole.OWNER, MemberStatus.ACTIVE
            await db.commit()


async def test_titles_of_a_member_can_be_set(api, seeded):
    title = str(uuid4())
    body = {"all_titles": False, "content_ids": [title]}
    changed = await send(api, "PATCH", "/{studio_id}/members/{member_id}", body)
    assert changed.json()["content_ids"] == [title]
    listed = (await send(api, "GET", "/{studio_id}/members")).json()
    publisher = next(m for m in listed if m["user_id"] == str(USERS["publisher"]))
    assert publisher["content_ids"] == [title] and publisher["all_titles"] is False
    # An owner always has every title.
    promoted = await send(api, "PATCH", "/{studio_id}/members/{member_id}", {"role": "owner"})
    assert promoted.json()["all_titles"] is True and promoted.json()["content_ids"] == []


async def test_unknown_fields_are_refused(api):
    body = {"role": "analyst", "status": "active"}
    response = await send(api, "PATCH", "/{studio_id}/members/{member_id}", body)
    assert response.status_code == 422


# ------------------------------------------------------------------ invitations


async def test_an_invitation_stores_hashes_and_logs_no_token_or_address(api, seeded, caplog):
    created = await invite(api, email="New@Example.com")
    assert created.headers["cache-control"] == "no-store"
    token = created.json()["token"]
    joined = await accept(api, token, email="new@example.com")
    assert joined.status_code == 200 and joined.json()["role"] == "analyst"
    async with seeded() as db:
        row = (await db.execute(select(StudioInvitation))).scalar_one()
        events = (await db.execute(select(StudioAuditEvent))).scalars().all()
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    lifetime = row.expires_at - row.created_at
    assert timedelta(hours=72) - timedelta(minutes=1) < lifetime <= timedelta(hours=72, minutes=1)
    stored = repr([vars(row)] + [vars(e) for e in events])
    assert token not in stored and "example.com" not in stored.lower()
    assert token not in caplog.text and "example.com" not in caplog.text.lower()
    assert {e.action for e in events} == {"member.invited", "member.joined"}


async def test_an_invitation_works_once(api):
    token = (await invite(api)).json()["token"]
    assert (await accept(api, token)).status_code == 200
    again = await accept(api, token)
    assert (again.status_code, again.json()["detail"]) == (404, "invitation not valid")


async def test_the_same_invitation_used_twice_at_once_joins_one(api, seeded):
    from app import studio_members

    token = (await invite(api)).json()["token"]

    async def use():
        async with seeded() as db:
            await studio_members.accept(db, token, uuid4(), "new@example.com")

    results = await asyncio.gather(use(), use(), return_exceptions=True)
    assert sorted(type(r).__name__ for r in results) == ["NoneType", "StudioError"], results


async def test_late_wrong_address_replaced_and_unknown_answer_alike(api, seeded):
    first = (await invite(api)).json()["token"]
    second = (await invite(api)).json()["token"]
    refused = [
        await accept(api, first),  # replaced by the second
        await accept(api, second, email="someone@else.com"),
        await accept(api, "not-a-token"),
    ]
    async with seeded() as db:
        await db.execute(update(StudioInvitation).values(expires_at=datetime(2020, 1, 1)))
        await db.commit()
    refused.append(await accept(api, second))
    assert {(r.status_code, r.text) for r in refused} == {
        (404, '{"detail":"invitation not valid"}')
    }


async def test_an_unconfirmed_address_cannot_accept(api):
    token = (await invite(api)).json()["token"]
    api.verified = False
    assert (await accept(api, token)).status_code == 403
    api.verified = True
    assert (await accept(api, token)).status_code == 200


async def test_an_invitation_never_changes_a_members_role(api, seeded):
    token = (await invite(api)).json()["token"]
    assert (await accept(api, token, user="owner")).status_code == 409
    assert (await member_of(seeded, USERS["owner"])).role is StudioRole.OWNER


async def test_uploaders_start_with_a_title_list(api):
    token = (await invite(api, role="uploader")).json()["token"]
    assert (await accept(api, token)).json()["all_titles"] is False


async def test_removing_an_owner_withdraws_their_invitations(api):
    await send(api, "PATCH", "/{studio_id}/members/{member_id}", {"role": "owner"})
    api.user = "publisher"
    token = (
        await api.post(url("/{studio_id}/invitations"), json={"email": "n@x.io", "role": "owner"})
    ).json()["token"]
    assert (await send(api, "DELETE", "/{studio_id}/members/{member_id}")).status_code == 204
    assert (await accept(api, token, email="n@x.io")).status_code == 404


async def test_refused_actions_are_logged_and_rows_cannot_be_changed(api, seeded):
    await send(api, "GET", "/{studio_id}/log", user="analyst")
    events = (await send(api, "GET", "/{studio_id}/log")).json()
    assert [(e["action"], e["outcome"]) for e in events] == [("view_log", "refused")]
    for statement in (
        "UPDATE studio_audit_events SET outcome='ok'",
        "DELETE FROM studio_audit_events",
    ):
        async with seeded() as db:
            with pytest.raises(DBAPIError, match="append only"):
                await db.execute(text(statement))


async def test_me_lists_only_current_memberships(api):
    api.user = "analyst"
    assert [s["role"] for s in (await api.get(f"{BASE}/me")).json()] == ["analyst"]
    api.user = "removed"
    assert (await api.get(f"{BASE}/me")).json() == []


# ------------------------------------------------- staff invitation, suspension


USER, STAFF = UUID(int=2), UUID(int=1)


async def onboarded(factory):
    async with factory() as db:
        await access.invite(db, USER, "C-1", STAFF, "Studio", "IN")
        await CreatorAccountRepository(db).create(user_id=USER, display_name="Studio")


async def state(factory):
    async with factory() as db:
        studio = await db.get(Studio, USER)
        return studio.status, await access.access_status(db, USER)


async def test_a_staff_invitation_creates_the_studio_and_its_owner(factory):
    await onboarded(factory)
    assert await state(factory) == (StudioStatus.ACTIVE, "active")
    owner = await member_of(factory, USER, USER)
    assert (owner.role, owner.all_titles, owner.status) == (
        StudioRole.OWNER,
        True,
        MemberStatus.ACTIVE,
    )


@pytest.mark.parametrize(
    "status,studio",
    [
        (InvitationStatus.SUSPENDED, StudioStatus.SUSPENDED),
        (InvitationStatus.ENDED, StudioStatus.ENDED),
    ],
)
async def test_stopping_the_creator_stops_the_studio(factory, status, studio):
    await onboarded(factory)
    async with factory() as db:
        await access.stop(db, USER, status, STAFF, "strikes")
    assert await state(factory) == (studio, status.value)
    async with factory() as db:
        await access.invite(db, USER, "C-2", STAFF)
    assert await state(factory) == (StudioStatus.ACTIVE, "active")


async def test_an_inbound_suspension_suspends_the_studio(factory):
    await onboarded(factory)
    async with factory() as db:
        repo = CreatorAccountRepository(db)
        await repo.update(await repo.get_by_user(USER), is_active=False, kyc_status="suspended")
    assert await state(factory) == (StudioStatus.SUSPENDED, "suspended")


async def test_a_founder_removed_from_the_studio_may_no_longer_upload(factory):
    await onboarded(factory)
    async with factory() as db:
        member = await db.get(StudioMember, (USER, USER))
        member.status = MemberStatus.REMOVED
        await db.commit()
    assert (await state(factory))[1] == "ended"


async def test_restoring_a_studio_does_not_give_back_a_removed_founders_place(factory):
    await onboarded(factory)
    async with factory() as db:
        db.add(StudioMember(studio_id=USER, user_id=uuid4(), role=StudioRole.OWNER, all_titles=True))
        (await db.get(StudioMember, (USER, USER))).status = MemberStatus.REMOVED
        await db.commit()
        await access.stop(db, USER, InvitationStatus.SUSPENDED, STAFF, "strikes")
    async with factory() as db:
        await access.invite(db, USER, "C-2", STAFF)
    assert await state(factory) == (StudioStatus.ACTIVE, "ended")
    assert (await member_of(factory, USER, USER)).status is MemberStatus.REMOVED


async def test_onboarding_names_a_nameless_studio(factory):
    async with factory() as db:
        await access.invite(db, USER, "C-1", STAFF)

    async def db_dep():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: USER
    app.state.shutting_down = False
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        body = {"display_name": "North Light", "region_code": "IN"}
        assert (await client.post("/api/v1/creators/onboard", json=body)).status_code == 200
    app.dependency_overrides.clear()
    async with factory() as db:
        studio = await db.get(Studio, USER)
        assert (studio.name, studio.country) == ("North Light", "IN")
        assert (await db.execute(select(CreatorAccount))).scalar_one().display_name == "North Light"
