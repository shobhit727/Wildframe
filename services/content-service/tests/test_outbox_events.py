"""content lifecycle events survive a broker outage or crash after commit (#1238).

content-service used to publish after ``commit()``. If the process died or the
broker was down between the two, the event was lost and search-service kept a
stale index for good. Events are now written to ``outbox_events`` in the same
transaction as the status change and published by ``drain_outbox``.

Runs against real PostgreSQL (``TEST_DATABASE_URL`` or a throwaway container):
SQLite ignores the ``FOR UPDATE SKIP LOCKED`` the concurrent-drain test needs.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, timedelta
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.core import events as core_events
from app.models import Base, OutboxEvent, OutboxEventStatus
from app.schemas import ContentCreateRequest, ContentPublishRequest
from app.services import ContentService
from app.services.media import approve_version, record_version


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:15") as postgres:
        yield postgres.get_connection_url()


@pytest_asyncio.fixture
async def factory(postgres_url: str) -> AsyncIterator[async_sessionmaker]:
    """Private committed schema per test (two real sessions need real commits)."""
    url = make_url(postgres_url).set(drivername="postgresql+asyncpg")
    schema = f"tobx_{uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine: AsyncEngine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema}}
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


class _Bus:
    """Publisher whose availability the test controls."""

    def __init__(self) -> None:
        self.up = True
        self.fail_topics: set[str] = set()
        self.sent: list = []

    async def publish(self, event) -> None:
        if not self.up or str(event.topic) in self.fail_topics:
            raise ConnectionError("broker down")
        await asyncio.sleep(0)
        self.sent.append(event)


@pytest.fixture
def bus(monkeypatch) -> _Bus:
    bus = _Bus()
    monkeypatch.setattr(core_events, "get_event_publisher", lambda: bus)
    return bus


async def _published_title(factory) -> str:
    async with factory() as session:
        svc = ContentService(session)
        created = await svc.create_content(
            ContentCreateRequest(
                title="T", slug=f"s-{uuid4().hex[:8]}", description="d", content_type="movie"
            )
        )
        # Publishing needs ready media.
        upload_id = uuid4()
        await record_version(
            session,
            content_id=created.id,
            episode_id=None,
            upload_id=upload_id,
            job_id=uuid4(),
            sha256="a" * 64,
            uploaded_at=datetime.now(UTC),
        )
        await approve_version(session, upload_id, uuid4())
        await svc.publish_content(created.id, ContentPublishRequest(status="published"))
        return str(created.id)


async def test_event_is_not_lost_when_the_broker_is_down_at_commit(factory, bus):
    bus.up = False
    content_id = await _published_title(factory)  # used to raise after commit

    async with factory() as session:
        rows = (await session.execute(select(OutboxEvent))).scalars().all()
    assert [(r.topic, r.status) for r in rows] == [("content.published", OutboxEventStatus.PENDING)]
    assert rows[0].payload == {"content_id": content_id}

    async with factory() as session:  # broker still down: row survives the failed drain
        assert await ContentService(session).drain_outbox() == 0
    bus.up = True
    async with factory() as session:  # next drain (e.g. after restart) delivers it
        assert await ContentService(session).drain_outbox() == 1
    assert [(e.topic, e.payload["content_id"]) for e in bus.sent] == [
        ("content.published", content_id)
    ]
    async with factory() as session:
        row = (await session.execute(select(OutboxEvent))).scalar_one()
    assert row.status == OutboxEventStatus.DISPATCHED


async def test_delete_and_unpublish_are_recorded_with_the_state_change(factory, bus):
    async with factory() as session:
        svc = ContentService(session)
        created = await svc.create_content(
            ContentCreateRequest(
                title="T", slug=f"s-{uuid4().hex[:8]}", description="d", content_type="movie"
            )
        )
        await svc.publish_content(created.id, ContentPublishRequest(status="archived"))
        assert await svc.delete_content(created.id) is True
    async with factory() as session:
        topics = [
            r.topic
            for r in (
                await session.execute(select(OutboxEvent).order_by(OutboxEvent.created_at))
            ).scalars()
        ]
    assert topics == ["content.unpublished", "content.deleted"]


async def test_failed_transaction_leaves_no_event(factory, bus):
    async with factory() as session:
        svc = ContentService(session)
        assert await svc.delete_content(uuid4()) is False  # unknown id: nothing happened
    async with factory() as session:
        assert (await session.execute(select(OutboxEvent))).scalars().all() == []


async def test_concurrent_drains_deliver_each_event_once(factory, bus):
    for _ in range(6):
        await _published_title(factory)

    async def drain() -> int:
        async with factory() as session:
            return await ContentService(session).drain_outbox()

    async with asyncio.timeout(30):
        counts = await asyncio.gather(*(drain() for _ in range(4)))
    assert sum(counts) == 6
    assert len(bus.sent) == 6
    assert len({e.event_id for e in bus.sent}) == 6


async def test_a_failed_publish_is_not_overtaken_by_a_later_event_for_the_same_title(factory, bus):
    """publish fails, unpublish is queued behind it: the unpublish must wait for the publish."""
    content_id = UUID(await _published_title(factory))
    async with factory() as session:
        await ContentService(session).publish_content(
            content_id, ContentPublishRequest(status="archived")
        )
    bus.fail_topics = {"content.published"}  # only the first send fails
    async with factory() as session:
        assert await ContentService(session).drain_outbox() == 0
    assert bus.sent == []  # the unpublish did not overtake the failed publish

    bus.fail_topics = set()
    for _ in range(3):  # one event per title per drain, in order
        async with factory() as session:
            await ContentService(session).drain_outbox()

    assert [e.topic for e in bus.sent] == ["content.published", "content.unpublished"]


async def test_a_title_in_flight_in_another_drain_blocks_its_later_events(factory, bus):
    """A drain holding event 1 of a title must not let a concurrent drain send event 2."""
    content_id = await _published_title(factory)
    async with factory() as session:
        svc = ContentService(session)
        await svc.publish_content(
            content_id and UUID(content_id), ContentPublishRequest(status="archived")
        )
    async with factory() as session:
        repo = ContentService(session).outbox_repo
        first = await repo.claim_pending("drain-a", 10, timedelta(minutes=5))
        await repo.commit()
    async with factory() as session:
        repo = ContentService(session).outbox_repo
        second = await repo.claim_pending("drain-b", 10, timedelta(minutes=5))
        await repo.commit()

    assert [r.topic for r in first] == ["content.published"]
    assert second == []
