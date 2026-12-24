"""A parked title stays recorded until the catalog answers, then converges (real PostgreSQL)."""

import os
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import event_consumer
from app.core.event_consumer import _reconcile_parked
from app.models import Base
from app.repositories import ContentEventAttemptRepository, ParkedContentEventRepository
from app.services import CatalogUnavailable


@pytest.mark.asyncio
async def test_a_parked_title_is_reconciled_once_the_catalog_answers():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        from testcontainers.postgres import PostgresContainer

        container = PostgresContainer("postgres:15").start()
        url = container.get_connection_url()
    engine = create_async_engine(make_url(url).set(drivername="postgresql+asyncpg"))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine)
    content_id = uuid4()
    async with factory.begin() as session:
        await ParkedContentEventRepository(session).park(content_id, "content.published", "500")
    catalog = MagicMock()
    catalog._fetch_detail = AsyncMock(side_effect=CatalogUnavailable("500"))
    es = MagicMock(index=AsyncMock(), delete=AsyncMock(return_value={"result": "deleted"}))

    async def waiting() -> list:
        async with factory.begin() as session:
            rows = await ParkedContentEventRepository(session).list_all()
        return [row[0] for row in rows if row[0] == content_id]

    try:
        await _reconcile_parked(catalog, es, factory)
        assert await waiting() == [content_id]
        first_seen = event_consumer.EVENTS_OLDEST_PARKED._value.get()
        assert first_seen > 0
        # Parked again later: the age still counts from the first time.
        async with factory.begin() as session:
            await ParkedContentEventRepository(session).park(content_id, "t", "500")
        await _reconcile_parked(catalog, es, factory)
        assert event_consumer.EVENTS_OLDEST_PARKED._value.get() == first_seen

        catalog._fetch_detail = AsyncMock(return_value={"title": "T", "content_type": "movie"})
        await _reconcile_parked(catalog, es, factory)
        assert await waiting() == []
        es.index.assert_awaited()
        assert event_consumer.EVENTS_OLDEST_PARKED._value.get() == 0

        key = ("content.published", 0, 7)
        for expected in (1, 2, 3):
            async with factory.begin() as session:
                assert await ContentEventAttemptRepository(session).bump(*key) == expected
        async with factory.begin() as session:
            await ContentEventAttemptRepository(session).clear(*key)
        async with factory.begin() as session:
            assert await ContentEventAttemptRepository(session).bump(*key) == 1
            await ContentEventAttemptRepository(session).clear(*key)
    finally:
        await engine.dispose()
