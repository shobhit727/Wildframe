"""May this account play this title now?

``may_play`` is the one place that answers it. Country, maturity-rating and
profile rules belong here too.

Access rule: a title needs a live plan or a purchase; one with a price and no
premium flag needs a purchase. With ``FREE_PLAN_ENABLED`` on, a title that is
neither premium nor priced is free to any signed-in account. The title must
also be licensed for the viewer's country (``app.core.licence``).

Failure: closed. An allow is reused for ``ENTITLEMENT_CACHE_SECONDS``; only
when content-service or billing cannot be asked, an allow already given is
honoured for up to ``ENTITLEMENT_GRACE_SECONDS``. Refusals are never cached.
The licence answer is never cached. The cache is per process.
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import httpx
from fastapi import HTTPException

from app.core.licence import check_title_licence
from app.core.settings import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    # "ok", "payment_required", "not_available", "not_licensed_here" or "unavailable"
    reason: str
    # When the licence in the viewer's country ends; nothing signed may outlive it.
    ends_at: datetime | None = None
    # The approved media of the film or episode; None when it has none.
    job_id: UUID | None = None


class _Unreachable(Exception):
    pass


_MAX_CACHED = 10_000
# (user, content, episode) -> (when allowed, title content id, job id, card country)
_Key = tuple[UUID, UUID | None, UUID | None]
_allowed_at: dict[_Key, tuple[float, UUID, UUID | None, str | None]] = {}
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


async def _decide(
    user_id: UUID, content_id: UUID | None, episode_id: UUID | None
) -> tuple[Decision, UUID | None, str | None]:
    """The decision (with the media job when allowed), the title's content id and,
    for a viewer who paid, the country of the card."""
    ids = {"content_id": content_id, "episode_id": episode_id}
    terms = await _get(
        f"{settings.CONTENT_SERVICE_URL}/api/v1/internal/access-terms",
        settings.CONTENT_INTERNAL_TOKEN,
        {name: str(value) for name, value in ids.items() if value},
    )
    if terms is None:
        return Decision(False, "not_available"), None, None
    title = UUID(terms["content_id"])
    premium, priced = terms["is_premium"], bool(terms["price_usd"])
    job = UUID(terms["job_id"]) if terms.get("job_id") else None
    if settings.FREE_PLAN_ENABLED and not premium and not priced:
        return Decision(True, "ok", job_id=job), title, None
    rights = await _get(
        f"{settings.BILLING_SERVICE_URL}/api/v1/internal/entitlements/{user_id}",
        settings.BILLING_INTERNAL_TOKEN,
        {"content_id": terms["content_id"]},
    )
    if rights is None:
        raise _Unreachable
    if rights["purchased"] or (rights["subscribed"] and (premium or not priced)):
        return Decision(True, "ok", job_id=job), title, rights.get("card_country")
    return Decision(False, "payment_required"), title, None


async def _entitled(
    user_id: UUID, content_id: UUID | None, episode_id: UUID | None
) -> tuple[Decision, UUID | None, str | None]:
    """Whether the account has paid for this title, cached."""
    key = (user_id, content_id, episode_id)
    given = _allowed_at.get(key)
    age = None if given is None else _now() - given[0]
    if given and age is not None and age < settings.ENTITLEMENT_CACHE_SECONDS:
        return Decision(True, "ok", job_id=given[2]), given[1], given[3]
    try:
        decision, title, card = await _decide(user_id, content_id, episode_id)
    except _Unreachable:
        if given and age is not None and age < settings.ENTITLEMENT_GRACE_SECONDS:
            return Decision(True, "ok", job_id=given[2]), given[1], given[3]
        return Decision(False, "unavailable"), None, None
    _allowed_at.pop(key, None)
    if decision.allowed and title:
        if len(_allowed_at) >= _MAX_CACHED:
            _allowed_at.pop(next(iter(_allowed_at)))  # the oldest allow
        _allowed_at[key] = (_now(), title, decision.job_id, card)
    return decision, title, card


def _served(country: str | None) -> str | None:
    """``country`` if Wildframe is open there. No list (local runs): any country."""
    if not country:
        return None
    codes = {c.strip().upper() for c in settings.ALLOWED_COUNTRIES.split(",") if c.strip()}
    blocked = {c.strip().upper() for c in settings.BLOCKED_COUNTRIES.split(",")}
    if country in blocked or (codes and country not in codes):
        return None
    return country


async def may_play(
    user_id: UUID,
    content_id: UUID | None,
    episode_id: UUID | None,
    country: str | None = None,
) -> Decision:
    decision, title, card_country = await _entitled(user_id, content_id, episode_id)
    if not decision.allowed or title is None:
        return decision
    # ADR-0034: with no country (the viewer's is hidden) a paying viewer watches
    # what is licensed in the payment card's country, else only worldwide titles.
    country = country or _served(card_country)
    try:
        licence = await check_title_licence(title, country)
    except HTTPException:
        return Decision(False, "unavailable")
    if not licence.allowed:
        return Decision(False, "not_licensed_here")
    return Decision(True, "ok", licence.ends_at, decision.job_id)


_REFUSALS = {
    "payment_required": (402, "A plan or a purchase is needed to watch this title"),
    "not_available": (404, "Content not available"),
    "not_licensed_here": (451, "This title is not available in your country"),
    "unavailable": (503, "Access cannot be checked right now"),
}


async def require_play(
    user_id: UUID,
    content_id: UUID | None,
    episode_id: UUID | None,
    country: str | None = None,
) -> Decision:
    decision = await may_play(user_id, content_id, episode_id, country)
    if not decision.allowed:
        status, detail = _REFUSALS[decision.reason]
        raise HTTPException(status_code=status, detail=detail)
    return decision
