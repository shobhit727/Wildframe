"""Content an admin removed (stored as ARCHIVED) is hidden from every user read path.

Owner decision (2026-12-09): "removed" stops the content being listed or
searched; the row (and the S3 objects its URLs point at) are never deleted.
"""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.routes import get_content_service, router
from app.models import ContentStatus, ContentType
from app.repositories import ContentRecommendationRepository, ContentRepository
from app.schemas import ContentPublishRequest
from app.services import ContentService
from tests.test_routes import make_service

HIDDEN_GET_PATHS = [
    "/api/v1/content/{cid}/seasons",
    "/api/v1/content/{cid}/seasons/{cid}",
    "/api/v1/content/{cid}/seasons/{cid}/episodes",
    "/api/v1/content/{cid}/seasons/{cid}/episodes/{cid}",
    "/api/v1/content/{cid}/ratings",
    "/api/v1/content/{cid}/recommendations",
    "/api/v1/content/{cid}/cast",
]


@pytest.fixture
async def hidden_client():
    service = make_service(is_hidden=True)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_content_service] = lambda: service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


@pytest.mark.parametrize("template", HIDDEN_GET_PATHS)
async def test_sub_resources_of_removed_content_are_404(hidden_client, template):
    cid = uuid4()
    response = await hidden_client.get(template.format(cid=cid))
    assert response.status_code == 404


async def _make(repo, slug, status):
    content = await repo.create(
        title=slug, slug=slug, description="d", content_type=ContentType.MOVIE
    )
    content.status = status
    await repo.flush()
    return content


async def test_removed_content_is_hidden_but_not_deleted(db_session):
    repo = ContentRepository(db_session)
    live = await _make(repo, "live", ContentStatus.PUBLISHED)
    gone = await _make(repo, "gone", ContentStatus.ARCHIVED)
    await db_session.commit()
    service = ContentService(db_session)

    listed = {c.slug for c in await service.list_content()}
    assert listed == {"live"}
    # A caller-supplied status filter cannot reveal removed content.
    assert await service.list_content(status="archived") == []
    assert await service.get_content(gone.id) is None
    assert await service.get_content_by_slug("gone") is None
    assert await service.is_hidden(gone.id) is True
    assert await service.is_hidden(live.id) is False
    assert (await service.get_content(live.id)).slug == "live"
    # The row is kept: an admin can still reach it by id to restore it.
    assert (await repo.get_by_id(gone.id)).deleted_at is None


async def test_removed_content_is_not_recommended(db_session):
    repo = ContentRepository(db_session)
    base = await _make(repo, "base", ContentStatus.PUBLISHED)
    live = await _make(repo, "live", ContentStatus.PUBLISHED)
    gone = await _make(repo, "gone", ContentStatus.ARCHIVED)
    rec_repo = ContentRecommendationRepository(db_session)
    await rec_repo.create(base.id, live.id, 0.5, "similar")
    await rec_repo.create(base.id, gone.id, 0.9, "similar")
    await db_session.commit()

    recs = await rec_repo.get_recommendations(base.id)
    assert [r.recommended_content_id for r in recs] == [live.id]


async def test_archiving_emits_unpublished_event(db_session, monkeypatch):
    """The path admin "removed" uses: publish(status=archived) emits content.unpublished."""
    repo = ContentRepository(db_session)
    content = await _make(repo, "to-remove", ContentStatus.PUBLISHED)
    await db_session.commit()
    published = []

    class _Pub:
        async def publish(self, event):
            published.append(event)

    monkeypatch.setattr("app.core.events.get_event_publisher", lambda: _Pub())
    await ContentService(db_session).publish_content(
        content.id, ContentPublishRequest(status="archived")
    )
    assert [str(e.topic) for e in published] == ["content.unpublished"]
    assert (await ContentRepository(db_session).get_by_id(content.id)) is not None
