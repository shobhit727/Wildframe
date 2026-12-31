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
        """Create the S3 client. With an endpoint URL it talks to an S3-compatible store, else to
        AWS."""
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
        """Copy one local file into the media bucket with a content type from its extension.

        Returns an s3:// address for the stored object. The copy runs in a thread."""
        suffix = os.path.splitext(storage_key)[1]
        await asyncio.to_thread(
            self._client.upload_file,
            local_path,
            self.media_bucket,
            storage_key,
            ExtraArgs={"ContentType": CONTENT_TYPES.get(suffix, "application/octet-stream")},
        )
        # A storage address, not a service call.
        return urlunsplit(("s3", self.media_bucket, storage_key, "", ""))
