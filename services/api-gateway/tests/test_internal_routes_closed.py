"""Routes for our own services are not forwarded."""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.middleware import ServiceRegistry


@pytest.fixture
def client(monkeypatch):
    # Nothing listens there: a forwarded request answers 5xx, never 404.
    services = dict(ServiceRegistry.SERVICES, notifications="http://127.0.0.1:9")
    monkeypatch.setattr(ServiceRegistry, "SERVICES", services)
    with TestClient(create_app(), raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.mark.parametrize(
    "path",
    [
        "/notifications/internal/mail",
        "/notifications//internal/mail",
        "/notifications/INTERNAL/mail",
        "/notifications/%69nternal/mail",
        "/notifications/%2569nternal/mail",
        "/notifications/api/v1/..%2f..%2finternal/mail",
    ],
)
def test_the_gateway_does_not_forward_internal_routes(client, path):
    assert client.post(path, json={}).status_code == 404


def test_other_routes_are_still_forwarded(client):
    assert client.post("/notifications/api/v1/notifications/send", json={}).status_code >= 500
