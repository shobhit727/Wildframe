"""May a title be played in the viewer's country now?

Call ``check_title_licence`` before starting or resuming playback, serving a
manifest and signing a URL:

    decision = await check_title_licence(content_id, request.headers.get("x-viewer-country"))
    if not decision.allowed:
        ...refuse
    ttl = decision.url_ttl(requested_ttl)  # refuse if 0

The country is the ``X-Viewer-Country`` header, which only the API gateway sets.
content-service holds the licences and the enforcement switch.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import httpx
from fastapi import HTTPException, status

from app.core.settings import settings

# Replaced by tests.
_transport: httpx.AsyncBaseTransport | None = None


@dataclass(frozen=True)
class LicenceDecision:
    """The answer to 'may this title play here now': allowed or not, and when the licensed period
    ends (None means no end)."""

    allowed: bool
    # When the licensed period ends; None if nothing limits it.
    ends_at: datetime | None = None

    def url_ttl(self, requested_seconds: int, now: datetime | None = None) -> int:
        """The longest a URL signed now may live, in seconds; 0 means do not sign."""
        if not self.allowed:
            return 0
        if self.ends_at is None:
            return requested_seconds
        remaining = int((self.ends_at - (now or datetime.now(UTC))).total_seconds())
        return max(0, min(requested_seconds, remaining))


async def check_title_licence(content_id: UUID, country: str | None) -> LicenceDecision:
    """Ask content-service. Raises 503 if it cannot answer: never assume yes."""
    params = {"country": country} if country and len(country) == 2 else {}
    try:
        async with httpx.AsyncClient(timeout=3.0, transport=_transport) as client:
            response = await client.get(
                f"{settings.CONTENT_SERVICE_URL}/api/v1/content/{content_id}/availability",
                params=params,
            )
            response.raise_for_status()
        body = response.json()
        ends = body["available_until"]
        return LicenceDecision(
            allowed=body["available"] is True,
            ends_at=datetime.fromisoformat(ends) if ends else None,
        )
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Catalog unavailable"
        ) from exc
