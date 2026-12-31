"""Ask creators-service whether the caller is a contracted creator.

The caller's own access token is forwarded, so there is no service credential.
The answer is never cached: suspending or ending a creator stops new uploads at
once. No answer means no upload.
"""

import logging

import httpx

from app.core.settings import settings

logger = logging.getLogger(__name__)


class CreatorAccessUnavailableError(Exception):
    """creators-service gave no usable answer."""


async def fetch_creator_access(authorization: str) -> bool:
    """Return True only when creators-service explicitly says the caller is allowed to upload.

    The caller's own token is sent along. Any error (network, bad status, odd answer) raises
    CreatorAccessUnavailableError, so an unknown answer never allows an upload."""
    try:
        async with httpx.AsyncClient(
            base_url=settings.CREATORS_SERVICE_URL,
            timeout=settings.CREATORS_SERVICE_TIMEOUT_SECONDS,
        ) as client:
            response = await client.get(
                "/api/v1/creators/me/access", headers={"Authorization": authorization}
            )
        response.raise_for_status()
        return response.json()["allowed"] is True
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("creator access check failed: %s", type(exc).__name__)
        raise CreatorAccessUnavailableError from exc
