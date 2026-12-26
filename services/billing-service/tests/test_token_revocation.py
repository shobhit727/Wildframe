"""billing-service verifies through its own wrapper; logout must reach it too."""

from unittest.mock import AsyncMock

import pytest
from app.core import jwt_verifier
from app.main import app
from fastapi.testclient import TestClient
from wildframe_auth import revocation


class FakeRedis:
    def __init__(self, broken=False):
        self.broken = broken

    async def exists(self, *keys):
        if self.broken:
            raise ConnectionError("down")
        return 1


@pytest.mark.parametrize(("broken", "status"), [(False, 401), (True, 503)])
def test_logged_out_or_uncheckable_token_is_refused(monkeypatch, broken, status):
    monkeypatch.setattr(revocation, "_client", lambda: FakeRedis(broken))
    monkeypatch.setattr(jwt_verifier, "get_cached_jwks", AsyncMock(return_value={}))
    monkeypatch.setattr(jwt_verifier, "verify_with_jwks", lambda *a, **k: {"sub": "u"})

    response = TestClient(app, base_url="http://localhost").get(
        "/api/v1/billing/subscription/00000000-0000-0000-0000-000000000001",
        headers={"Authorization": "Bearer logged-out"},
    )

    assert response.status_code == status
