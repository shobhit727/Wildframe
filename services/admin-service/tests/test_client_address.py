"""Audit records hold the address the gateway forwards, from the gateway only."""

from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from app.api.routes import admin
from app.core.settings import settings

GATEWAY = "10.0.1.5"


def _request(peer: str) -> Request:
    headers = [(b"x-real-ip", b"203.0.113.7"), (b"x-forwarded-for", b"198.51.100.66")]
    return Request({"type": "http", "headers": headers, "client": (peer, 1)})


@pytest.mark.parametrize(("peer", "recorded"), [(GATEWAY, "203.0.113.7"), ("10.9.9.9",) * 2])
async def test_an_alert_acknowledgement_records_the_client(monkeypatch, peer, recorded):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", GATEWAY)
    service = AsyncMock()
    monkeypatch.setattr(admin, "AdminService", lambda db: service)

    await admin.acknowledge_alert(1, _request(peer), "admin", None)

    assert service.acknowledge_alert.await_args.args[-1] == recorded
