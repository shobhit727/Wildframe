"""May a title be sold to a buyer in this country?"""

from uuid import UUID

# Imported by name: tests replace the httpx.AsyncClient attribute for auth calls.
from httpx import AsyncBaseTransport, AsyncClient, HTTPError

from app.core.settings import settings

# Replaced by tests.
_transport: AsyncBaseTransport | None = None


class LicenceUnavailable(Exception):  # noqa: N818 - name used by callers
    """content-service gave no usable answer, so nothing may be sold."""


async def may_sell(content_id: UUID, country: str | None) -> bool:
    """``country`` is the X-Viewer-Country header, which only the API gateway sets."""
    if not settings.TITLE_LICENCE_ENFORCEMENT:
        return True
    # Unknown is refused here: content-service would still allow GLOBAL titles.
    if not (
        country
        and len(country) == 2  # noqa: PLR2004 - alpha-2 code
        and country.isascii()
        and country.isalpha()
    ):
        return False
    try:
        async with AsyncClient(timeout=3.0, transport=_transport) as client:
            response = await client.get(
                f"http://content-service:8000/api/v1/content/{content_id}/availability",
                params={"country": country},
            )
            response.raise_for_status()
        return response.json()["available"] is True
    except (HTTPError, KeyError, TypeError, ValueError) as exc:
        raise LicenceUnavailable from exc
