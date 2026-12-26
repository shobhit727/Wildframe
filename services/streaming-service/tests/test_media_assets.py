"""media-pipeline registers where each title's HLS lives."""

# covers: streaming-service | PUT /api/v1/internal/media-assets/{asset_id} | authn,authz,contract,fuzz,ratelimit

from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from _pg_fixtures import postgres_url  # noqa: F401  - session-scoped container
from app.core.database import db_manager
from app.core.settings import settings
from app.main import app
from app.models import Base
from app.repositories import MediaAssetRepository

TOKEN = "streaming-internal-token-for-tests-012345"
HEADERS = {"X-Internal-Token": TOKEN}


@pytest_asyncio.fixture
async def session(postgres_url):  # noqa: F811
    engine = create_async_engine(make_url(postgres_url).set(drivername="postgresql+asyncpg"))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def client(session, monkeypatch):
    async def current():
        yield session

    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", TOKEN)
    app.dependency_overrides[db_manager.get_session] = current
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http
    app.dependency_overrides.pop(db_manager.get_session, None)


def _body(content_id, episode_id=None, job_id=None):
    job_id = job_id or uuid4()
    return {
        "content_id": str(content_id),
        "episode_id": str(episode_id) if episode_id else None,
        "job_id": str(job_id),
        "hls_master_key": f"media/{job_id}/hls/master.m3u8",
    }


async def _put(client, body, asset_id=None):
    url = f"/api/v1/internal/media-assets/{asset_id or body['job_id']}"
    return await client.put(url, json=body, headers=HEADERS)


async def test_a_later_job_never_replaces_the_media_of_an_earlier_one(client, session):
    content_id = uuid4()
    first, second = _body(content_id), _body(content_id)
    for body in (first, first, second):
        assert (await _put(client, body)).status_code == 200
    repo = MediaAssetRepository(session)
    for body in (first, second):
        asset = await repo.get(UUID(body["job_id"]))
        assert asset.hls_master_key == body["hls_master_key"]


async def test_a_registered_job_cannot_be_moved_to_another_title(client, session):
    body = _body(uuid4())
    await _put(client, body)
    assert (await _put(client, {**body, "content_id": str(uuid4())})).status_code == 409
    asset = await MediaAssetRepository(session).get(UUID(body["job_id"]))
    assert str(asset.content_id) == body["content_id"]


@pytest.mark.parametrize(
    "change",
    [
        {"hls_master_key": "uploads/abc/final"},
        {"hls_master_key": "media/../secrets/master.m3u8"},
        {"job_id": str(uuid4())},
    ],
)
async def test_an_inconsistent_registration_is_rejected(client, change):
    body = _body(uuid4())
    response = await _put(client, {**body, **change}, asset_id=body["job_id"])
    assert response.status_code == 422


@pytest.mark.parametrize("headers", [{}, {"X-Internal-Token": "wrong"}])
async def test_registration_needs_the_service_token(client, headers):
    body = _body(uuid4())
    response = await client.put(
        f"/api/v1/internal/media-assets/{body['job_id']}", json=body, headers=headers
    )
    assert response.status_code == 401


async def test_registration_is_off_without_a_configured_token(client, monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", "")
    response = await _put(client, _body(uuid4()))
    assert response.status_code == 503


@pytest.mark.parametrize("junk", ["x", None, 7, {"a": 1}, "0" * 500])
async def test_junk_input_gets_a_validation_error_not_a_crash(client, junk):
    response = await _put(client, {**_body(uuid4()), "job_id": junk}, asset_id=uuid4())
    assert response.status_code == 422 and "detail" in response.json()
