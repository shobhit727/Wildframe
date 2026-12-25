"""Whether the signed-in account has a paid plan. billing-service owns the answer."""

import logging
from uuid import UUID

import httpx
from fastapi import HTTPException, status

from app.core.settings import settings

logger = logging.getLogger(__name__)


async def has_paid_plan(user_id: UUID, authorization: str) -> bool:
    """Ask with the caller's own token. No answer is a refusal (503), never a yes."""
    url = f"{settings.BILLING_SERVICE_URL}/api/v1/billing/subscription/{user_id}"
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(url, headers={"Authorization": authorization})
        if response.status_code == status.HTTP_404_NOT_FOUND:
            return False
        response.raise_for_status()
        plan = response.json()
        return plan["is_active"] is True and plan["tier"] == "svod"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("plan check failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The plan cannot be checked right now",
            headers={"Retry-After": "5"},
        ) from exc
