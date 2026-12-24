"""Concurrent ``POST /privacy/consent`` must not create duplicate consent rows.

``create_consent`` used to check for an existing row and then insert, with only
non-unique indexes behind it. Two concurrent requests both passed the check and both
inserted; every later lookup (GET, PATCH, withdraw) then raised MultipleResultsFound
and the consent could no longer be read or withdrawn.

The race tests need a real PostgreSQL (SQLite serialises writers, so it cannot show
the interleaving). Point ``TEST_DATABASE_URL`` at a disposable one; CI's backend-test
job already does. The SQLite tests below cover the route contract and the DDL.
"""

import asyncio
import importlib.util
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateTable
from sqlalchemy.dialects import postgresql

from app.api.routes import privacy as routes
from app.models import Base, ConsentRecord
from app.repositories import ConsentRecordRepository
from app.schemas import ConsentRecordCreate

CONSTRAINT = "uq_consent_record_user_type_jurisdiction"
MIGRATION = Path(__file__).parents[1] / "migrations" / "versions" / "0002_consent_unique.py"
CONCURRENCY = 10
ROUNDS = 5


def _request(user_id: uuid.UUID, **overrides) -> ConsentRecordCreate:
    data = {
        "user_id": user_id,
        "consent_type": "marketing",
        "jurisdiction": "EU",
        "granted": True,
        "version": "1",
    }
    data.update(overrides)
    return ConsentRecordCreate(**data)


async def _create(sm, request: ConsentRecordCreate):
    """Call the real route function on its own session; return the status code."""
    async with sm() as session:
        try:
            await routes.create_consent(
                request, ConsentRecordRepository(session), session, request.user_id
            )
            return 201
        except HTTPException as exc:
            return exc.status_code


async def _count(sm, user_id: uuid.UUID) -> int:
    async with sm() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(ConsentRecord)
                .where(ConsentRecord.user_id == user_id)
            )
        ).scalar_one()


# ---------------------------------------------------------------- SQLite (always)


@pytest_asyncio.fixture
async def sqlite_sm(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/consent.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


def test_model_declares_unique_user_type_jurisdiction():
    """The constraint exists in the model and in the PostgreSQL DDL create_all emits."""
    uniques = [
        c for c in ConsentRecord.__table__.constraints if c.__class__.__name__ == "UniqueConstraint"
    ]
    assert [(c.name, [col.name for col in c.columns]) for c in uniques] == [
        (CONSTRAINT, ["user_id", "consent_type", "jurisdiction"])
    ]
    ddl = str(CreateTable(ConsentRecord.__table__).compile(dialect=postgresql.dialect()))
    assert f"CONSTRAINT {CONSTRAINT} UNIQUE (user_id, consent_type, jurisdiction)" in ddl


async def test_second_create_is_409_and_keeps_the_original_row(sqlite_sm):
    user_id = uuid.uuid4()
    assert await _create(sqlite_sm, _request(user_id, granted=True, version="1")) == 201
    assert await _create(sqlite_sm, _request(user_id, granted=False, version="2")) == 409

    async with sqlite_sm() as session:
        rows = (await session.execute(select(ConsentRecord))).scalars().all()
    assert len(rows) == 1
    assert (rows[0].granted, rows[0].version) == (True, "1")


async def test_different_type_or_jurisdiction_is_not_a_conflict(sqlite_sm):
    user_id = uuid.uuid4()
    assert await _create(sqlite_sm, _request(user_id)) == 201
    assert await _create(sqlite_sm, _request(user_id, consent_type="analytics")) == 201
    assert await _create(sqlite_sm, _request(user_id, jurisdiction="US")) == 201
    assert await _create(sqlite_sm, _request(uuid.uuid4())) == 201
    assert await _count(sqlite_sm, user_id) == 3


async def test_create_if_absent_returns_none_on_conflict(sqlite_sm):
    user_id = uuid.uuid4()

    def new():
        return ConsentRecord(
            user_id=user_id,
            consent_type="marketing",
            jurisdiction="EU",
            granted=True,
            granted_at=datetime.now(UTC),
            version="1",
        )

    async with sqlite_sm() as session:
        repo = ConsentRecordRepository(session)
        first = await repo.create_if_absent(new())
        assert first is not None and first.id is not None and first.created_at is not None
        assert await repo.create_if_absent(new()) is None
        await session.commit()
    assert await _count(sqlite_sm, user_id) == 1


# ------------------------------------------------------------ PostgreSQL (real race)


def _database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail(
            "TEST_DATABASE_URL is not set. These tests need a disposable PostgreSQL, e.g. "
            "TEST_DATABASE_URL=postgresql+asyncpg://postgres:test@localhost:5432/test_db"
        )
    return make_url(url).set(drivername="postgresql+asyncpg")


@pytest_asyncio.fixture
async def pg():
    """(engine, sessionmaker) bound to a throwaway schema with the real model DDL."""
    schema = f"wf_auth_consent_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(_database_url())
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _database_url(),
        pool_size=CONCURRENCY + 2,
        connect_args={"server_settings": {"search_path": schema}},
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


async def test_concurrent_creates_yield_one_row_and_409s(pg):
    """10 concurrent creates for one (user, type, jurisdiction): 1x 201, 9x 409, 1 row."""
    _, sm = pg
    for _ in range(ROUNDS):
        user_id = uuid.uuid4()
        request = _request(user_id)
        results = await asyncio.gather(*[_create(sm, request) for _ in range(CONCURRENCY)])

        assert sorted(results) == [201] + [409] * (CONCURRENCY - 1), results
        assert await _count(sm, user_id) == 1

        # The lookup behind GET / PATCH / withdraw works (it raised MultipleResultsFound).
        async with sm() as session:
            record = await ConsentRecordRepository(session).get_by_user_type_jurisdiction(
                user_id, "marketing", "EU"
            )
        assert record is not None and record.granted is True


async def test_consent_stays_withdrawable_after_concurrent_creates(pg):
    """The user-visible symptom: PATCH granted=false after a double-submit works."""
    _, sm = pg
    for _ in range(ROUNDS):
        user_id = uuid.uuid4()
        await asyncio.gather(*[_create(sm, _request(user_id)) for _ in range(CONCURRENCY)])

        async with sm() as session:
            repo = ConsentRecordRepository(session)
            updated = await routes.update_consent(
                user_id, "marketing", "EU", routes.ConsentRecordUpdate(granted=False), repo, session
            )
        assert updated.granted is False


async def test_database_rejects_a_duplicate_row_directly(pg):
    """The constraint itself holds, independent of the route's ON CONFLICT."""
    from sqlalchemy.exc import IntegrityError

    _, sm = pg
    user_id = uuid.uuid4()
    async with sm() as session:
        for _ in range(2):
            session.add(
                ConsentRecord(
                    user_id=user_id,
                    consent_type="marketing",
                    jurisdiction="EU",
                    granted=True,
                    version="1",
                )
            )
        with pytest.raises(IntegrityError, match=CONSTRAINT):
            await session.flush()


# ------------------------------------------------------------------- the migration


def _migration_sql() -> str:
    """The SQL revision 0002 executes, wrapped in a transaction as alembic runs it."""
    spec = importlib.util.spec_from_file_location("consent_unique_0002", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return ";\n".join(("BEGIN", *module.CONSENT_UNIQUE_STATEMENTS, "COMMIT;"))


async def _run_script(engine, sql: str) -> None:
    conn = await engine.connect()
    try:
        raw = await conn.get_raw_connection()
        await raw.driver_connection.execute(sql)  # simple protocol: multi-statement
    finally:
        await conn.close()


async def test_migration_dedupes_keeping_newest_then_adds_constraint(pg):
    engine, sm = pg
    # An existing database: the table as it was before the constraint existed.
    async with engine.begin() as conn:
        await conn.execute(text(f"ALTER TABLE consent_records DROP CONSTRAINT {CONSTRAINT}"))

    base = datetime(2026, 1, 1, tzinfo=UTC)
    dup_user, solo_user = uuid.uuid4(), uuid.uuid4()
    newest = uuid.uuid4()
    async with sm() as session:
        for i, (rid, granted) in enumerate(
            [(uuid.uuid4(), True), (newest, False), (uuid.uuid4(), True)]
        ):
            session.add(
                ConsentRecord(
                    id=newest if rid == newest else rid,
                    user_id=dup_user,
                    consent_type="marketing",
                    jurisdiction="EU",
                    granted=granted,
                    version="1",
                    # the middle row is the newest; insertion order is not age order
                    created_at=base + timedelta(days=[1, 5, 2][i]),
                    updated_at=base + timedelta(days=[1, 5, 2][i]),
                )
            )
        # same user, other key and another user's same key: untouched
        session.add(
            ConsentRecord(
                user_id=dup_user,
                consent_type="analytics",
                jurisdiction="EU",
                granted=True,
                version="1",
            )
        )
        session.add(
            ConsentRecord(
                user_id=solo_user,
                consent_type="marketing",
                jurisdiction="EU",
                granted=True,
                version="1",
            )
        )
        await session.commit()
    assert await _count(sm, dup_user) == 4

    sql = _migration_sql()
    await _run_script(engine, sql)

    async with sm() as session:
        kept = (
            (
                await session.execute(
                    select(ConsentRecord).where(
                        ConsentRecord.user_id == dup_user,
                        ConsentRecord.consent_type == "marketing",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert [r.id for r in kept] == [newest]
    assert await _count(sm, dup_user) == 2
    assert await _count(sm, solo_user) == 1

    # The constraint is now enforced...
    async with engine.connect() as conn:
        found = (
            await conn.execute(
                text("SELECT count(*) FROM pg_constraint WHERE conname = :n"), {"n": CONSTRAINT}
            )
        ).scalar_one()
    assert found == 1
    # ...and the script is safe to run a second time.
    await _run_script(engine, sql)
    assert await _count(sm, dup_user) == 2


async def test_migration_is_a_noop_on_a_database_created_from_the_model(pg):
    engine, sm = pg
    user_id = uuid.uuid4()
    assert await _create(sm, _request(user_id)) == 201
    await _run_script(engine, _migration_sql())
    assert await _count(sm, user_id) == 1


async def _drop_constraint(engine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(f"ALTER TABLE consent_records DROP CONSTRAINT {CONSTRAINT}"))


def _row(user_id, created: datetime, updated: datetime, *, withdrawn: bool) -> ConsentRecord:
    return ConsentRecord(
        id=uuid.uuid4(),
        user_id=user_id,
        consent_type="marketing",
        jurisdiction="EU",
        granted=not withdrawn,
        withdrawn_at=updated if withdrawn else None,
        version="1",
        created_at=created,
        updated_at=updated,
    )


@pytest.mark.parametrize("tie", [False, True], ids=["later-withdrawal", "tied-timestamps"])
async def test_migration_never_loses_a_withdrawal_and_archives_the_rest(pg, tie):
    """An older row withdrawn after a racing grant was created must survive."""
    engine, sm = pg
    await _drop_constraint(engine)
    user_id = uuid.uuid4()
    t0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
    changed = t0 + timedelta(milliseconds=500)
    withdrawn = _row(user_id, t0, changed, withdrawn=True)
    grant_at = changed if tie else t0 + timedelta(milliseconds=100)
    grant = _row(user_id, t0 + timedelta(milliseconds=100), grant_at, withdrawn=False)
    async with sm() as session:
        session.add_all([withdrawn, grant])
        await session.commit()

    await _run_script(engine, _migration_sql())

    async with engine.connect() as conn:
        kept = (await conn.execute(text("SELECT id FROM consent_records"))).scalars().all()
        assert kept == [withdrawn.id]
        archived = (
            await conn.execute(text("SELECT id, granted FROM consent_records_archive"))
        ).all()
    assert [tuple(r) for r in archived] == [(grant.id, True)]


async def test_migration_does_not_deadlock_a_concurrent_withdrawal(pg):
    """A request that has read the row and then writes it must not be killed."""
    engine, sm = pg
    await _drop_constraint(engine)
    user_id = uuid.uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    async with sm() as session:
        session.add(_row(user_id, now, now, withdrawn=False))
        await session.commit()

    async with sm() as writer:
        record = await ConsentRecordRepository(writer).get_by_user_type_jurisdiction(
            user_id, "marketing", "EU"
        )
        migration = asyncio.create_task(_run_script(engine, _migration_sql()))
        await asyncio.sleep(0.5)  # the migration is now waiting on, or holding, its lock
        record.granted = False
        record.withdrawn_at = datetime.now(UTC)
        await writer.commit()
    await migration

    async with sm() as session:
        stored = (await session.execute(select(ConsentRecord))).scalars().one()
    assert stored.granted is False and stored.withdrawn_at is not None
