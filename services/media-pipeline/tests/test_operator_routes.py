"""Starting and retrying a job by hand needs an administrator."""

# covers: media-pipeline | POST /api/v1/pipeline/jobs/{job_id}/retry | authn,authz,contract,fuzz,ratelimit

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.media_pipeline_routes as routes
from app.services import PipelineError


@pytest.fixture
def client(monkeypatch):
    claims = {"sub": str(uuid4()), "role": "user", "arv": 0}
    monkeypatch.setattr(routes, "_decode_token", AsyncMock(return_value=claims))
    service = AsyncMock()
    service.retry_job.side_effect = PipelineError("not in a failed state")
    api = FastAPI()
    api.include_router(routes.router)
    api.dependency_overrides[routes.get_pipeline_service] = lambda: service
    return TestClient(api), claims, service


BEARER = {"Authorization": "Bearer t"}


def _paths():
    job = uuid4()
    body = {
        "content_id": str(uuid4()),
        "upload_session_id": str(job),
        "storage_key": f"uploads/{job}/final",
        "idempotency_key": "k",
    }
    return [
        (f"/api/v1/pipeline/jobs/{job}/start", body),
        (f"/api/v1/pipeline/jobs/{job}/retry", {}),
    ]


@pytest.mark.parametrize("path,body", _paths())
def test_anonymous_and_ordinary_users_are_refused(client, path, body):
    http, _, service = client
    assert http.post(path, json=body).status_code == 401
    refused = http.post(path, json=body, headers=BEARER)
    assert refused.status_code == 403 and "detail" in refused.json()
    service.start_job.assert_not_called()
    service.retry_job.assert_not_called()


def test_an_administrator_retrying_a_job_that_has_not_failed_gets_409(client):
    http, claims, _ = client
    claims["role"] = "admin"
    response = http.post(f"/api/v1/pipeline/jobs/{uuid4()}/retry", headers=BEARER)
    assert response.status_code == 409 and "detail" in response.json()


@pytest.mark.parametrize("junk", ["x", "1%20OR%201=1", "0" * 500])
def test_a_junk_job_id_is_rejected(client, junk):
    http, claims, _ = client
    claims["role"] = "admin"
    assert http.post(f"/api/v1/pipeline/jobs/{junk}/retry", headers=BEARER).status_code == 422
