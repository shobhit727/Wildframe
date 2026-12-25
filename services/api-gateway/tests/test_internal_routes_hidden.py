"""Service-to-service routes are not reachable through the public gateway."""

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/content/internal/titles/x/upload-target",
        "/api/v1/streaming/internal/media-assets/x",
        "/api/v1/streaming/Internal/media-assets/x",
        "/api/v1/content/%69nternal/titles/x/media",
        "/api/v1/content/%2569nternal/titles/x/media",
        "/api/v1/content/x%252Finternal/titles/x/media",
    ],
)
def test_internal_paths_are_not_proxied(path, monkeypatch):
    def forbidden():
        raise AssertionError("an internal route must not be forwarded")

    monkeypatch.setattr("app.api.gateway_routes.get_shared_client", forbidden)
    assert TestClient(app).get(path).status_code == 404
