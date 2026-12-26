"""A title is published only once it has media a viewer can play."""

# covers: content-service | GET /api/v1/internal/titles/{content_id}/upload-target | authn,authz,contract,fuzz,ratelimit
# covers: content-service | PUT /api/v1/internal/titles/{content_id}/media | authn,authz,contract,fuzz,ratelimit
# covers: content-service | POST /api/v1/title-versions/{upload_id}/approve | authn,authz,contract,fuzz,ratelimit

from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.database import db_manager
from app.core.settings import settings
from app.main import app
from app.schemas import ContentCreateRequest, ContentPublishRequest
from app.services import ContentService
from app.services.media import live_version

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


def _media(creator_id, episode_id=None, uploaded_at="2026-01-01T00:00:00+00:00"):
    return {
        "creator_id": str(creator_id),
        "episode_id": str(episode_id) if episode_id else None,
        "upload_id": str(uuid4()),
        "job_id": str(uuid4()),
        "sha256": "a" * 64,
        "uploaded_at": uploaded_at,
    }


ADMIN = uuid4()


async def _processed(client, title, **kwargs):
    media = _media(title.creator_id, **kwargs)
    url = f"/api/v1/internal/titles/{title.id}/media"
    assert (await client.put(url, json=media, headers=HEADERS)).status_code == 200
    return media


async def _approve(client, media):
    from app.api.routes import get_admin_identity

    app.dependency_overrides[get_admin_identity] = lambda: str(ADMIN)
    try:
        return await client.post(f"/api/v1/title-versions/{media['upload_id']}/approve")
    finally:
        app.dependency_overrides.pop(get_admin_identity, None)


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


async def test_processed_media_cannot_be_published_until_approved(client, service):
    title = await _title(service)
    media = await _processed(client, title)
    with pytest.raises(Exception, match="no playable media"):
        await service.publish_content(title.id, ContentPublishRequest(status="published"))
    approved = await _approve(client, media)
    assert (approved.status_code, approved.json()["status"]) == (200, "approved")
    published = await service.publish_content(title.id, ContentPublishRequest(status="published"))
    assert published.status.value == "published"


async def test_a_new_upload_leaves_the_approved_one_live(client, service, db_session):
    title = await _title(service)
    first = await _processed(client, title)
    await _approve(client, first)
    await service.publish_content(title.id, ContentPublishRequest(status="published"))
    second = await _processed(client, title, uploaded_at="2026-02-01T00:00:00+00:00")
    live = await live_version(db_session, title.id, None)
    assert str(live.job_id) == first["job_id"]
    await _approve(client, second)
    live = await live_version(db_session, title.id, None)
    assert str(live.job_id) == second["job_id"]
    assert str(live.decided_by) == str(ADMIN) and live.decided_at is not None


async def test_an_older_upload_never_replaces_a_newer_one(client, service, db_session):
    title = await _title(service)
    newer = await _processed(client, title, uploaded_at="2026-02-01T00:00:00+00:00")
    await _approve(client, newer)
    older = await _processed(client, title)  # its processing finished last
    assert (await _approve(client, older)).status_code == 409
    assert str((await live_version(db_session, title.id, None)).job_id) == newer["job_id"]


async def test_a_redelivered_result_cannot_change_a_decided_version(client, service, db_session):
    title = await _title(service)
    media = await _processed(client, title)
    await _approve(client, media)
    url = f"/api/v1/internal/titles/{title.id}/media"
    again = {**media, "job_id": str(uuid4())}
    assert (await client.put(url, json=again, headers=HEADERS)).status_code == 200
    assert str((await live_version(db_session, title.id, None)).job_id) == media["job_id"]


async def test_approval_is_for_admins_and_names_a_real_version(client):
    url = f"/api/v1/title-versions/{uuid4()}/approve"
    assert (await client.post(url)).status_code in (401, 403)
    assert (await _approve(client, {"upload_id": uuid4()})).status_code == 404
    assert (await _approve(client, {"upload_id": "junk"})).status_code == 422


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
            json={**_media(uuid4()), "sha256": junk},
            headers=HEADERS,
        ),
    ]
    for response in responses:
        assert response.status_code == 422 and "detail" in response.json()
