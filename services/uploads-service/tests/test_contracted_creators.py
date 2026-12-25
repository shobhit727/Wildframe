"""Upload sessions open only for contracted creators, as creators-service reports."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.uploads_routes import get_current_user_id, get_upload_service
from app.core import creator_access
from app.main import app

REAL_FETCH = creator_access.fetch_creator_access
AUTH = {"Authorization": "Bearer t"}


@pytest.fixture
def upload():
    me = uuid4()
    session = MagicMock()
    session.id = uuid4()
    session.creator_id = me
    session.filename = "film.mp4"
    session.mime = "video/mp4"
    session.size_bytes = 1024
    session.status.value = "initiated"
    session.storage_key = None
    session.checksum_sha256 = None
    session.chunk_size = 1024
    session.total_chunks = 1
    session.uploaded_chunks = 0
    session.expires_at = datetime.now(UTC)
    service = MagicMock()
    service.create_session = AsyncMock(return_value=(session, []))
    service.complete_session = AsyncMock(return_value=session)
    service.repo.get = AsyncMock(return_value=session)
    app.dependency_overrides.clear()
    app.dependency_overrides[get_upload_service] = lambda: service
    app.dependency_overrides[get_current_user_id] = lambda: me
    client = TestClient(app, base_url="http://localhost")
    body = {"creator_id": str(me), "filename": "film.mp4", "mime": "video/mp4", "size_bytes": 1024}
    yield client, service, body, session
    app.dependency_overrides.clear()


def _answer(monkeypatch, handler):
    """Run the real client against a stubbed creators-service."""
    monkeypatch.setattr(creator_access, "fetch_creator_access", REAL_FETCH)
    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        creator_access.httpx,
        "AsyncClient",
        lambda **kw: client_class(transport=httpx.MockTransport(handler), **kw),
    )


def test_contracted_creator_opens_a_session(upload, monkeypatch):
    client, service, body, _ = upload
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers["Authorization"]))
        return httpx.Response(200, json={"allowed": True, "status": "active"})

    _answer(monkeypatch, handler)

    assert client.post("/api/v1/uploads/sessions", json=body, headers=AUTH).status_code == 200
    assert seen == [("/api/v1/creators/me/access", "Bearer t")]


@pytest.mark.parametrize("status", ["not_invited", "suspended", "ended"])
def test_account_without_an_active_contract_is_refused(upload, monkeypatch, status):
    client, service, body, session = upload
    _answer(monkeypatch, lambda r: httpx.Response(200, json={"allowed": False, "status": status}))

    created = client.post("/api/v1/uploads/sessions", json=body, headers=AUTH)
    completed = client.post(f"/api/v1/uploads/sessions/{session.id}/complete", headers=AUTH)

    assert (created.status_code, completed.status_code) == (403, 403)
    service.create_session.assert_not_awaited()
    service.complete_session.assert_not_awaited()


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(500), httpx.Response(200, content=b"oops"), httpx.ConnectError("down")],
)
def test_unanswered_contract_check_opens_nothing(upload, monkeypatch, answer):
    client, service, body, _ = upload

    def handler(request):
        if isinstance(answer, Exception):
            raise answer
        return answer

    _answer(monkeypatch, handler)

    assert client.post("/api/v1/uploads/sessions", json=body, headers=AUTH).status_code == 503
    service.create_session.assert_not_awaited()
