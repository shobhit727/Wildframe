"""The export route's token check against auth-service."""

import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from wildframe_compliance import erasure

USER = uuid.uuid4()


@pytest.mark.parametrize(
    "auth_answer, expected",
    [(200, 200), (401, 401), (None, 503)],
    ids=["signed in", "rejected", "auth down"],
)
def test_the_token_is_checked_with_auth_service(monkeypatch, auth_answer, expected):
    seen = []

    def auth_service(request):
        seen.append((str(request.url), request.headers["authorization"]))
        if auth_answer is None:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(auth_answer, json={"id": str(USER)})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(auth_service), **kw),
    )

    async def export(session, privacy, user_id):
        return {"for": str(user_id)}

    @asynccontextmanager
    async def session_scope():
        yield None

    monkeypatch.setattr(erasure, "export", export)
    app = FastAPI()
    erasure.attach_privacy(app, erasure.PrivacyMap(service="x", rules=()), session_scope)
    response = TestClient(app).get(erasure.EXPORT_PATH, headers={"Authorization": "Bearer t"})
    assert response.status_code == expected
    assert seen == [("http://auth-service:8000/api/v1/auth/me", "Bearer t")]
    if expected == 200:
        assert response.json()["data"] == {"for": str(USER)}
