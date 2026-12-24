"""Content an admin removed (stored as ARCHIVED) is hidden from every user read path.

Owner decision (2026-12-09): "removed" stops the content being listed or
searched; the row (and the S3 objects its URLs point at) are never deleted.
"""

from datetime import datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.routes import get_content_service, get_optional_viewer, router
from app.models import ContentStatus, ContentType, Episode, Season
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

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_content_service] = lambda: service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        # A caller-supplied status filter cannot reveal removed content to a user.
        for query in ("", "?status=archived"):
            listed = (await ac.get(f"/api/v1/content{query}")).json()
            assert {c["slug"] for c in listed} == {"live"}, query
        assert (await ac.get(f"/api/v1/content/{gone.id}")).status_code == 404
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
    await ContentService(db_session).drain_outbox()  # published by the outbox worker
    assert [str(e.topic) for e in published] == ["content.unpublished"]
    assert (await ContentRepository(db_session).get_by_id(content.id)) is not None


# --- episodes: admin "removed" must reach the episode table ---------------------------


async def test_publish_endpoint_cannot_remove_an_episode(db_session):
    """Why admin needs a dedicated episode path: an episode id is not a content id."""
    from app.schemas import EpisodeCreateRequest, SeasonCreateRequest

    service = ContentService(db_session)
    content = await service.create_content(_series_request())
    season = await service.create_season(
        content.id, SeasonCreateRequest(season_number=1, title="S1")
    )
    episode = await service.create_episode(
        content.id,
        season.id,
        EpisodeCreateRequest(episode_number=1, title="Pilot", duration_minutes=20),
    )
    assert (
        await service.publish_content(episode.id, ContentPublishRequest(status="archived")) is None
    )


async def test_removed_episode_is_hidden_from_users_but_kept(db_session):
    from app.schemas import EpisodeCreateRequest, SeasonCreateRequest

    service = ContentService(db_session)
    content = await service.create_content(_series_request())
    season = await service.create_season(
        content.id, SeasonCreateRequest(season_number=1, title="S1")
    )
    keep = await service.create_episode(
        content.id,
        season.id,
        EpisodeCreateRequest(episode_number=1, title="Keep", duration_minutes=20),
    )
    gone = await service.create_episode(
        content.id,
        season.id,
        EpisodeCreateRequest(episode_number=2, title="Gone", duration_minutes=20),
    )

    hidden = await service.set_episode_availability(gone.id, False)

    assert hidden is not None and hidden.is_available is False
    assert [e.id for e in await service.list_episodes(content.id, season.id)] == [keep.id]
    assert await service.get_episode(content.id, season.id, gone.id) is None
    # Not deleted: the row is still there and can be shown again.
    restored = await service.set_episode_availability(gone.id, True)
    assert restored is not None
    assert {e.id for e in await service.list_episodes(content.id, season.id)} == {keep.id, gone.id}
    assert await service.set_episode_availability(uuid4(), False) is None


def _series_request():
    from tests.test_content_extra import _content_request

    return _content_request(
        slug=f"series-{uuid4().hex[:8]}", content_type="series", duration_minutes=None
    )


@pytest.fixture
async def admin_episode_client():
    service = make_service(set_episode_availability=_episode_row())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_content_service] = lambda: service
    app.state.service = service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        ac.service = service
        yield ac


def _episode_row():
    from tests.test_routes import _episode

    return _episode()


async def test_episode_availability_endpoint_is_admin_only_and_calls_the_service(
    admin_episode_client,
):
    eid = uuid4()
    url = f"/api/v1/episodes/{eid}/availability"
    # no credentials -> rejected before the service is touched
    denied = await admin_episode_client.put(url, json={"is_available": False})
    assert denied.status_code in (401, 403)
    admin_episode_client.service.set_episode_availability.assert_not_awaited()


async def test_episode_availability_endpoint_hides_and_404s_unknown(admin_episode_client):
    from app.api.routes import get_admin_identity

    app = admin_episode_client._transport.app
    app.dependency_overrides[get_admin_identity] = lambda: "admin-1"
    eid = uuid4()
    url = f"/api/v1/episodes/{eid}/availability"
    ok = await admin_episode_client.put(url, json={"is_available": False})
    assert ok.status_code == 200
    admin_episode_client.service.set_episode_availability.assert_awaited_once_with(eid, False)
    admin_episode_client.service.set_episode_availability.return_value = None
    missing = await admin_episode_client.put(url, json={"is_available": False})
    assert missing.status_code == 404
    bad = await admin_episode_client.put(url, json={})
    assert bad.status_code == 422


SUB_PATHS = [
    "/api/v1/content/{c}/seasons",
    "/api/v1/content/{c}/seasons/{s}",
    "/api/v1/content/{c}/seasons/{s}/episodes",
    "/api/v1/content/{c}/seasons/{s}/episodes/{e}",
    "/api/v1/content/{c}/ratings",
    "/api/v1/content/{c}/recommendations",
    "/api/v1/content/{c}/cast",
]
OWNER = uuid4()
# state -> who may still read the title and its children
STATES = {
    "published": {"anon", "other", "owner", "admin"},
    "draft": {"owner", "admin"},
    "archived": {"admin"},
    "deleted": set(),
}


async def _series(session, state):
    repo = ContentRepository(session)
    title = await _make(repo, f"series-{uuid4().hex}", ContentStatus.PUBLISHED)
    title.creator_id = OWNER
    title.content_type = ContentType.SERIES
    season = Season(content_id=title.id, season_number=1, title="s1")
    session.add(season)
    await session.flush()
    episode = Episode(
        content_id=title.id,
        season_id=season.id,
        episode_number=1,
        title="e1",
        duration_minutes=20,
    )
    session.add(episode)
    if state == "draft":
        title.status = ContentStatus.DRAFT
    elif state == "archived":
        title.status = ContentStatus.ARCHIVED
    elif state == "deleted":
        title.deleted_at = datetime.utcnow()
    await session.commit()
    return {"c": title.id, "s": season.id, "e": episode.id}


def _app(session, viewer):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_content_service] = lambda: ContentService(session)
    app.dependency_overrides[get_optional_viewer] = lambda: {
        "anon": (None, False),
        "other": (uuid4(), False),
        "owner": (OWNER, False),
        "admin": (uuid4(), True),
    }[viewer]
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.parametrize("viewer", ["anon", "other", "owner", "admin"])
@pytest.mark.parametrize("state", STATES)
async def test_children_are_only_as_visible_as_their_title(db_session, state, viewer):
    ids = await _series(db_session, state)
    expected = 200 if viewer in STATES[state] else 404
    async with _app(db_session, viewer) as ac:
        for template in ["/api/v1/content/{c}", *SUB_PATHS]:
            response = await ac.get(template.format(**ids))
            assert response.status_code == expected, (template, state, viewer, response.text)


@pytest.mark.parametrize("state", STATES)
async def test_only_a_published_title_is_playable(db_session, state):
    ids = await _series(db_session, state)
    service = ContentService(db_session)
    assert await service.is_playable(ids["e"], ids["c"]) is (state == "published")


async def test_removed_or_foreign_episodes_are_not_playable(db_session):
    live = await _series(db_session, "published")
    other = await _series(db_session, "published")
    async with _app(db_session, "anon") as ac:
        url = f"/api/v1/episodes/{live['e']}/playable"
        assert (await ac.get(url, params={"content_id": str(live["c"])})).status_code == 204
        # a removed episode cannot be borrowed under another title's id
        assert (await ac.get(url, params={"content_id": str(other["c"])})).status_code == 404
        await ContentService(db_session).set_episode_availability(live["e"], False)
        for params in ({"content_id": str(live["c"])}, {}):
            assert (await ac.get(url, params=params)).status_code == 404
    service = ContentService(db_session)
    # a series has no playable media without an episode row
    assert await service.is_playable(uuid4(), live["c"]) is False


async def test_film_media_ids_follow_their_title(db_session):
    repo = ContentRepository(db_session)
    film = await _make(repo, "film", ContentStatus.PUBLISHED)
    await db_session.commit()
    service = ContentService(db_session)
    assert await service.is_playable(uuid4(), film.id) is True
    assert await service.is_playable(film.id) is True
    film.status = ContentStatus.ARCHIVED
    await db_session.commit()
    assert await service.is_playable(uuid4(), film.id) is False
    assert await service.is_playable(film.id) is False
