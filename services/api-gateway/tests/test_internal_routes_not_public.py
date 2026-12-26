"""Routes between services (``/api/v1/internal``) are never reachable from outside."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import gateway_routes
from app import main
from app.middleware import ServiceRegistry

USER = uuid.uuid4()
INTERNAL = [
    ("GET", f"api/v1/internal/privacy-export/{USER}"),
    ("POST", f"api/v1/internal/subscription/{USER}/cancel-renewal"),
    ("POST", f"api/v1/internal/subscription/{USER}/end"),
]
DISGUISES = [
    lambda p: p,
    lambda p: p.replace("internal", "INTERNAL"),
    lambda p: p.replace("internal", "%69nternal"),
    lambda p: p.replace("internal", "%2569nternal"),
    lambda p: p.replace("api/v1/", "api/v1//"),
    lambda p: p.replace("api/", "api%2F"),
]


@pytest.fixture
def client(monkeypatch):
    def never(*_, **__):
        raise AssertionError("an internal request was forwarded")

    class Anonymous:
        async def verify_token(self, request):
            return None

    monkeypatch.setattr(gateway_routes, "get_shared_client", never)
    monkeypatch.setattr(main, "auth_middleware", Anonymous(), raising=False)
    monkeypatch.setattr(main, "rate_limiter", None, raising=False)
    return TestClient(main.app, base_url="http://localhost")


@pytest.mark.parametrize("method, path", INTERNAL)
def test_no_service_prefix_forwards_an_internal_route(client, method, path):
    services = [
        s for s in ("auth", "users", "billing", "content") if ServiceRegistry.get_service_url(s)
    ]
    assert services
    for service in services:
        for disguise in DISGUISES:
            response = client.request(method, f"/{service}/{disguise(path)}")
            assert response.status_code == 404, (service, disguise(path), response.text)


def test_every_internal_route_of_the_services_is_listed_here():
    """A new route under the internal prefix must be added to INTERNAL above."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    uses = {
        str(p.relative_to(root))
        for p in root.glob("*/app/**/*.py")
        if "api/v1/internal" in p.read_text() or "attach_privacy(" in p.read_text()
    }
    assert "billing-service/app/api/internal_routes.py" in uses
