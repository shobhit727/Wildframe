"""The sign-in between services, and the export route behind it."""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from wildframe_auth import verifier
from wildframe_compliance import erasure

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
USER = uuid.uuid4()


def token(**changes):
    now = datetime.now(UTC)
    claims = {
        "sub": "auth-service",
        "user_id": str(USER),
        "type": "internal",
        "aud": "wildframe-internal",
        "iss": "wildframe-auth",
        "iat": now,
        "exp": now + timedelta(seconds=60),
    } | changes
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def client(monkeypatch):
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)

    async def keys(*_, **__):
        return {"keys": [jwk | {"kid": "k1", "alg": "RS256"}]}

    async def export(session, privacy, user_id):
        return {"for": str(user_id)}

    @asynccontextmanager
    async def session_scope():
        yield None

    monkeypatch.setattr(verifier, "_jwks_or_unavailable", keys)
    monkeypatch.setattr(erasure, "export", export)
    monkeypatch.setenv("ACCOUNT_DATA_ROUTES_ENABLED", "true")
    app = FastAPI()
    erasure.attach_privacy(
        app, erasure.PrivacyMap(service="x", rules=()), session_scope, "j", "wildframe-auth"
    )
    return TestClient(app)


def get(client, bearer, user=USER):
    return client.get(
        f"{erasure.EXPORT_PATH}/{user}", headers={"Authorization": f"Bearer {bearer}"}
    )


def test_auth_service_reads_the_named_user(client):
    response = get(client, token())
    assert response.status_code == 200 and response.json()["data"] == {"for": str(USER)}


@pytest.mark.parametrize(
    "bearer, expected",
    [
        (token(type="access", aud="wildframe-api", av=0), 401),  # a user's own token
        (token(exp=datetime.now(UTC) - timedelta(minutes=5)), 401),
        (token(sub=str(USER)), 403),
        (token(user_id=str(uuid.uuid4())), 403),
    ],
    ids=["user token", "expired", "not auth-service", "other user"],
)
def test_anything_else_is_refused(client, bearer, expected):
    assert get(client, bearer).status_code == expected


def test_off_means_not_found(client, monkeypatch):
    monkeypatch.setenv("ACCOUNT_DATA_ROUTES_ENABLED", "false")
    assert get(client, token()).status_code == 404
