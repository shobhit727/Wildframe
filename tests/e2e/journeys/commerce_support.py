"""Shared helpers for the commerce / creators / uploads / media / moderation / admin journeys.

Targets that the shared host stack cannot serve yet are configured by environment, so the same tests run
against (a) a stack built from the PRs that are still open (#1226 billing env, #1230 billing schema, #1231 stand-ins;
see scripts/e2e/private-instances.sh) and (b) the compose ``e2e`` overlay once they merge.

| variable | default | what |
|---|---|---|
| E2E_BILLING_URL | http://127.10.0.9:8000 | billing-service, called DIRECTLY (the Stripe webhook is not a gateway route: the gateway wants a JWT) |
| E2E_STRIPE_WEBHOOK_SECRET | whsec_default_change_me | the billing instance's STRIPE_WEBHOOK_SECRET |
| E2E_UPLOADS_URL | http://127.10.0.15:8000 | uploads-service, direct (its presigned URLs point at the S3 endpoint, not at the gateway) |
| E2E_S3_ENDPOINT / E2E_S3_BUCKET / E2E_S3_ACCESS_KEY / E2E_S3_SECRET_KEY | http://127.0.0.1:9000, wildframe-uploads, wildframe-e2e, wildframe-e2e-secret | the MinIO the uploads instance writes to |
| E2E_MEDIA_FFMPEG_URL | http://127.10.0.51:8000 | a media-pipeline started with MEDIA_PIPELINE_ADAPTERS=ffmpeg |
| E2E_CREATORS_URL | (unset: via the gateway) | point the creators journeys straight at a creators-service (used to prove the tests can fail) |
| E2E_MEDIA_URL | (unset: via the gateway) | point the stub-adapter media journeys straight at a media-pipeline (used to prove they can fail) |
| E2E_ADMIN_URL | (unset: via the gateway) | point the admin moderate calls straight at an admin-service (used to prove the tests can fail) |
| E2E_JWT_PRIVATE_KEY_FILE | <repo>/.e2e-stack/jwt_private.pem | auth-service's signing key; ONLY used by the step-up replay test to mint a token with a short expiry |
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from wfe2e import SETTINGS, new_user

AUTH = "/auth/api/v1/auth"
ADMIN_EMAIL = "demo@wildframe.com"  # in ADMIN_EMAILS of the stack's auth-service (see compose / host stack env)
ADMIN_PASSWORD = "SecurePass123!"

BILLING_URL = os.environ.get("E2E_BILLING_URL", "http://127.10.0.9:8000").rstrip("/")
WEBHOOK_SECRET = os.environ.get("E2E_STRIPE_WEBHOOK_SECRET", "whsec_default_change_me")
UPLOADS_URL = os.environ.get("E2E_UPLOADS_URL", "http://127.10.0.15:8000").rstrip("/")
MEDIA_FFMPEG_URL = os.environ.get("E2E_MEDIA_FFMPEG_URL", "http://127.10.0.51:8000").rstrip("/")
S3_ENDPOINT = os.environ.get("E2E_S3_ENDPOINT", "http://127.0.0.1:9000")
S3_BUCKET = os.environ.get("E2E_S3_BUCKET", "wildframe-uploads")
S3_ACCESS_KEY = os.environ.get("E2E_S3_ACCESS_KEY", "wildframe-e2e")
S3_SECRET_KEY = os.environ.get("E2E_S3_SECRET_KEY", "wildframe-e2e-secret")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@dataclass(frozen=True)
class Account:
    email: str
    password: str
    user_id: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return bearer(self.token)


def register(client: httpx.Client, tag: str = "u") -> Account:
    """Register a fresh user through the gateway and return its id and access token."""
    user = new_user(tag)
    r = client.post(f"{AUTH}/register", json=user.register_payload())
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    me = client.get(f"{AUTH}/me", headers=bearer(token))
    assert me.status_code == 200, me.text
    return Account(user.email, user.password, me.json()["id"], token)


def admin_account(client: httpx.Client) -> Account:
    """Log in as the stack's admin (registering the account first if this is a fresh database)."""
    client.post(
        f"{AUTH}/register",
        json={
            "email": ADMIN_EMAIL,
            "password": ADMIN_PASSWORD,
            "first_name": "Demo",
            "last_name": "Admin",
        },
    )  # 409 when it exists
    r = client.post(f"{AUTH}/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    token = r.json()["access_token"]
    me = client.get(f"{AUTH}/me", headers=bearer(token)).json()
    return Account(ADMIN_EMAIL, ADMIN_PASSWORD, me["id"], token)


def step_up_token(client: httpx.Client, admin: Account) -> str:
    r = client.post(f"{AUTH}/step-up", json={"password": admin.password}, headers=admin.headers)
    assert r.status_code == 200, f"step-up failed: {r.status_code} {r.text}"
    return r.json()["step_up_token"]


def create_content(client: httpx.Client, admin: Account, **overrides: Any) -> dict[str, Any]:
    """A draft title created by the admin through the content API (unique slug)."""
    slug = f"e2e-{uuid.uuid4().hex[:12]}"
    body = {
        "title": f"E2E {slug}",
        "slug": slug,
        "description": "e2e title",
        "content_type": "movie",
        "duration_minutes": 5,
        "genre_ids": [],
    }
    body.update(overrides)
    r = client.post("/content/api/v1/content", json=body, headers=admin.headers)
    assert r.status_code == 201, r.text
    return r.json()


# ----------------------------------------------------------------------------------------- Stripe webhooks
def stripe_event(
    event_type: str, obj: dict[str, Any], event_id: str | None = None
) -> dict[str, Any]:
    return {
        "id": event_id or f"evt_e2e_{uuid.uuid4().hex}",
        "object": "event",
        "api_version": "2024-06-20",
        "created": int(time.time()),
        "livemode": False,
        "type": event_type,
        "data": {"object": obj},
        "pending_webhooks": 1,
        "request": {"id": None, "idempotency_key": None},
    }


def sign(body: bytes, secret: str = WEBHOOK_SECRET, timestamp: int | None = None) -> str:
    """A genuine Stripe-Signature header (``t=...,v1=HMAC_SHA256(secret, "t.body")``)."""
    ts = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def deliver(
    client: httpx.Client, event: dict[str, Any], *, secret: str = WEBHOOK_SECRET
) -> httpx.Response:
    body = json.dumps(event, separators=(",", ":")).encode()
    return client.post(
        "/api/v1/billing/webhooks/stripe",
        content=body,
        headers={"Stripe-Signature": sign(body, secret), "Content-Type": "application/json"},
    )


def billing_client() -> httpx.Client:
    return httpx.Client(base_url=BILLING_URL, timeout=SETTINGS.request_timeout)


def jwt_private_key() -> str:
    path = Path(
        os.environ.get(
            "E2E_JWT_PRIVATE_KEY_FILE",
            str(SETTINGS.log_dir).rsplit("/logs", 1)[0] + "/jwt_private.pem",
        )
    )
    assert path.is_file(), (
        f"{path} not found: set E2E_JWT_PRIVATE_KEY_FILE to auth-service's JWT_PRIVATE_KEY file "
        "(the host stack writes it to <state dir>/jwt_private.pem)"
    )
    return path.read_text()


def creators_api(client: httpx.Client):
    """(http client, path prefix) for the creators API: the gateway by default, E2E_CREATORS_URL when set."""
    direct = os.environ.get("E2E_CREATORS_URL", "").rstrip("/")
    if direct:
        return httpx.Client(base_url=direct, timeout=SETTINGS.request_timeout), "/api/v1/creators"
    return client, "/creators/api/v1/creators"


def media_api(client: httpx.Client):
    """(http client, path prefix) for media-pipeline: the gateway by default, E2E_MEDIA_URL when set."""
    direct = os.environ.get("E2E_MEDIA_URL", "").rstrip("/")
    if direct:
        return httpx.Client(base_url=direct, timeout=SETTINGS.request_timeout), "/api/v1/pipeline"
    return client, "/media/api/v1/pipeline"


def admin_api(client: httpx.Client):
    """(http client, path prefix) for admin-service: the gateway by default, E2E_ADMIN_URL when set."""
    direct = os.environ.get("E2E_ADMIN_URL", "").rstrip("/")
    if direct:
        return httpx.Client(base_url=direct, timeout=SETTINGS.request_timeout), "/api/v1/admin"
    return client, "/admin/api/v1/admin"
