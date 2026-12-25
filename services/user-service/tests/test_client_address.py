"""Device records hold the address the gateway forwards, from the gateway only."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.requests import Request

from app.api import routes
from app.core.settings import settings

GATEWAY = "10.0.1.5"


@pytest.mark.parametrize(("peer", "recorded"), [(GATEWAY, "203.0.113.7"), ("10.9.9.9",) * 2])
async def test_device_registration_records_the_client(monkeypatch, peer, recorded):
    monkeypatch.setattr(settings, "TRUSTED_PROXIES", GATEWAY)
    request = Request(
        {"type": "http", "headers": [(b"x-real-ip", b"203.0.113.7")], "client": (peer, 1)}
    )
    service = AsyncMock()

    await routes.register_device(uuid4(), request, AsyncMock(), service)

    assert service.register_device.await_args.args[-1] == recorded
