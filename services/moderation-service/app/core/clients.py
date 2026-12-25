"""Calls to the internal routes of content-service and notification-service."""

import logging
from uuid import UUID

import httpx

from app.core.enforcement import EnforcementError
from app.core.settings import settings

logger = logging.getLogger(__name__)


async def _call(method: str, url: str, token: str, body: dict | None = None) -> None:
    async with httpx.AsyncClient(timeout=settings.CONTENT_SERVICE_TIMEOUT_SECONDS) as client:
        response = await client.request(method, url, json=body, headers={"X-Internal-Token": token})
    response.raise_for_status()


async def set_hold(content_id: UUID, hold_id: UUID, held: bool) -> None:
    """Hide the title for one notice or order, or release that hold.

    Both directions can be repeated. A title that no longer exists is an error:
    a takedown must never be recorded as applied when it was not.
    """
    url = f"{settings.CONTENT_SERVICE_URL}/api/v1/internal/titles/{content_id}/holds/{hold_id}"
    try:
        await _call("PUT" if held else "DELETE", url, settings.CONTENT_INTERNAL_TOKEN)
    except httpx.HTTPError as exc:
        logger.warning("takedown hold failed: %s %s", url, type(exc).__name__)
        raise EnforcementError("the title could not be updated; try again") from exc


async def send_message(body: dict) -> bool:
    """Hand one message to notification-service. False means try again."""
    url = f"{settings.NOTIFICATION_SERVICE_URL}/api/v1/internal/messages"
    try:
        await _call("POST", url, settings.NOTIFICATION_INTERNAL_TOKEN, body)
    except httpx.HTTPError as exc:
        logger.warning("notice message not sent: %s", type(exc).__name__)
        return False
    return True
