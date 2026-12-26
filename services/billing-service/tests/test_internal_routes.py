"""The routes auth-service calls for the subscription of a deleted account."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from wildframe_auth import verifier

from app.api.billing_routes import get_billing_service
from app.main import create_app
from app.services import CancellationFailed

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
USER = uuid.uuid4()
BASE = "/api/v1/internal/subscription"
ACTIONS = ("cancel-renewal", "end")


def bearer(user=USER, **changes):
    now = datetime.now(UTC)
    claims = {
        "sub": "auth-service",
        "user_id": str(user),
        "type": "internal",
        "aud": "wildframe-internal",
        "iss": "wildframe-auth",
        "iat": now,
        "exp": now + timedelta(seconds=60),
    } | changes
    return {"Authorization": "Bearer " + jwt.encode(claims, KEY, "RS256", headers={"kid": "k1"})}


@pytest.fixture
def api(monkeypatch):
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)

    async def keys(*_, **__):
        return {"keys": [jwk | {"kid": "k1", "alg": "RS256"}]}

    monkeypatch.setattr(verifier, "_jwks_or_unavailable", keys)
    service = AsyncMock()
    app = create_app()
    app.dependency_overrides[get_billing_service] = lambda: service
    client = TestClient(app, base_url="http://localhost")
    client.service = service
    return client


# covers: billing-service | POST /api/v1/internal/subscription/{user_id}/cancel-renewal | authn,authz
# covers: billing-service | POST /api/v1/internal/subscription/{user_id}/end | authn,authz
@pytest.mark.parametrize("action", ACTIONS)
def test_only_auth_service_may_call(api, action):
    url = f"{BASE}/{USER}/{action}"
    assert api.post(url).status_code == 401
    user_token = bearer(type="access", aud="wildframe-api", av=0)
    assert api.post(url, headers=user_token).status_code == 401
    assert api.post(url, headers=bearer(user=uuid.uuid4())).status_code == 403
    assert api.post(url, headers=bearer(sub=str(USER))).status_code == 403
    api.service.stop_renewal.assert_not_awaited()
    api.service.end_subscriptions.assert_not_awaited()


# covers: billing-service | POST /api/v1/internal/subscription/{user_id}/cancel-renewal | contract,fuzz,ratelimit
# covers: billing-service | POST /api/v1/internal/subscription/{user_id}/end | contract,fuzz,ratelimit
@pytest.mark.parametrize(
    "action, method", [("cancel-renewal", "stop_renewal"), ("end", "end_subscriptions")]
)
def test_answers_and_error_shapes(api, action, method):
    url = f"{BASE}/{USER}/{action}"
    assert api.post(url, headers=bearer(), content=b"\xff junk").status_code == 204
    getattr(api.service, method).assert_awaited_once_with(USER)
    assert api.post(f"{BASE}/not-a-uuid/{action}", headers=bearer()).status_code == 422
    getattr(api.service, method).side_effect = CancellationFailed("stripe said no: sub_secret")
    failed = api.post(url, headers=bearer())
    assert failed.status_code == 502 and "sub_secret" not in failed.text
