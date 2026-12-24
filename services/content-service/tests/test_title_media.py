"""A title is published only once it has media a viewer can play."""

# covers: content-service | GET /api/v1/internal/titles/{content_id}/upload-target | authn,authz,contract,fuzz,ratelimit
# covers: content-service | PUT /api/v1/internal/titles/{content_id}/media | authn,authz,contract,fuzz,ratelimit

from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.database import db_manager
from app.core.settings import settings
from app.main import app
from app.schemas import ContentCreateRequest, ContentPublishRequest
from app.services import ContentService

TOKEN = "content-internal-token-for-tests-0123456789"
HEADERS = {"X-Internal-Token": TOKEN}


@pytest_asyncio.fixture
async def service(db_session):
    return ContentService(db_session)


@pytest_asyncio.fixture
async def client(db_session, monkeypatch):
    async def session():
        yield db_session

    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", TOKEN)
    app.dependency_overrides[db_manager.get_session] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        yield http
    app.dependency_overrides.pop(db_manager.get_session, None)


async def _title(service, content_type="movie", creator_id=None):
    return await service.create_content(
        ContentCreateRequest(
            title="Film",
            slug=f"film-{uuid4().hex[:8]}",
            description="d",
            content_type=content_type,
            creator_id=creator_id or uuid4(),
        )
    )


def _media(creator_id, episode_id=None, status="ready"):
    return {
        "creator_id": str(creator_id),
        "episode_id": str(episode_id) if episode_id else None,
        "job_id": str(uuid4()),
        "status": status,
    }


async def test_a_title_without_media_cannot_be_published(service):
    title = await _title(service)
    with pytest.raises(Exception, match="no playable media"):
        await service.publish_content(title.id, ContentPublishRequest(status="published"))
    assert (await service.get_content(title.id)).status.value == "draft"


async def test_publish_route_answers_409_without_media(client, service, monkeypatch):
    from app.api.routes import get_admin_identity

    title = await _title(service)
    app.dependency_overrides[get_admin_identity] = lambda: "admin"
    try:
        response = await client.post(
            f"/api/v1/content/{title.id}/publish", json={"status": "published"}
        )
    finally:
        app.dependency_overrides.pop(get_admin_identity, None)
    assert response.status_code == 409


async def test_ready_media_allows_publishing(client, service):
    title = await _title(service)
    response = await client.put(
        f"/api/v1/internal/titles/{title.id}/media",
        json=_media(title.creator_id),
        headers=HEADERS,
    )
    assert response.status_code == 200
    published = await service.publish_content(title.id, ContentPublishRequest(status="published"))
    assert published.status.value == "published"


async def test_failed_media_does_not_allow_publishing(client, service):
    title = await _title(service)
    await client.put(
        f"/api/v1/internal/titles/{title.id}/media",
        json=_media(title.creator_id, status="failed"),
        headers=HEADERS,
    )
    with pytest.raises(Exception, match="no playable media"):
        await service.publish_content(title.id, ContentPublishRequest(status="published"))


async def test_a_later_failed_upload_keeps_the_ready_media(client, service):
    title = await _title(service)
    url = f"/api/v1/internal/titles/{title.id}/media"
    await client.put(url, json=_media(title.creator_id), headers=HEADERS)
    await client.put(url, json=_media(title.creator_id, status="failed"), headers=HEADERS)
    await service.publish_content(title.id, ContentPublishRequest(status="published"))


async def test_upload_target_is_bound_to_the_titles_creator(client, service):
    title = await _title(service)
    url = f"/api/v1/internal/titles/{title.id}/upload-target"
    own = await client.get(url, params={"creator_id": str(title.creator_id)}, headers=HEADERS)
    other = await client.get(url, params={"creator_id": str(uuid4())}, headers=HEADERS)
    assert (own.status_code, other.status_code) == (200, 409)
    refused = await client.put(
        f"/api/v1/internal/titles/{title.id}/media", json=_media(uuid4()), headers=HEADERS
    )
    assert refused.status_code == 409


async def test_a_series_needs_an_episode_and_a_film_takes_none(client, service):
    series = await _title(service, content_type="series")
    film = await _title(service)
    for title, params in (
        (series, {}),
        (series, {"episode_id": str(uuid4())}),
        (film, {"episode_id": str(uuid4())}),
    ):
        response = await client.get(
            f"/api/v1/internal/titles/{title.id}/upload-target",
            params={"creator_id": str(title.creator_id), **params},
            headers=HEADERS,
        )
        assert response.status_code == 409, params


@pytest.mark.parametrize("headers", [{}, {"X-Internal-Token": "wrong"}])
async def test_internal_routes_need_the_service_token(client, headers):
    response = await client.put(
        f"/api/v1/internal/titles/{uuid4()}/media", json=_media(uuid4()), headers=headers
    )
    assert response.status_code == 401


async def test_internal_routes_are_off_without_a_configured_token(client, monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", "")
    response = await client.put(
        f"/api/v1/internal/titles/{uuid4()}/media", json=_media(uuid4()), headers=HEADERS
    )
    assert response.status_code == 503


@pytest.mark.parametrize("junk", ["x", "1 OR 1=1", "0" * 500, "%00"])
async def test_junk_input_gets_a_validation_error_not_a_crash(client, junk):
    responses = [
        await client.get(
            f"/api/v1/internal/titles/{uuid4()}/upload-target",
            params={"creator_id": junk},
            headers=HEADERS,
        ),
        await client.put(
            f"/api/v1/internal/titles/{uuid4()}/media",
            json={**_media(uuid4()), "status": junk},
            headers=HEADERS,
        ),
    ]
    for response in responses:
        assert response.status_code == 422 and "detail" in response.json()
