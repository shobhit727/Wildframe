"""An unreachable revocation list is not a sign-out."""

import uuid

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import routes
from app.main import create_app


def test_the_manifest_answers_503_when_the_token_cannot_be_checked(monkeypatch):
    async def unavailable(token):
        raise HTTPException(status_code=503, detail="Token verification is unavailable")

    monkeypatch.setattr(routes, "_decode_token", unavailable)

    response = TestClient(create_app()).get(
        f"/api/v1/episodes/{uuid.uuid4()}/manifest",
        headers={"Authorization": "Bearer some.valid.token"},
    )

    assert response.status_code == 503
