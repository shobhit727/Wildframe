"""What the pipeline tells the rest of the platform about a title's media."""

from __future__ import annotations

from abc import ABC, abstractmethod

import httpx


class UploadTargetRefused(Exception):
    """This creator may not attach media to that title. Retrying cannot help."""


class CatalogUnavailable(Exception):
    """content-service or streaming-service could not be asked. Retry later."""


class Catalog(ABC):
    @abstractmethod
    async def check_target(
        self, content_id: str, episode_id: str | None, creator_id: str
    ) -> None:
        """Raise unless ``creator_id`` may attach media to this title."""

    @abstractmethod
    async def register(
        self,
        *,
        content_id: str,
        episode_id: str | None,
        creator_id: str,
        job_id: str,
        hls_master_key: str,
    ) -> None:
        """Record where the media is, then mark the title ready."""

    @abstractmethod
    async def report_failure(
        self, *, content_id: str, episode_id: str | None, creator_id: str, job_id: str
    ) -> None:
        """Show on the title that processing failed."""


class StubCatalog(Catalog):
    """Development default with the stub adapters: nothing is stored or told."""

    async def check_target(self, content_id, episode_id, creator_id) -> None:
        return None

    async def register(self, **asset) -> None:
        return None

    async def report_failure(self, **asset) -> None:
        return None


class UnconfiguredCatalog(StubCatalog):
    """Real adapters without service tokens: refuse rather than lose media."""

    async def register(self, **asset) -> None:
        raise CatalogUnavailable(
            "CONTENT_INTERNAL_TOKEN and STREAMING_INTERNAL_TOKEN are not configured"
        )


class HttpCatalog(Catalog):
    def __init__(
        self,
        *,
        content_url: str,
        content_token: str,
        streaming_url: str,
        streaming_token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._content = (content_url.rstrip("/") + "/api/v1/internal", content_token)
        self._streaming = (streaming_url.rstrip("/") + "/api/v1/internal", streaming_token)
        self._transport = transport

    async def _call(self, service: tuple[str, str], method: str, path: str, **kwargs) -> None:
        base, token = service
        try:
            async with httpx.AsyncClient(timeout=10.0, transport=self._transport) as client:
                response = await client.request(
                    method, base + path, headers={"X-Internal-Token": token}, **kwargs
                )
        except httpx.HTTPError as exc:
            raise CatalogUnavailable(f"{base} unreachable: {type(exc).__name__}") from exc
        if response.status_code == 409:
            raise UploadTargetRefused(response.json().get("detail", "upload refused"))
        if response.status_code >= 300:
            raise CatalogUnavailable(f"{base}{path} answered {response.status_code}")

    async def check_target(self, content_id, episode_id, creator_id) -> None:
        params = {"creator_id": creator_id}
        if episode_id:
            params["episode_id"] = episode_id
        await self._call(
            self._content, "GET", f"/titles/{content_id}/upload-target", params=params
        )

    async def _mark(self, *, content_id, episode_id, creator_id, job_id, status) -> None:
        await self._call(
            self._content,
            "PUT",
            f"/titles/{content_id}/media",
            json={
                "creator_id": creator_id,
                "episode_id": episode_id,
                "job_id": job_id,
                "status": status,
            },
        )

    async def register(self, *, content_id, episode_id, creator_id, job_id, hls_master_key):
        await self._call(
            self._streaming,
            "PUT",
            f"/media-assets/{episode_id or content_id}",
            json={
                "content_id": content_id,
                "episode_id": episode_id,
                "job_id": job_id,
                "hls_master_key": hls_master_key,
            },
        )
        await self._mark(
            content_id=content_id,
            episode_id=episode_id,
            creator_id=creator_id,
            job_id=job_id,
            status="ready",
        )

    async def report_failure(self, *, content_id, episode_id, creator_id, job_id) -> None:
        await self._mark(
            content_id=content_id,
            episode_id=episode_id,
            creator_id=creator_id,
            job_id=job_id,
            status="failed",
        )
