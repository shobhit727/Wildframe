"""Service-to-service messages: token required, outside e-mail is not stored."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.notification_routes import get_notif_service
from app.channels import ChannelUnavailable
from app.core.settings import settings
from app.main import app
from app.services import NotificationService

TOKEN = "internal-token-for-tests-only-0123456789"
EMAIL = {
    "channel": "email",
    "email_address": "reporter@example.com",
    "title": "Receipt",
    "message": "We have it",
    "event_id": str(uuid4()),
}


async def _post(body, token=TOKEN, quota=True):
    service = AsyncMock()
    service.reserve_email = MagicMock(return_value=quota)
    service.send_required_in_app.return_value = {"status": "sent"}
    app.dependency_overrides[get_notif_service] = lambda: service
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
            response = await http.post(
                "/api/v1/internal/messages",
                json=body,
                headers={"X-Internal-Token": token} if token else {},
            )
    finally:
        app.dependency_overrides.clear()
    return response, service


@pytest.mark.parametrize(("configured", "sent", "status"), [("", TOKEN, 503), (TOKEN, "no", 401)])
async def test_refused_without_the_token(monkeypatch, configured, sent, status):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", configured)
    with patch("app.api.internal_routes.EmailChannel.deliver") as deliver:
        response, _ = await _post(EMAIL, sent)
    assert response.status_code == status
    deliver.assert_not_called()


async def test_email_goes_out_and_is_not_stored(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", TOKEN)
    with patch("app.api.internal_routes.EmailChannel.deliver") as deliver:
        response, service = await _post(EMAIL)
    assert response.status_code == 200
    assert deliver.call_args.kwargs["recipient"] == "reporter@example.com"
    service.send_required_in_app.assert_not_called()


async def test_email_that_cannot_be_sent_is_an_error(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", TOKEN)
    with patch(
        "app.api.internal_routes.EmailChannel.deliver", side_effect=ChannelUnavailable("no smtp")
    ):
        response, _ = await _post(EMAIL)
    assert response.status_code == 503


async def test_email_respects_the_quota(monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_API_TOKEN", TOKEN)
    with patch("app.api.internal_routes.EmailChannel.deliver") as deliver:
        response, _ = await _post(EMAIL, quota=False)
    assert response.status_code == 503
    deliver.assert_not_called()


async def test_in_app_notice_ignores_preferences():
    repo = AsyncMock()
    repo.create.return_value = (MagicMock(), True)
    await NotificationService(repo).send_required_in_app(uuid4(), "t", "m", uuid4())
    repo.create.assert_awaited_once()
    repo.get_preference.assert_not_called()
