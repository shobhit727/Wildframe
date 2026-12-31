"""Drop search hits that no licence covers in the viewer's country.

The index does not hold licences: they start and end without any event, so
content-service is asked each time.
"""

import httpx

from app.core.settings import settings

# Replaced by tests.
_transport: httpx.AsyncBaseTransport | None = None


async def licensed_only(results: list[dict], country: str | None) -> list[dict]:
    """Raise ``httpx.HTTPError`` rather than return anything unchecked."""
    if not settings.TITLE_LICENCE_ENFORCEMENT or not results:
        return results
    # Missing or malformed is "": content-service then allows worldwide licences only.
    code = (
        country
        if country and len(country) == 2 and country.isalpha()  # noqa: PLR2004 - alpha-2 code
        else ""
    )
    async with httpx.AsyncClient(timeout=3.0, transport=_transport) as client:
        response = await client.get(
            f"{settings.CONTENT_SERVICE_URL}/api/v1/availability",
            params={"country": code, "content_id": [r["id"] for r in results]},
        )
        response.raise_for_status()
    available = set(response.json()["available"])
    return [r for r in results if r["id"] in available]
