"""Account deletion and export for this service, on a real PostgreSQL."""

import dataclasses
import importlib
import os
import pkgutil
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import app.models as models
import pytest
import pytest_asyncio
from app.privacy import PRIVACY
from sqlalchemy import JSON, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from wildframe_compliance.erasure import Anonymise, Delete, erase, export, purge

USER_COLUMNS = {"user_id", "viewer_id", "creator_id", "reported_by"}
# Tables with such a column that hold no row of their own to act on, and why.
NOT_PERSONAL = {}


def metadatas():
    modules = [models] + [
        importlib.import_module(f"app.models.{info.name}")
        for info in pkgutil.iter_modules(getattr(models, "__path__", []))
    ]
    found = {id(m.Base.metadata): m.Base.metadata for m in modules if hasattr(m, "Base")}
    found.update({id(r.model.metadata): r.model.metadata for r in PRIVACY.rules})
    return list(found.values())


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
        for metadata in metadatas():
            await conn.run_sync(metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await admin.dispose()


def filler(column):
    kind = column.type
    if isinstance(kind, JSON):
        return {}
    if getattr(kind, "enum_class", None):
        return next(iter(kind.enum_class))
    if getattr(kind, "enums", None):
        return kind.enums[0]
    python_type = kind.python_type
    if python_type is datetime:
        now = datetime.now(UTC)
        return now if getattr(kind, "timezone", False) else now.replace(tzinfo=None)
    if python_type is str:
        return uuid.uuid4().hex[: getattr(kind, "length", None) or 32]
    if python_type is uuid.UUID:
        return uuid.uuid4()
    return {int: 1, float: 1.0, Decimal: Decimal(1), bool: False, dict: {}, list: []}.get(
        python_type, datetime.now(UTC).date()
    )


def required(column):
    return not (column.nullable or column.default is not None or column.server_default) and not (
        column.primary_key and column.type.python_type is int
    )


async def parent_of(db, column):
    """Insert the row a required foreign key points at and return its key."""
    target = next(iter(column.foreign_keys)).column
    values = {}
    for other in target.table.columns:
        if other is target or required(other):
            values[other.name] = await parent_of(db, other) if other.foreign_keys else filler(other)
    await db.execute(target.table.insert().values(**values))
    return values[target.name]


async def row(db, rule, user_id):
    values = {}
    for attribute in rule.model.__mapper__.column_attrs:
        column = attribute.columns[0]
        if attribute.key != rule.column and required(column):
            values[attribute.key] = (
                await parent_of(db, column) if column.foreign_keys else filler(column)
            )
    column_type = getattr(rule.model, rule.column).type.python_type
    values[rule.column] = str(user_id) if column_type is str else user_id
    return rule.model(**values)


async def seed(sessions, *users):
    async with sessions() as db:
        for user_id in users:
            for rule in PRIVACY.rules:
                db.add(await row(db, rule, user_id))
                await db.flush()
        await db.commit()


async def count(db, rule, user_id=None):
    query = select(func.count()).select_from(rule.model)
    if user_id:
        column = getattr(rule.model, rule.column)
        value = str(user_id) if column.type.python_type is str else user_id
        query = query.where(column == value)
    return (await db.execute(query)).scalar()


async def test_each_table_is_deleted_anonymised_or_kept_for_that_user_only(sessions):
    gone, stays = uuid.uuid4(), uuid.uuid4()
    await seed(sessions, gone, stays)
    database_only = dataclasses.replace(PRIVACY, before=())
    for _ in range(2):  # a redelivered event changes nothing
        async with sessions() as db:
            summary = await erase(db, database_only, gone)
            await db.commit()
        assert summary["remaining"] == 0
    async with sessions() as db:
        for rule in PRIVACY.rules:
            table = rule.model.__tablename__
            assert await count(db, rule, stays) == 1, table
            left = await count(db, rule, gone)
            assert left == (0 if isinstance(rule, (Delete, Anonymise)) else 1), table
            if isinstance(rule, Anonymise):
                assert await count(db, rule) == 2, table
        mine = await export(db, PRIVACY, stays)
    assert all(mine[rule.model.__tablename__] for rule in PRIVACY.rules)
    assert str(gone) not in str(mine)


async def test_rows_past_their_retention_period_are_purged(sessions):
    await seed(sessions, uuid.uuid4())
    later = datetime.now(UTC) + timedelta(days=10_000)
    async with sessions() as db:
        assert sum((await purge(db, PRIVACY, datetime.now(UTC))).values()) == 0
        removed = await purge(db, PRIVACY, later)
    assert removed == {e.model.__tablename__: 1 for e in PRIVACY.expiries}


def test_every_table_with_a_user_column_is_accounted_for():
    handled = {rule.model.__tablename__ for rule in PRIVACY.rules}
    personal = {
        table.name
        for metadata in metadatas()
        for table in metadata.tables.values()
        if USER_COLUMNS & set(table.columns.keys())
    }
    assert personal - handled - set(NOT_PERSONAL) == set()


def test_export_route_needs_sign_in():
    from app.main import app
    from fastapi.testclient import TestClient

    response = TestClient(app, base_url="http://localhost").get("/api/v1/privacy-export/mine")
    assert response.status_code == 401


async def test_the_subscription_is_cancelled_first_and_a_failure_withholds_the_answer(
    sessions, monkeypatch
):
    import json

    from app.services import BillingService
    from wildframe_compliance.erasure import handle_deletion

    calls, answers, stripe_up = [], [], [False]

    async def cancel(self, user_id):
        calls.append(user_id)
        if not stripe_up[0]:
            raise ConnectionError("stripe away")

    async def publish(service, topic, key, payload):
        answers.append(payload)

    monkeypatch.setattr(BillingService, "cancel_subscription", cancel)
    user_id = uuid.uuid4()
    payload = {"request_id": str(uuid.uuid4()), "user_id": str(user_id)}
    event = json.dumps({"payload": payload}).encode()
    with pytest.raises(ConnectionError):
        await handle_deletion(event, PRIVACY, sessions, publish)
    assert answers == []
    stripe_up[0] = True
    await handle_deletion(event, PRIVACY, sessions, publish)
    assert calls == [user_id, user_id] and answers[0]["service"] == "billing-service"


async def test_the_real_cancellation_stops_stripe_and_copes_with_redelivery(sessions, monkeypatch):
    import json

    from app.models import RevenueTier, Subscription, SubscriptionStatus
    from wildframe_compliance.erasure import handle_deletion

    from tests._fake_stripe import install

    fake = install(monkeypatch)
    answers = []

    async def publish(service, topic, key, payload):
        answers.append(payload["summary"]["remaining"])

    never, subscriber = uuid.uuid4(), uuid.uuid4()
    fake.add("sub_A", user_id=subscriber)
    async with sessions() as db:
        sub = await row(db, PRIVACY.rules[0], subscriber)
        sub.status, sub.is_active = SubscriptionStatus.ACTIVE, True
        sub.tier, sub.stripe_subscription_id = RevenueTier.SVOD, "sub_A"
        db.add(sub)
        await db.commit()
    for user_id in (never, subscriber, subscriber):
        payload = {"request_id": str(uuid.uuid4()), "user_id": str(user_id)}
        event = json.dumps({"payload": payload}).encode()
        await handle_deletion(event, PRIVACY, sessions, publish)
    assert answers == [0, 0, 0]
    assert fake.subs["sub_A"]["cancel_at_period_end"] is True
    async with sessions() as db:
        rows = (await db.execute(select(Subscription))).scalars().all()
    assert [(r.user_id, r.cancel_at_period_end) for r in rows] == [(subscriber, True)]
