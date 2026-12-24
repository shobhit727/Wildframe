"""May this account play this title now?

``may_play`` is the one place that answers it. Country, maturity-rating and
profile rules belong here too.

Access rule: a premium title needs a live plan or a purchase; a title with a
price and no premium flag needs a purchase; anything else is free to any
signed-in account.

Failure: closed. An allow is reused for ``ENTITLEMENT_CACHE_SECONDS``; only
when content-service or billing cannot be asked, an allow already given is
honoured for up to ``ENTITLEMENT_GRACE_SECONDS``. Refusals are never cached.
The cache is per process.
"""

import logging
import time
from dataclasses import dataclass
from uuid import UUID

import httpx
from fastapi import HTTPException

from app.core.settings import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str  # "ok", "payment_required", "not_available" or "unavailable"


class _Unreachable(Exception):
    pass


_MAX_CACHED = 10_000
_allowed_at: dict[tuple[UUID, UUID | None, UUID | None], float] = {}
_transport: httpx.AsyncBaseTransport | None = None  # replaced in tests
_now = time.monotonic


def clear_cache() -> None:
    _allowed_at.clear()


async def _get(url: str, token: str, params: dict[str, str]) -> dict | None:
    """The JSON answer, None for 404, ``_Unreachable`` for anything else."""
    if not token:
        logger.error("no internal key configured for %s: refusing playback", url)
        raise _Unreachable
    try:
        async with httpx.AsyncClient(timeout=3.0, transport=_transport) as client:
            response = await client.get(url, params=params, headers={"X-Internal-Token": token})
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return dict(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("entitlement lookup at %s failed: %s", url, type(exc).__name__)
        raise _Unreachable from exc


async def _decide(user_id: UUID, content_id: UUID | None, episode_id: UUID | None) -> Decision:
    ids = {"content_id": content_id, "episode_id": episode_id}
    terms = await _get(
        f"{settings.CONTENT_SERVICE_URL}/api/v1/internal/access-terms",
        settings.CONTENT_INTERNAL_TOKEN,
        {name: str(value) for name, value in ids.items() if value},
    )
    if terms is None:
        return Decision(False, "not_available")
    premium, priced = terms["is_premium"], bool(terms["price_usd"])
    if not premium and not priced:
        return Decision(True, "ok")
    rights = await _get(
        f"{settings.BILLING_SERVICE_URL}/api/v1/internal/entitlements/{user_id}",
        settings.BILLING_INTERNAL_TOKEN,
        {"content_id": terms["content_id"]},
    )
    if rights is None:
        raise _Unreachable
    if rights["purchased"] or (premium and rights["subscribed"]):
        return Decision(True, "ok")
    return Decision(False, "payment_required")


async def may_play(user_id: UUID, content_id: UUID | None, episode_id: UUID | None) -> Decision:
    key = (user_id, content_id, episode_id)
    given = _allowed_at.get(key)
    age = None if given is None else _now() - given
    if age is not None and age < settings.ENTITLEMENT_CACHE_SECONDS:
        return Decision(True, "ok")
    try:
        decision = await _decide(user_id, content_id, episode_id)
    except _Unreachable:
        if age is not None and age < settings.ENTITLEMENT_GRACE_SECONDS:
            return Decision(True, "ok")
        return Decision(False, "unavailable")
    _allowed_at.pop(key, None)
    if decision.allowed:
        if len(_allowed_at) >= _MAX_CACHED:
            _allowed_at.pop(next(iter(_allowed_at)))  # the oldest allow
        _allowed_at[key] = _now()
    return decision


_REFUSALS = {
    "payment_required": (402, "A plan or a purchase is needed to watch this title"),
    "not_available": (404, "Content not available"),
    "unavailable": (503, "Access cannot be checked right now"),
}


async def require_play(user_id: UUID, content_id: UUID | None, episode_id: UUID | None) -> None:
    decision = await may_play(user_id, content_id, episode_id)
    if not decision.allowed:
        status, detail = _REFUSALS[decision.reason]
        raise HTTPException(status_code=status, detail=detail)
