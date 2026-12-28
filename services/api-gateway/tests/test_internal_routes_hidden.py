"""Service-to-service routes are not reachable through the public gateway."""

import pytest
from fastapi.testclient import TestClient

from app.api.gateway_routes import get_optional_user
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


@pytest.mark.parametrize(
    "path",
    [
        "/notifications/internal/mail",
        "/notifications/internal/mail/",
        "/notifications//internal/mail",
        "/notifications/Internal/mail",
        "/notifications/%69nternal/mail",
        "/notifications/%2569nternal/mail",
        "/notifications/internal%2Fmail",
        "/notifications/x%252Finternal/mail",
        "/notifications/x%5Cinternal/mail",
    ],
)
def test_the_mail_route_is_not_proxied(path, monkeypatch):
    """The paths name a registered service first, so only the block can refuse them."""

    def forbidden():
        raise AssertionError("an internal route must not be forwarded")

    monkeypatch.setattr("app.api.gateway_routes.get_shared_client", forbidden)
    monkeypatch.setitem(app.dependency_overrides, get_optional_user, lambda: None)
    response = TestClient(app).post(path, json={})
    assert response.status_code == 404
    assert "Service not found" not in response.text
