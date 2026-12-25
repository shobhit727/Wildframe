"""Edge rules for copyright notices and service-to-service routes."""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.middleware import RateLimiter


@pytest.mark.parametrize(
    "path",
    [
        "/content/api/v1/internal/titles/x/holds/y",
        "/notifications/api/v1/internal/messages",
        "/notifications/api/v1/Internal/messages",
    ],
)
def test_internal_paths_are_not_proxied(path, monkeypatch):
    def forbidden():
        raise AssertionError("an internal route must not be forwarded")

    monkeypatch.setattr("app.api.gateway_routes.get_shared_client", forbidden)
    assert TestClient(app).post(path).status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "bucket"),
    [
        ("post", "/moderation/api/v1/moderation/notices", "notices"),
        ("post", "/moderation/api/v1/moderation/notices/", "notices"),
        ("get", "/moderation/api/v1/moderation/notices", "moderation"),
    ],
)
def test_filing_a_notice_has_its_own_tight_bucket(method, path, bucket, monkeypatch):
    seen = []

    class Limiter:
        async def acquire_rate_limits(self, ip, service, *args, **kwargs):
            seen.append(service)
            return False, None

    monkeypatch.setattr("app.main.rate_limiter", Limiter())
    assert getattr(TestClient(app), method)(path).status_code == 429
    assert seen == [bucket]
    assert RateLimiter(None)._get_limit("notices") == 5
