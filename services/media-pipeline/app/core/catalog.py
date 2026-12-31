"""What the pipeline tells the rest of the platform about a title's media."""

from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from app.core.metrics import INTERNAL_AUTH_FAILURES


class UploadTargetRefused(Exception):
    """This creator may not attach media to that title. Retrying cannot help."""


class CatalogUnavailable(Exception):
    """content-service or streaming-service could not be asked. Retry later."""


class CatalogMisconfigured(CatalogUnavailable):
    """The service key was refused. Waiting will not fix it: an operator must."""


class Catalog(ABC):
    """The two calls this service makes to content-service and streaming-service.

    One asks whether a creator may upload to a title; the other records the finished media."""

    @abstractmethod
    async def check_target(self, content_id: str, episode_id: str | None, creator_id: str) -> None:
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
        upload_id: str,
        sha256: str,
        uploaded_at: str,
    ) -> None:
        """Record where the media is, then offer it on the title for approval."""


class StubCatalog(Catalog):
    """Development default with the stub adapters: nothing is stored or told."""

    async def check_target(self, content_id, episode_id, creator_id) -> None:
        return None

    async def register(self, **asset) -> None:
        return None


class UnconfiguredCatalog(StubCatalog):
    """Real adapters without service tokens: refuse rather than lose media."""

    async def register(self, **asset) -> None:
        raise CatalogUnavailable(
            "CONTENT_INTERNAL_TOKEN and STREAMING_INTERNAL_TOKEN are not configured"
        )


class HttpCatalog(Catalog):
    """The real catalog: sends HTTP calls with the internal service tokens to the two other
    services."""

    def __init__(
        self,
        *,
        content_url: str,
        content_token: str,
        streaming_url: str,
        streaming_token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Store the two service addresses and their tokens. ``transport`` lets tests replace the
        network."""
        self._content = (content_url.rstrip("/") + "/api/v1/internal", content_token)
        self._streaming = (streaming_url.rstrip("/") + "/api/v1/internal", streaming_token)
        self._transport = transport

    async def _call(self, service: tuple[str, str], method: str, path: str, **kwargs) -> None:
        """Make one request to another service and turn its answer into success or an exception.

        409 means the target refuses the upload (not retried); 401/403 means the service key is
        wrong (an operator must fix it); network errors and other failures are retried later by the
        caller."""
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
        if response.status_code in (401, 403):
            INTERNAL_AUTH_FAILURES.inc()
            raise CatalogMisconfigured(f"{base} refused the service key")
        if response.status_code >= 300:
            raise CatalogUnavailable(f"{base}{path} answered {response.status_code}")

    async def check_target(self, content_id, episode_id, creator_id) -> None:
        params = {"creator_id": creator_id}
        if episode_id:
            params["episode_id"] = episode_id
        await self._call(self._content, "GET", f"/titles/{content_id}/upload-target", params=params)

    async def register(
        self,
        *,
        content_id,
        episode_id,
        creator_id,
        job_id,
        hls_master_key,
        upload_id,
        sha256,
        uploaded_at,
    ):
        """Tell streaming-service where the media is, then offer it on the title for approval.

        The streaming record is written first; the content-service call comes second."""
        await self._call(
            self._streaming,
            "PUT",
            f"/media-assets/{job_id}",
            json={
                "content_id": content_id,
                "episode_id": episode_id,
                "job_id": job_id,
                "hls_master_key": hls_master_key,
            },
        )
        await self._call(
            self._content,
            "PUT",
            f"/titles/{content_id}/media",
            json={
                "creator_id": creator_id,
                "episode_id": episode_id,
                "upload_id": upload_id,
                "job_id": job_id,
                "sha256": sha256,
                "uploaded_at": uploaded_at,
            },
        )
