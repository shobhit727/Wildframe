"""A takedown hold hides a title, keeps it, and can be undone."""

from uuid import uuid4

import os
from contextlib import ExitStack

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

from app.core.database import db_manager
from app.core.settings import settings
from app.main import app
from app.models import Base, Content, ContentStatus, ContentType
from app.schemas import ContentPublishRequest
from app.services import ContentService, HoldConflict

TOKEN = "internal-token-for-tests-only-0123456789"


@pytest.fixture
async def factory():
    """TEST_DATABASE_URL must name a disposable PostgreSQL database."""
    url = os.environ.get("TEST_DATABASE_URL")
    with ExitStack() as stack:
        if not url:
            url = stack.enter_context(PostgresContainer("postgres:15")).get_connection_url()
        engine = create_async_engine(make_url(url).set(drivername="postgresql+asyncpg"))
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
        await engine.dispose()


async def _title(factory, status=ContentStatus.PUBLISHED):
    content_id = uuid4()
    async with factory() as session:
        session.add(
            Content(
                id=content_id,
                title="t",
                slug=str(content_id),
                description="d",
                content_type=ContentType.MOVIE,
                status=status,
            )
        )
        await session.commit()
    return content_id


async def _status(factory, content_id):
    async with factory() as session:
        return (await session.get(Content, content_id)).status


async def _do(factory, method, *args):
    async with factory() as session:
        return await getattr(ContentService(session), method)(*args)


async def test_hold_hides_and_release_restores(factory):
    title, hold = await _title(factory), uuid4()
    assert await _do(factory, "place_hold", title, hold)
    assert await _status(factory, title) == ContentStatus.ARCHIVED
    assert await _do(factory, "release_hold", title, hold)
    assert await _status(factory, title) == ContentStatus.PUBLISHED


async def test_a_held_title_cannot_be_republished(factory):
    title = await _title(factory)
    await _do(factory, "place_hold", title, uuid4())
    with pytest.raises(HoldConflict):
        await _do(factory, "publish_content", title, ContentPublishRequest(status="published"))
    assert await _status(factory, title) == ContentStatus.ARCHIVED


async def test_the_title_returns_only_after_the_last_hold(factory):
    title, first, second = await _title(factory), uuid4(), uuid4()
    await _do(factory, "place_hold", title, first)
    await _do(factory, "place_hold", title, second)
    await _do(factory, "release_hold", title, first)
    assert await _status(factory, title) == ContentStatus.ARCHIVED
    await _do(factory, "release_hold", title, second)
    assert await _status(factory, title) == ContentStatus.PUBLISHED


async def test_an_archive_made_while_held_survives_the_release(factory):
    title, hold = await _title(factory), uuid4()
    await _do(factory, "place_hold", title, hold)
    await _do(factory, "publish_content", title, ContentPublishRequest(status="archived"))
    await _do(factory, "release_hold", title, hold)
    assert await _status(factory, title) == ContentStatus.ARCHIVED


async def test_release_never_publishes_a_draft(factory):
    title, hold = await _title(factory, ContentStatus.DRAFT), uuid4()
    await _do(factory, "place_hold", title, hold)
    await _do(factory, "release_hold", title, hold)
    assert await _status(factory, title) == ContentStatus.DRAFT


async def test_repeats_are_safe_and_a_released_hold_can_be_placed_again(factory):
    title, hold = await _title(factory), uuid4()
    await _do(factory, "place_hold", title, hold)
    await _do(factory, "place_hold", title, hold)
    await _do(factory, "release_hold", title, hold)
    await _do(factory, "release_hold", title, hold)
    assert await _status(factory, title) == ContentStatus.PUBLISHED
    await _do(factory, "place_hold", title, hold)
    assert await _status(factory, title) == ContentStatus.ARCHIVED


@pytest.mark.parametrize(
    ("configured", "sent", "expected"),
    [("", TOKEN, 503), (TOKEN, None, 401), (TOKEN, "wrong", 401), (TOKEN, TOKEN, 200)],
)
async def test_only_the_internal_token_places_a_hold(
    factory, monkeypatch, configured, sent, expected
):
    title = await _title(factory)

    async def session():
        async with factory() as s:
            yield s

    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", configured)
    app.dependency_overrides[db_manager.get_session] = session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
            response = await http.put(
                f"/api/v1/internal/titles/{title}/holds/{uuid4()}",
                headers={"X-Internal-Token": sent} if sent else {},
            )
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == expected
    assert (await _status(factory, title) == ContentStatus.ARCHIVED) == (expected == 200)
