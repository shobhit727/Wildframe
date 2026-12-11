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

    async def get(self, url):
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
