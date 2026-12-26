"""What user-service does with an account deletion, on a real PostgreSQL."""

import json
import os
import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from wildframe_compliance.erasure import export, handle_deletion

from app.models import Base, UserDevice, UserProfile
from app.models.child_account import ChildAccount
from app.models.dsar import DSARRequest
from app.models.privacy import UserConsentRecord
from app.privacy import PRIVACY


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


async def seed(sessions, user_id):
    async with sessions() as db:
        db.add_all(
            [
                UserProfile(user_id=user_id, bio="hello"),
                UserDevice(
                    user_id=user_id,
                    device_id=str(uuid.uuid4()),
                    device_name="tv",
                    device_type="tv",
                ),
                ChildAccount(parent_user_id=user_id, child_user_id=uuid.uuid4()),
                DSARRequest(
                    user_id=user_id,
                    request_type="access",
                    data_categories="[]",
                    verification_token="secret",
                    sla_deadline=datetime.now(UTC),
                ),
                UserConsentRecord(
                    user_id=user_id,
                    consent_type="marketing",
                    jurisdiction="EU",
                    version="1",
                    ip_address="1.2.3.4",
                ),
            ]
        )
        await db.commit()


async def count(sessions, model):
    async with sessions() as db:
        return (await db.execute(select(func.count()).select_from(model))).scalar()


def event(user_id):
    payload = {"request_id": str(uuid.uuid4()), "user_id": str(user_id)}
    return json.dumps({"payload": payload}).encode()


class Bus:
    def __init__(self, down=False):
        self.down, self.sent = down, []

    async def __call__(self, service, topic, key, payload):
        if self.down:
            raise ConnectionError("broker away")
        self.sent.append(payload)


async def test_deletes_only_that_user_and_a_redelivery_is_harmless(sessions):
    gone, stays = uuid.uuid4(), uuid.uuid4()
    await seed(sessions, gone)
    await seed(sessions, stays)
    bus, message = Bus(), event(gone)
    await handle_deletion(message, PRIVACY, sessions, bus)
    await handle_deletion(message, PRIVACY, sessions, bus)
    for model in (UserProfile, UserDevice, ChildAccount, DSARRequest):
        assert await count(sessions, model) == 1, model.__tablename__
    async with sessions() as db:
        consents = (await db.execute(select(UserConsentRecord))).scalars().all()
    assert {c.ip_address for c in consents if c.user_id == gone} == {None}
    assert {c.ip_address for c in consents if c.user_id == stays} == {"1.2.3.4"}
    assert [p["summary"]["remaining"] for p in bus.sent] == [0, 0]
    assert bus.sent[0]["summary"]["deleted"]["user_profiles"] == 1
    assert bus.sent[0]["service"] == "user-service"


async def test_crash_after_commit_sends_no_answer_until_redelivered(sessions):
    gone = uuid.uuid4()
    await seed(sessions, gone)
    message = event(gone)
    with pytest.raises(ConnectionError):
        await handle_deletion(message, PRIVACY, sessions, Bus(down=True))
    assert await count(sessions, UserProfile) == 0
    bus = Bus()
    await handle_deletion(message, PRIVACY, sessions, bus)
    assert bus.sent[0]["summary"]["remaining"] == 0


async def test_failed_erasure_answers_nothing_and_keeps_the_rows(sessions, monkeypatch):
    gone = uuid.uuid4()
    await seed(sessions, gone)

    async def fail(*_):
        raise RuntimeError("database away")

    monkeypatch.setattr("sqlalchemy.ext.asyncio.AsyncSession.commit", fail)
    bus = Bus()
    with pytest.raises(RuntimeError):
        await handle_deletion(event(gone), PRIVACY, sessions, bus)
    assert bus.sent == [] and await count(sessions, UserProfile) == 1


async def test_export_holds_own_rows_without_secrets(sessions):
    mine, other = uuid.uuid4(), uuid.uuid4()
    await seed(sessions, mine)
    await seed(sessions, other)
    async with sessions() as db:
        data = await export(db, PRIVACY, mine)
    assert [p["bio"] for p in data["user_profiles"]] == ["hello"]
    assert len(data["child_accounts"]) == 1
    assert "verification_token" not in data["dsar_requests"][0]
    assert str(other) not in json.dumps(data)


def test_every_table_with_personal_data_is_in_the_map():
    handled = {rule.model.__tablename__ for rule in PRIVACY.rules}
    personal = {
        table.name
        for table in Base.metadata.tables.values()
        if {"user_id", "parent_user_id", "ip_address"} & set(table.columns.keys())
    }
    assert personal - handled == set()


def test_export_is_internal_off_by_default_and_needs_the_services_own_sign_in(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, base_url="http://localhost")
    path = f"/api/v1/internal/privacy-export/{uuid.uuid4()}"
    assert client.get("/api/v1/privacy-export/mine").status_code == 404
    monkeypatch.delenv("ACCOUNT_DATA_ROUTES_ENABLED", raising=False)
    assert client.get(path).status_code in (401, 404)  # nothing is handed out
    monkeypatch.setenv("ACCOUNT_DATA_ROUTES_ENABLED", "true")
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer junk"}).status_code in (401, 503)
