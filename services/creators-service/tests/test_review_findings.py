"""Admin guard, strike suspensions, races and the report of uninvited creators."""

import asyncio
import os
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import access
from app.api import creators_routes as routes
from app.core.database import get_db
from app.main import app
from app.models import Base, CreatorAccessEvent, CreatorAccount, InvitationStatus

ADMIN = "/api/v1/admin/creators/invitations"
ADMIN_ID, USER_ID = UUID(int=1), UUID(int=2)


@pytest.fixture
async def factory():
    """A scratch PostgreSQL database: the races only exist with real row locks."""
    url = os.environ.get("TEST_DATABASE_URL")
    container = None
    if not url:
        from testcontainers.postgres import PostgresContainer

        container = PostgresContainer("postgres:15")
        container.start()
        url = container.get_connection_url()
    url = url.replace("+psycopg2", "+asyncpg").replace("postgresql://", "postgresql+asyncpg://")
    name = f"findings_{uuid4().hex}"
    root = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with root.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(url.rsplit("/", 1)[0] + f"/{name}", pool_size=20)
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
async def client(factory):
    async def db():
        async with factory() as session:
            yield session

    app.dependency_overrides.clear()
    app.dependency_overrides[get_db] = db
    app.state.shutting_down = False
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as c:
        yield c
    app.dependency_overrides.clear()


def signed_in(monkeypatch, *, arv=0, av=1, current_av=1, step_up=True):
    """Tokens decode to these claims; auth-service reports ``current_av``."""
    claims = {"sub": str(ADMIN_ID), "role": "admin", "arv": arv, "av": av}

    async def decode(token, expected_type="access"):
        if expected_type == "access":
            return claims
        if token != "step-up":
            raise HTTPException(status_code=401, detail="Invalid token")
        return claims | {"scope": "admin:destructive", "amr": ["pwd"], "jti": uuid4().hex}

    async def version(authorization):
        return current_av

    async def used(jti, exp):
        return False

    monkeypatch.setattr(routes, "_decode_token", decode)
    monkeypatch.setattr(routes, "_current_auth_version", version)
    monkeypatch.setattr(routes, "_consume_step_up", used)
    headers = {"Authorization": "Bearer t"}
    if step_up:
        headers["X-Admin-Reauth"] = "step-up"
    return headers


async def post(client, headers, path="", **body):
    return await client.post(ADMIN + path, json=body, headers=headers)


async def account(factory, user_id=USER_ID):
    async with factory() as db:
        stmt = select(CreatorAccount).where(CreatorAccount.user_id == user_id)
        return (await db.execute(stmt)).scalar_one_or_none()


async def add_account(factory, user_id=USER_ID):
    async with factory() as db:
        db.add(CreatorAccount(user_id=user_id, display_name="Old Studio"))
        await db.commit()


async def actions(factory):
    async with factory() as db:
        rows = await db.execute(select(CreatorAccessEvent).order_by(CreatorAccessEvent.created_at))
        return [r.action for r in rows.scalars()]


BODY = {"user_id": str(USER_ID), "contract_reference": "C-1"}
CHANGES = [("", BODY), (f"/{USER_ID}/suspend", {}), (f"/{USER_ID}/end", {})]


@pytest.mark.parametrize("claims", [{"arv": 7}, {"av": 1, "current_av": 2}])
@pytest.mark.parametrize("path,body", CHANGES)
async def test_revoked_admin_changes_nothing(client, factory, monkeypatch, claims, path, body):
    response = await post(client, signed_in(monkeypatch, **claims), path, **body)

    assert response.status_code in (401, 403)
    assert await actions(factory) == []


@pytest.mark.parametrize("path,body", [CHANGES[0], CHANGES[2]])
async def test_granting_and_ending_need_step_up(client, factory, monkeypatch, path, body):
    response = await post(client, signed_in(monkeypatch, step_up=False), path, **body)

    assert response.status_code == 403
    assert await actions(factory) == []


async def test_suspending_needs_no_step_up(client, factory, monkeypatch):
    """moderation-service suspends with the moderator's token and has no step-up."""
    response = await post(client, signed_in(monkeypatch, step_up=False), f"/{USER_ID}/suspend")

    assert response.status_code == 200


@pytest.mark.parametrize("before", ["uninvited", "ended", "active"])
async def test_suspension_stops_every_creator_and_holds_earnings(
    client, factory, monkeypatch, before
):
    headers = signed_in(monkeypatch)
    await add_account(factory)
    if before != "uninvited":
        await post(client, headers, **BODY)
    if before == "ended":
        await post(client, headers, f"/{USER_ID}/end")
    creator = await account(factory)
    period = {
        "period_start": "2026-01-01T00:00:00",
        "period_end": "2026-02-01T00:00:00",
        "view_minutes": 1,
        "earned_cents": 100,
    }
    payouts = f"/api/v1/admin/creators/{creator.id}/payouts"
    app.dependency_overrides[routes.current_admin] = lambda: ADMIN_ID
    assert (await client.post(payouts, json=period)).status_code == 200

    response = await post(client, headers, f"/{USER_ID}/suspend", reason="strikes")

    assert response.json()["status"] == "suspended"
    assert (await account(factory)).is_active is False
    later = period | {"period_start": "2026-02-01T00:00:00", "period_end": "2026-03-01T00:00:00"}
    assert (await client.post(payouts, json=later)).status_code == 403
    assert (await actions(factory))[-1] == "suspended"
    async with factory() as db:
        held = await db.execute(text("select count(*), sum(share_cents) from payout_ledger"))
        count, cents = held.one()
    assert count == 1 and cents > 0


async def test_onboarding_racing_a_suspension_never_ends_active(client, factory, monkeypatch):
    headers = signed_in(monkeypatch)
    users = [uuid4() for _ in range(20)]
    for user in users:
        await post(client, headers, user_id=str(user), contract_reference="C")

    async def onboard(user):
        async with factory() as db:
            await routes.require_invitation(user, db)
            await asyncio.sleep(0.05)
            await routes.CreatorAccountRepository(db).create(user_id=user)

    async def suspend(user):
        await asyncio.sleep(0.01)
        async with factory() as db:
            await access.stop(db, user, InvitationStatus.SUSPENDED, ADMIN_ID, "")

    await asyncio.gather(*(f(u) for u in users for f in (onboard, suspend)), return_exceptions=True)

    for user in users:
        row = await account(factory, user)
        assert row is None or row.is_active is False


@pytest.mark.parametrize("path,body", CHANGES[:2])
async def test_parallel_first_changes_do_not_fail(client, factory, monkeypatch, path, body):
    headers = signed_in(monkeypatch)

    responses = await asyncio.gather(*(post(client, headers, path, **body) for _ in range(10)))

    assert {r.status_code for r in responses} == {200}
    assert len(await actions(factory)) == 1


async def test_report_lists_creators_without_an_invitation(client, factory, monkeypatch):
    headers = signed_in(monkeypatch, step_up=False)
    invited = uuid4()
    await add_account(factory)
    await add_account(factory, invited)
    await post(client, signed_in(monkeypatch), user_id=str(invited), contract_reference="C")

    response = await client.get("/api/v1/admin/creators/uninvited", headers=headers)

    assert [c["user_id"] for c in response.json()] == [str(USER_ID)]
    assert response.json()[0]["display_name"] == "Old Studio"
