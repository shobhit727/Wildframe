"""Playback is refused for content an admin removed (content-service answers 404)."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.routes import get_streaming_service
from app.api.routes import get_current_user_id as streaming_user_di
from app.core import catalog
from app.main import app


def _gone():
    return AsyncMock(side_effect=HTTPException(status_code=404, detail="Content not available"))


@pytest.fixture
def api(monkeypatch):
    user_id = uuid4()
    service = MagicMock()
    service.start_playback_session = AsyncMock()
    service.get_manifest = AsyncMock(return_value=MagicMock(episode_id=uuid4(), content_id=uuid4()))
    service.get_manifest_for_episode = AsyncMock(return_value=MagicMock(content_id=uuid4()))
    service.require_manifest_session = AsyncMock()
    app.dependency_overrides[get_streaming_service] = lambda: service
    app.dependency_overrides[streaming_user_di] = lambda: user_id
    monkeypatch.setattr("app.api.routes.ensure_content_available", _gone())
    with TestClient(app, base_url="http://localhost") as c:
        yield c, service, user_id
    app.dependency_overrides.clear()


def test_cannot_start_playback_of_removed_content(api):
    client, service, user_id = api
    r = client.post(
        "/api/v1/playback-sessions",
        json={"user_id": str(user_id), "content_id": str(uuid4()), "device_id": "d"},
    )
    assert r.status_code == 404
    service.start_playback_session.assert_not_awaited()


def test_cannot_fetch_manifest_of_removed_content(api):
    client, service, _ = api
    assert client.get(f"/api/v1/manifests/{uuid4()}").status_code == 404
    assert client.get(f"/api/v1/episodes/{uuid4()}/manifest").status_code == 404
    service.require_manifest_session.assert_not_awaited()


class _Client:
    def __init__(self, status=None, error=None):
        self.status, self.error = status, error

    def __call__(self, **_kw):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return None

    async def get(self, url, params=None):
        self.url, self.params = url, params
        if self.error:
            raise self.error
        return MagicMock(status_code=self.status)


@pytest.mark.parametrize(("status", "expected"), [(404, 404), (500, 503)])
async def test_catalog_check_maps_status(monkeypatch, status, expected):
    monkeypatch.setattr(catalog.httpx, "AsyncClient", _Client(status=status))
    with pytest.raises(HTTPException) as exc:
        await catalog.ensure_content_available(uuid4())
    assert exc.value.status_code == expected


async def test_catalog_check_is_503_when_unreachable(monkeypatch):
    monkeypatch.setattr(catalog.httpx, "AsyncClient", _Client(error=httpx.ConnectError("x")))
    with pytest.raises(HTTPException) as exc:
        await catalog.ensure_content_available(uuid4())
    assert exc.value.status_code == 503


async def test_catalog_check_passes_for_visible_content(monkeypatch):
    monkeypatch.setattr(catalog.httpx, "AsyncClient", _Client(status=200))
    assert await catalog.ensure_content_available(uuid4()) is None


async def test_episode_check_asks_about_the_episode_and_its_title(monkeypatch):
    fake = _Client(status=204)
    monkeypatch.setattr(catalog.httpx, "AsyncClient", fake)
    title, episode = uuid4(), uuid4()
    await catalog.ensure_content_available(title, episode)
    assert fake.url.endswith(f"/api/v1/episodes/{episode}/playable")
    assert fake.params == {"content_id": str(title)}


@pytest.fixture
def removed_episode(monkeypatch):
    """The title is live but one episode of it was removed."""
    user_id, content_id, episode_id = uuid4(), uuid4(), uuid4()

    async def check(_content_id, episode=None):
        if episode == episode_id:
            raise HTTPException(status_code=404, detail="Content not available")

    session = MagicMock(user_id=user_id, content_id=content_id, episode_id=episode_id)
    manifest = MagicMock(content_id=content_id, episode_id=episode_id)
    service = MagicMock()
    for name in ("start_playback_session", "update_playback_session", "create_download_session"):
        setattr(service, name, AsyncMock())
    service.get_playback_session = AsyncMock(return_value=session)
    service.check_session_valid_for_playback = AsyncMock(return_value=True)
    service.get_manifest = AsyncMock(return_value=manifest)
    service.get_manifest_for_episode = AsyncMock(return_value=manifest)
    service.require_manifest_session = AsyncMock()
    service.verify_signed_url = MagicMock(return_value=True)
    app.dependency_overrides[get_streaming_service] = lambda: service
    app.dependency_overrides[streaming_user_di] = lambda: user_id
    monkeypatch.setattr("app.api.routes.ensure_content_available", check)
    with TestClient(app, base_url="http://localhost") as c:
        yield c, service, {"user": str(user_id), "content": str(content_id), "ep": str(episode_id)}
    app.dependency_overrides.clear()


PATHS = {
    "start": (
        "POST",
        "/api/v1/playback-sessions",
        {"user_id": "{user}", "content_id": "{content}", "episode_id": "{ep}", "device_id": "d"},
    ),
    "resume": ("PATCH", "/api/v1/playback-sessions/{content}", {"status": "active"}),
    "progress": ("PATCH", "/api/v1/playback-sessions/{content}", {"current_position_seconds": 5}),
    "manifest": ("GET", "/api/v1/manifests/{content}", None),
    "episode_manifest": ("GET", "/api/v1/episodes/{ep}/manifest", None),
    "signed_manifest": (
        "GET",
        "/api/v1/episodes/{ep}/manifest?session_id={content}&signature=s&expires=9999999999",
        None,
    ),
    "signed_url": (
        "POST",
        "/api/v1/playback-sessions/signed-url",
        {"session_id": "{content}", "content_id": "{content}"},
    ),
    "download": (
        "POST",
        "/api/v1/download-sessions",
        {"user_id": "{user}", "episode_id": "{ep}", "device_id": "d", "resolution": "720p"},
    ),
}


@pytest.mark.parametrize("name", PATHS)
def test_removed_episode_of_a_live_title_is_not_played(removed_episode, name):
    client, service, ids = removed_episode
    method, url, body = PATHS[name]
    body = body and {k: v.format(**ids) if isinstance(v, str) else v for k, v in body.items()}
    r = client.request(method, url.format(**ids), json=body)
    assert r.status_code == 404, (r.status_code, r.text)
    service.start_playback_session.assert_not_awaited()
    service.update_playback_session.assert_not_awaited()
    service.create_download_session.assert_not_awaited()
    service.generate_signed_url.assert_not_called()


def test_a_session_on_a_removed_episode_can_still_be_ended(removed_episode):
    client, service, ids = removed_episode
    service.update_playback_session.side_effect = HTTPException(status_code=409)
    client.patch(f"/api/v1/playback-sessions/{ids['content']}", json={"status": "completed"})
    service.update_playback_session.assert_awaited_once()
