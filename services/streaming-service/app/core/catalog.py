"""Catalog visibility check against content-service.

Content an admin removed is archived in content-service, which then answers 404
for it. Streaming must not start or serve playback for such content, even for a
session or manifest created before the removal.
"""

from uuid import UUID

import httpx
from fastapi import HTTPException, status

from app.core.settings import settings


async def ensure_content_available(content_id: UUID | None, episode_id: UUID | None = None) -> None:
    """Raise 404 when the title or episode was removed; 503 if content-service is unreachable."""
    url = f"{settings.CONTENT_SERVICE_URL}/api/v1/content/{content_id}"
    params = {}
    if episode_id is not None:
        url = f"{settings.CONTENT_SERVICE_URL}/api/v1/episodes/{episode_id}/playable"
        if content_id is not None:
            params["content_id"] = str(content_id)
    try:
        # "Was it removed?", whatever the viewer's country; licences are a separate check.
        async with httpx.AsyncClient(timeout=3.0, headers={"X-Viewer-Country": "*"}) as client:
            resp = await client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Catalog unavailable",
        ) from exc
    if resp.status_code == 404:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not available")
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Catalog unavailable"
        )
