"""Concurrent state changes of a child link, on real PostgreSQL (row locks)."""

# regression: #1259

import asyncio
import os
from contextlib import ExitStack
from uuid import uuid4

import httpx
from httpx import AsyncClient  # bound before conftest patches httpx.AsyncClient
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api.routes import router as api_router
from app.core.database import get_db_session
from app.models.child_account import ChildAccount
from tests.test_privacy_routers_auth import _jwks, hdr  # noqa: F401  (pytest fixtures)


@pytest.fixture(scope="module")
def postgres_url():
    """TEST_DATABASE_URL, else a throwaway container: row locks need a real PostgreSQL."""
    with ExitStack() as stack:
        url = os.environ.get("TEST_DATABASE_URL")
        if not url:
            from testcontainers.postgres import PostgresContainer

            url = stack.enter_context(PostgresContainer("postgres:15")).get_connection_url()
        yield make_url(url).set(drivername="postgresql+asyncpg")


class Gate:
    """Hold commits back so two requests overlap deterministically."""

    def __init__(self):
        self.hold_first = False
        self.delay = 0.0
        self.event = asyncio.Event()
        self.reached = asyncio.Event()

    async def before_commit(self):
        if self.hold_first:
            self.hold_first = False
            self.reached.set()
            await self.event.wait()
        await asyncio.sleep(self.delay)


async def race(gate, first, second):
    """Start ``first``, stop it just before commit, run ``second``, then let ``first`` finish."""
    gate.hold_first = True
    t1 = asyncio.create_task(first())
    await asyncio.wait_for(gate.reached.wait(), 5)
    t2 = asyncio.create_task(second())
    await asyncio.wait({t2}, timeout=1.0)  # with a row lock ``second`` is still waiting
    gate.event.set()
    return await t1, await t2


@pytest_asyncio.fixture
async def api(postgres_url):
    engine = create_async_engine(postgres_url)
    async with engine.begin() as conn:
        await conn.run_sync(ChildAccount.__table__.drop, checkfirst=True)
        await conn.run_sync(ChildAccount.__table__.create)
    gate = Gate()

    class GatedSession(AsyncSession):
        async def commit(self):
            await gate.before_commit()
            await super().commit()

    async def session():
        async with GatedSession(engine, expire_on_commit=False) as db:
            yield db

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_db_session] = session
    transport = httpx.ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, gate, engine
    await engine.dispose()


BASE = "/api/v1/child-accounts"


async def _link(client, parent, child):
    r = await client.post(BASE, headers=hdr(parent), json={"child_user_id": str(child)})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _row(engine, link_id):
    async with AsyncSession(engine) as db:
        return (
            await db.execute(select(ChildAccount).where(ChildAccount.id == link_id))
        ).scalar_one()


async def test_admin_confirm_racing_block_never_leaves_a_blocked_link_confirmed(api):
    client, gate, engine = api
    stranger, child, admin = uuid4(), uuid4(), hdr(uuid4(), "admin")
    url = f"{BASE}/{await _link(client, stranger, child)}"
    await race(
        gate,
        lambda: client.post(f"{url}/confirm", headers=admin),
        lambda: client.post(f"{url}/block", headers=hdr(child)),
    )
    row = await _row(engine, url.rsplit("/", 1)[1])
    assert row.blocked_at is not None and row.confirmed_at is None
    assert (await client.post(f"{url}/verify", headers=admin)).status_code == 409


async def test_verify_racing_block_never_leaves_a_blocked_link_verified(api):
    client, gate, engine = api
    parent, child, admin = uuid4(), uuid4(), hdr(uuid4(), "admin")
    url = f"{BASE}/{await _link(client, parent, child)}"
    assert (await client.post(f"{url}/confirm", headers=hdr(child))).status_code == 200
    await race(
        gate,
        lambda: client.post(f"{url}/verify", headers=admin),
        lambda: client.post(f"{url}/block", headers=hdr(child)),
    )
    row = await _row(engine, url.rsplit("/", 1)[1])
    assert row.blocked_at is not None and not row.parental_consent_verified


@pytest.mark.parametrize("first", ["cancel", "confirm"])
async def test_cancel_racing_confirm_never_hides_a_confirmed_link(api, first):
    client, gate, engine = api
    requester, child = uuid4(), uuid4()
    url = f"{BASE}/{await _link(client, requester, child)}"
    calls = {
        "cancel": lambda: client.delete(url, headers=hdr(requester)),
        "confirm": lambda: client.post(f"{url}/confirm", headers=hdr(child)),
    }
    second = "confirm" if first == "cancel" else "cancel"
    await race(gate, calls[first], calls[second])
    row = await _row(engine, url.rsplit("/", 1)[1])
    assert row.is_active or row.confirmed_at is None
    if row.confirmed_at is None:  # the real parent is not locked out
        other = await _link(client, uuid4(), child)
        r = await client.post(f"{BASE}/{other}/confirm", headers=hdr(child))
        assert r.status_code == 200


async def test_concurrent_requests_cannot_pass_the_cap(api):
    client, gate, engine = api
    requester = uuid4()
    for _ in range(8):
        await _link(client, requester, uuid4())
    gate.delay = 0.2
    results = await asyncio.gather(
        *(
            client.post(BASE, headers=hdr(requester), json={"child_user_id": str(uuid4())})
            for _ in range(8)
        )
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [201] * 2 + [429] * 6
