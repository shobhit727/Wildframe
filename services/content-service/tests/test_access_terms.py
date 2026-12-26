# ruff: noqa: F811, F401
"""Playback asks content-service on what terms a title may be watched."""

# covers: content-service | GET /api/v1/internal/access-terms | authn,authz,contract,fuzz,ratelimit

from uuid import uuid4

import pytest

from app.models import Episode, Season
from app.schemas import ContentPublishRequest
from tests.test_title_media import (  # noqa: F401
    HEADERS,
    _approve,
    _processed,
    _title,
    client,
    service,
)

URL = "/api/v1/internal/access-terms"


async def _publish(client, service, title, episode_id=None):
    media = await _processed(client, title, episode_id=episode_id)
    await _approve(client, media)
    await service.publish_content(title.id, ContentPublishRequest(status="published"))
    return media


async def test_terms_of_a_published_title(client, service, db_session):
    title = await _title(service)
    title.is_premium, title.price_usd = True, 3.99
    await db_session.commit()
    params = {"content_id": str(title.id)}
    assert (await client.get(URL, params=params, headers=HEADERS)).status_code == 404  # draft
    media = await _publish(client, service, title)
    response = await client.get(URL, params=params, headers=HEADERS)
    assert response.json() == {
        "content_id": str(title.id),
        "is_premium": True,
        "price_usd": 3.99,
        "job_id": media["job_id"],
    }
    # A newer upload is not offered until an admin approves it.
    newer = await _processed(client, title, uploaded_at="2026-02-01T00:00:00+00:00")
    served = await client.get(URL, params=params, headers=HEADERS)
    assert served.json()["job_id"] == media["job_id"]
    await _approve(client, newer)
    served = await client.get(URL, params=params, headers=HEADERS)
    assert served.json()["job_id"] == newer["job_id"]


async def test_an_episode_takes_its_series_terms(client, service, db_session):
    series = await _title(service, content_type="series")
    season = Season(content_id=series.id, season_number=1, title="S1")
    db_session.add(season)
    await db_session.flush()
    episode = Episode(
        content_id=series.id, season_id=season.id, episode_number=1, title="One", duration_minutes=1
    )
    db_session.add(episode)
    await db_session.commit()
    media = await _publish(client, service, series, episode.id)
    by_episode = await client.get(URL, params={"episode_id": str(episode.id)}, headers=HEADERS)
    assert by_episode.json()["content_id"] == str(series.id)
    assert by_episode.json()["job_id"] == media["job_id"]
    # The series itself has no media; the answer still lets the page load.
    by_series = await client.get(URL, params={"content_id": str(series.id)}, headers=HEADERS)
    assert by_series.status_code == 200 and by_series.json()["job_id"] is None
    wrong = await client.get(
        URL, params={"episode_id": str(episode.id), "content_id": str(uuid4())}, headers=HEADERS
    )
    assert wrong.status_code == 404


@pytest.mark.parametrize("headers", [{}, {"X-Internal-Token": "wrong"}])
async def test_it_needs_the_service_token(client, headers):
    response = await client.get(URL, params={"content_id": str(uuid4())}, headers=headers)
    assert response.status_code == 401


@pytest.mark.parametrize("params", [{}, {"content_id": "x"}, {"episode_id": "0" * 500}])
async def test_junk_is_rejected(client, params):
    response = await client.get(URL, params=params, headers=HEADERS)
    assert response.status_code == 422 and "detail" in response.json()
