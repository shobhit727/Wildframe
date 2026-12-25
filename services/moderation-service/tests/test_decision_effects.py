"""A removal hides the title; an automatic suspension stops the creator."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.moderation_routes import get_current_admin_id, get_moderation_service
from app.core import enforcement
from app.core.settings import settings
from app.main import app
from app.models import DecisionType, FlagReason, FlagStatus
from app.services import ModerationService

REAL_CLIENT = httpx.AsyncClient


def _service(active_strikes: int):
    flag = MagicMock()
    flag.id = uuid4()
    flag.content_id = uuid4()
    flag.content_creator_id = uuid4()
    flag.flag_reason = FlagReason.INAPPROPRIATE
    flag.status = FlagStatus.PENDING
    flags, decisions, strikes = AsyncMock(), AsyncMock(), AsyncMock()
    flags.get_for_update.return_value = flag
    strikes.count_active_for_update.return_value = active_strikes
    return ModerationService(flags, decisions, strikes, publisher=AsyncMock()), flag, flags


def _other_services(monkeypatch, status=200):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.headers["Authorization"]))
        return httpx.Response(status, json={})

    monkeypatch.setattr(
        enforcement.httpx,
        "AsyncClient",
        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
    )
    return calls


async def _decide(service, flag, decision):
    return await service.make_decision(
        flag_id=flag.id,
        decision=decision,
        moderator_id=uuid4(),
        enforcer=enforcement.HttpEnforcer("Bearer admin"),
    )


async def test_rejection_hides_the_title(monkeypatch):
    calls = _other_services(monkeypatch)
    service, flag, flags = _service(active_strikes=1)

    await _decide(service, flag, DecisionType.REJECT)

    assert calls == [("POST", f"/api/v1/content/{flag.content_id}/publish", "Bearer admin")]
    payload = flags.enqueue_event.await_args.kwargs["payload"]
    assert (payload["title_hidden"], payload["creator_suspended"]) == (True, False)


@pytest.mark.parametrize("decision", [DecisionType.APPROVE, DecisionType.ESCALATE])
async def test_other_decisions_leave_the_title(monkeypatch, decision):
    calls = _other_services(monkeypatch)
    service, flag, _ = _service(active_strikes=1)

    await _decide(service, flag, decision)

    assert calls == []


async def test_suspension_threshold_stops_the_creator(monkeypatch):
    calls = _other_services(monkeypatch)
    service, flag, flags = _service(active_strikes=settings.STRIKES_BEFORE_SUSPENSION)

    await _decide(service, flag, DecisionType.REJECT)

    assert calls[1][1] == (f"/api/v1/admin/creators/invitations/{flag.content_creator_id}/suspend")
    assert flags.enqueue_event.await_args.kwargs["payload"]["creator_suspended"] is True


async def test_missing_title_or_creator_does_not_block_the_decision(monkeypatch):
    _other_services(monkeypatch, status=404)
    service, flag, flags = _service(active_strikes=settings.STRIKES_BEFORE_SUSPENSION)

    await _decide(service, flag, DecisionType.REJECT)

    flags.session.commit.assert_awaited()
    payload = flags.enqueue_event.await_args.kwargs["payload"]
    assert (payload["title_hidden"], payload["creator_suspended"]) == (False, False)


@pytest.mark.parametrize("status", [403, 500])
async def test_failed_effect_records_no_decision(monkeypatch, status):
    _other_services(monkeypatch, status=status)
    service, flag, flags = _service(active_strikes=1)

    with pytest.raises(enforcement.EnforcementError):
        await _decide(service, flag, DecisionType.REJECT)

    flags.session.rollback.assert_awaited()
    flags.session.commit.assert_not_awaited()


def test_decision_route_reports_a_failed_effect():
    service = MagicMock()
    service.make_decision = AsyncMock(side_effect=enforcement.EnforcementError("content"))
    app.dependency_overrides[get_moderation_service] = lambda: service
    app.dependency_overrides[get_current_admin_id] = lambda: str(uuid4())
    try:
        response = TestClient(app, base_url="http://localhost").post(
            "/api/v1/moderation/decisions",
            json={"flag_id": str(uuid4()), "decision": "reject"},
            headers={"Authorization": "Bearer admin"},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 502
    enforcer = service.make_decision.await_args.kwargs["enforcer"]
    assert enforcer.authorization == "Bearer admin"
