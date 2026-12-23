"""Gateway request-ID handling (#06): server-generated, forwarded, echoed in errors."""

import uuid

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.core.settings import settings


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    return TestClient(
        main_module.create_app(), base_url="http://localhost", raise_server_exceptions=False
    )


def _uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def test_client_request_id_is_never_echoed(client):
    r = client.get("/health", headers={"X-Request-ID": "spoofed-id-12345"})
    assert r.headers["x-request-id"] != "spoofed-id-12345"
    assert _uuid(r.headers["x-request-id"])


def test_malformed_correlation_id_is_replaced(client):
    r = client.get("/health", headers={"X-Correlation-ID": "bad id\twith space"})
    assert _uuid(r.headers["x-correlation-id"])


def test_well_formed_correlation_id_is_accepted(client):
    cid = "client-corr-0001"
    r = client.get("/health", headers={"X-Correlation-ID": cid})
    assert r.headers["x-correlation-id"] == cid


def test_error_body_request_id_matches_response_header():
    from tests.test_body_streaming import _upstream, gateway

    with gateway(_upstream()) as (c, _cap, _lim):
        r = c.get("/not-a-service/api/v1/x")
    detail = r.json()["detail"]
    assert detail["request_id"] != "unknown"
    assert detail["request_id"] == r.headers["x-request-id"]


def test_ids_are_forwarded_upstream():
    """The proxy must send the gateway-generated IDs, not the client's."""
    from tests.test_body_streaming import _upstream, gateway

    with gateway(_upstream([b"{}"])) as (c, cap, _lim):
        r = c.get(
            "/content/api/v1/titles",
            headers={"X-Request-ID": "spoofed-id-12345", "X-Correlation-ID": "client-corr-0001"},
        )
    h = cap["headers"]
    assert h["x-request-id"] == r.headers["x-request-id"]
    assert h["x-request-id"] != "spoofed-id-12345"
    assert h["x-correlation-id"] == "client-corr-0001" == r.headers["x-correlation-id"]
