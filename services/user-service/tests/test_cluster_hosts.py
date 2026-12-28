"""In production the service answers to the names the cluster uses for it."""

import socket

import pytest
from fastapi.testclient import TestClient

from app.core.settings import settings
from app.main import create_app


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("user-service:8000", 200),
        (socket.gethostbyname(socket.gethostname()), 200),
        ("evil.example.com", 400),
    ],
)
def test_production_host_check(monkeypatch, host, status):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    client = TestClient(create_app(), base_url=f"http://{host}")
    assert client.get("/health").status_code == status
