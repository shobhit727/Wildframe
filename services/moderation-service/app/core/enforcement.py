"""Carry a moderation decision to the services that own titles and creators.

Both calls forward the moderator's own admin token and are idempotent, so a
decision that failed half way is simply made again.
"""

import logging
from uuid import UUID

import httpx

from app.core.settings import settings

logger = logging.getLogger(__name__)


class EnforcementError(Exception):
    """A decision could not be applied; nothing about it may be recorded."""


class HttpEnforcer:
    """Sends a decision to content-service and creators-service with the moderator's token."""

    def __init__(self, authorization: str) -> None:
        self.authorization = authorization

    async def hide_title(self, content_id: UUID) -> bool:
        """Archive the title (hidden from users, nothing deleted)."""
        return await self._post(
            settings.CONTENT_SERVICE_URL,
            f"/api/v1/content/{content_id}/publish",
            {"status": "archived"},
        )

    async def suspend_creator(self, user_id: UUID, reason: str) -> bool:
        """Stop the creator's new uploads; creators-service audits it."""
        return await self._post(
            settings.CREATORS_SERVICE_URL,
            f"/api/v1/admin/creators/invitations/{user_id}/suspend",
            {"reason": reason},
        )

    async def _post(self, base_url: str, path: str, body: dict) -> bool:
        """True when applied, False when there is nothing there to act on."""
        try:
            async with httpx.AsyncClient(
                base_url=base_url, timeout=settings.CONTENT_SERVICE_TIMEOUT_SECONDS
            ) as client:
                response = await client.post(
                    path, json=body, headers={"Authorization": self.authorization}
                )
            if response.status_code == 404:
                logger.warning("moderation effect had no target: %s", path)
                return False
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("moderation effect failed: %s %s", path, type(exc).__name__)
            raise EnforcementError("the decision could not be applied; try again") from exc
        return True
