"""Account deletion and export coordinator, against a real PostgreSQL."""

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import erasure
from app.core.settings import settings
from app.erasure_ledger import export_ledger, replay_ledger
from app.models import (
    Base,
    DataExport,
    ErasureRequest,
    LoginAudit,
    RefreshToken,
    User,
)

NOW = datetime(2030, 1, 1, tzinfo=UTC)
AFTER_GRACE = NOW + timedelta(days=14, minutes=1)
SENDABLE = AFTER_GRACE + timedelta(hours=1)


@pytest_asyncio.fixture
async def sessions():
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.skip("set TEST_DATABASE_URL to a PostgreSQL server")
    name = f"erasure_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(server, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(server.rsplit("/", 1)[0] + "/" + name)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await admin.dispose()


@pytest.fixture(autouse=True)
def two_services(monkeypatch):
    monkeypatch.setattr(settings, "ERASURE_SERVICES", ["user-service", "other-service"])
    monkeypatch.setattr(settings, "ERASURE_GRACE_DAYS", 14)


class Bus:
    def __init__(self, down=False):
        self.down, self.sent = down, []

    async def __call__(self, service, topic, key, payload):
        if self.down:
            raise ConnectionError("broker away")
        self.sent.append((topic, payload))


async def make_user(sessions, email="gone@example.com"):
    async with sessions() as db:
        user = User(email=email, password_hash="h", first_name="Ann")
        db.add(user)
        await db.flush()
        db.add(RefreshToken(user_id=user.id, token_hash=str(uuid.uuid4()), expires_at=NOW))
        db.add(LoginAudit(user_id=user.id, email=email, status="success", ip_address="1.2.3.4"))
        db.add(LoginAudit(email=email, status="failed"))
        await db.commit()
        return user.id


async def ask(sessions, user_id):
    async with sessions() as db:
        row = await erasure.schedule(db, user_id, NOW)
        await db.commit()
        return row


async def get(sessions, model, key):
    async with sessions() as db:
        return await db.get(model, key)


async def count(sessions, model, *where):
    async with sessions() as db:
        return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar()


def answer(request, service, remaining=0):
    payload = {
        "request_id": str(request.id),
        "user_id": str(request.user_id),
        "service": service,
        "summary": {"remaining": remaining},
    }
    return json.dumps({"payload": payload}).encode()


async def test_grace_period_keeps_everything_and_can_be_undone(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    bus = Bus()
    await erasure.run_once(sessions, NOW + timedelta(days=13), bus)
    assert await get(sessions, User, user_id) is not None and bus.sent == []
    async with sessions() as db:
        assert await erasure.cancel(db, user_id, NOW + timedelta(days=13))
        await db.commit()
    await erasure.run_once(sessions, SENDABLE, bus)
    assert await get(sessions, User, user_id) is not None
    assert (await get(sessions, ErasureRequest, request.id)).status == "cancelled"


async def test_due_request_erases_the_account_then_publishes_after_tokens_expire(sessions):
    user_id = await make_user(sessions)
    other = await make_user(sessions, "stays@example.com")
    request = await ask(sessions, user_id)
    bus = Bus()
    await erasure.run_once(sessions, AFTER_GRACE, bus)
    assert await get(sessions, User, user_id) is None
    assert await get(sessions, User, other) is not None
    assert await count(sessions, RefreshToken, RefreshToken.user_id == user_id) == 0
    assert await count(sessions, RefreshToken) == 1
    assert await count(sessions, LoginAudit, LoginAudit.email == "gone@example.com") == 0
    assert await count(sessions, LoginAudit) == 4  # kept for the log retention period
    assert bus.sent == [], "published while old access tokens could still write data"
    await erasure.run_once(sessions, SENDABLE, bus)
    assert bus.sent == [
        ("user.deletion_requested", {"request_id": str(request.id), "user_id": str(user_id)})
    ]
    async with sessions() as db:
        assert not await erasure.cancel(db, user_id, SENDABLE)


async def test_crash_while_erasing_loses_nothing_and_is_retried(sessions, monkeypatch):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    real = erasure.erase

    async def crash(*args):
        await real(*args)
        raise RuntimeError("killed")

    monkeypatch.setattr(erasure, "erase", crash)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert await get(sessions, User, user_id) is not None
    assert (await get(sessions, ErasureRequest, request.id)).status == "scheduled"
    monkeypatch.setattr(erasure, "erase", real)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert await get(sessions, User, user_id) is None


async def test_unpublished_and_unanswered_requests_are_sent_again(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    await erasure.run_once(sessions, SENDABLE, Bus(down=True))
    assert (await get(sessions, ErasureRequest, request.id)).attempts == 0

    bus = Bus()
    await erasure.run_once(sessions, SENDABLE, bus)
    await erasure.record_answer(sessions, answer(request, "user-service"))
    await erasure.run_once(sessions, SENDABLE + timedelta(seconds=10), bus)
    assert len(bus.sent) == 1
    await erasure.run_once(sessions, SENDABLE + timedelta(hours=2), bus)
    assert len(bus.sent) == 2
    assert erasure.OVERDUE._value.get() == 0
    await erasure.run_once(sessions, AFTER_GRACE + timedelta(hours=25), bus)
    assert erasure.OVERDUE._value.get() == 1
    assert (await get(sessions, ErasureRequest, request.id)).status == "running"


async def test_completion_needs_every_service_and_tolerates_duplicates(sessions):
    user_id = await make_user(sessions)
    request = await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    for _ in range(2):
        await erasure.record_answer(sessions, answer(request, "user-service"))
    await erasure.record_answer(sessions, answer(request, "other-service", remaining=1))
    await erasure.record_answer(sessions, answer(request, "stranger-service"))
    await erasure.record_answer(sessions, b"not json")
    row = await get(sessions, ErasureRequest, request.id)
    assert row.status == "running" and set(row.answers) == {"auth-service", "user-service"}
    await erasure.record_answer(sessions, answer(request, "other-service"))
    row = await get(sessions, ErasureRequest, request.id)
    assert row.status == "completed" and row.completed_at


async def test_ledger_replay_deletes_a_restored_account_again(sessions):
    user_id = await make_user(sessions)
    await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    ledger = await export_ledger(sessions)
    # "Restore": the account and no request row, as in a backup taken before.
    async with sessions() as db:
        await db.execute(text("DELETE FROM erasure_requests"))
        db.add(User(id=user_id, email="gone@example.com", password_hash="h"))
        await db.commit()
    assert await replay_ledger(sessions, ledger) == 1
    assert await replay_ledger(sessions, ledger) == 1
    await erasure.run_once(sessions, datetime.now(UTC) + timedelta(seconds=1), Bus())
    assert await get(sessions, User, user_id) is None


def client_for(down: set, seen: list):
    def reply(request: httpx.Request):
        seen.append(request)
        if request.url.host in down:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": {"rows": [request.url.host]}})

    return httpx.AsyncClient(transport=httpx.MockTransport(reply))


async def test_export_reports_a_service_that_is_down_then_completes(sessions):
    user_id = await make_user(sessions)
    down, seen = {"other-service"}, []
    async with client_for(down, seen) as client, sessions() as db:
        row, missing = await erasure.build_export(db, user_id, "Bearer t", "api", client)
        await db.commit()
    assert missing == ["other-service"]
    down.clear()
    seen.clear()
    async with client_for(down, seen) as client, sessions() as db:
        row, missing = await erasure.build_export(db, user_id, "Bearer t", "api", client)
        await db.commit()
    assert missing == [] and [r.url.host for r in seen] == ["other-service"]
    assert seen[0].headers["authorization"] == "Bearer t"
    users = row.parts["auth-service"]["users"]
    assert [u["email"] for u in users] == ["gone@example.com"]
    assert "password_hash" not in users[0]
    assert "token_hash" not in row.parts["auth-service"]["refresh_tokens"][0]
    await asyncio.sleep(0)
    await ask(sessions, user_id)
    await erasure.run_once(sessions, AFTER_GRACE, Bus())
    assert await get(sessions, DataExport, user_id) is None


def test_every_table_with_personal_data_is_in_the_map():
    handled = {rule.model.__tablename__ for rule in erasure.PRIVACY.rules}
    handled |= {"data_exports", "erasure_requests"}
    personal = {
        table.name
        for table in Base.metadata.tables.values()
        if {"user_id", "email", "ip_address"} & set(table.columns.keys())
    }
    assert personal - handled == set()
