"""S3 (or S3-compatible) object storage for the pipeline."""

import asyncio
import os
from urllib.parse import urlunsplit

from app.core.stages import ObjectStorage

CONTENT_TYPES = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".ts": "video/mp2t",
    ".mpd": "application/dash+xml",
    ".m4s": "video/iso.segment",
    ".jpg": "image/jpeg",
}


# A piece is written once under a job's own name, so the CDN and the player may
# keep it. Playlists and manifests are not pieces.
_PIECES = {".ts", ".m4s"}
_KEEP = "public, max-age=31536000, immutable"


class S3ObjectStorage(ObjectStorage):
    """Reads uploads from one bucket and writes packaged media to another."""

    durable = True

    def __init__(
        self,
        *,
        source_bucket: str,
        media_bucket: str,
        region: str,
        endpoint_url: str = "",
    ) -> None:
        import boto3

        self.source_bucket = source_bucket
        self.media_bucket = media_bucket
        self._client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url or None)

    async def download(self, storage_key: str, local_path: str) -> None:
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        await asyncio.to_thread(
            self._client.download_file, self.source_bucket, storage_key, local_path
        )

    async def upload(self, local_path: str, storage_key: str) -> str:
        suffix = os.path.splitext(storage_key)[1]
        headers = {"ContentType": CONTENT_TYPES.get(suffix, "application/octet-stream")}
        if suffix in _PIECES:
            headers["CacheControl"] = _KEEP
        await asyncio.to_thread(
            self._client.upload_file, local_path, self.media_bucket, storage_key, ExtraArgs=headers
        )
        # A storage address, not a service call.
        return urlunsplit(("s3", self.media_bucket, storage_key, "", ""))
