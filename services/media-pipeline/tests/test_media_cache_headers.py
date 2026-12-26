"""Pieces of a title never change under their name; playlists may."""

import pytest

from app.core.storage import S3ObjectStorage


class Recorder:
    def __init__(self):
        self.args: dict[str, dict] = {}

    def upload_file(self, local_path, bucket, key, ExtraArgs):
        self.args[key] = ExtraArgs


@pytest.mark.asyncio
async def test_only_the_pieces_are_cached_for_a_year():
    storage = S3ObjectStorage(source_bucket="up", media_bucket="media", region="us-east-1")
    storage._client = recorder = Recorder()
    for name in ("seg_0_000.ts", "chunk_1.m4s", "index_0.m3u8", "manifest.mpd"):
        await storage.upload("/tmp/x", f"media/j/hls/{name}")
    kept = {k.rsplit("/", 1)[1]: v.get("CacheControl") for k, v in recorder.args.items()}
    assert kept == {
        "seg_0_000.ts": "public, max-age=31536000, immutable",
        "chunk_1.m4s": "public, max-age=31536000, immutable",
        "index_0.m3u8": None,
        "manifest.mpd": None,
    }
