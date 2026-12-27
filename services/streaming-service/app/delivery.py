"""Serve a title's playlists with every segment URL signed.

A grant in the URL path (session, expiry, signature) authorises the playlists,
so a player needs no headers and the variant playlists a master names resolve
under the same grant. Segments are fetched straight from the CDN or object
store with signed URLs (``app.signing``).
"""

import asyncio
import hashlib
import hmac
import re
import time
from collections.abc import Callable
from uuid import UUID

from app.core.settings import settings
from app.signing import LinkSigner, configured_signer, s3_client

_NAME = r"[A-Za-z0-9_-]+\.(?:m3u8|ts|m4s|mp4|vtt)"
_SAFE_NAME = re.compile(_NAME)
_URI_ATTRIBUTE = re.compile(r'URI="([^"]*)"')
_now = time.time


def _signature(session_id: UUID, expires: int) -> str:
    message = f"playlist|{session_id}|{expires}".encode()
    secret = settings.PLAYBACK_URL_SIGNING_SECRET.encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def playback_path(session_id: UUID) -> str:
    expires = int(_now()) + settings.PLAYBACK_GRANT_TTL_SECONDS
    return f"/api/v1/playback/{session_id}/{expires}/{_signature(session_id, expires)}/master.m3u8"


def grant_is_valid(session_id: UUID, expires: int, signature: str) -> bool:
    expected = _signature(session_id, expires)
    return hmac.compare_digest(expected.encode(), signature.encode()) and expires > _now()


def is_playlist_name(name: str) -> bool:
    return name.endswith(".m3u8") and _SAFE_NAME.fullmatch(name) is not None


def _rewrite(playlist: str, prefix: str, expires: int, signer: LinkSigner) -> str:
    urls: Callable[[str], str] | None = None

    def target(name: str) -> str:
        nonlocal urls
        if _SAFE_NAME.fullmatch(name) is None:
            raise ValueError("playlist names something outside its own directory")
        # Variant playlists stay relative: they come back through this route.
        if name.endswith(".m3u8"):
            return name
        if urls is None:  # signed once for the whole playlist
            urls = signer.sign_prefix(prefix, expires)
        return urls(name)

    lines = []
    for line in playlist.splitlines():
        if line.startswith("#"):
            line = _URI_ATTRIBUTE.sub(lambda m: f'URI="{target(m.group(1))}"', line)
        elif line.strip():
            line = target(line.strip())
        lines.append(line)
    return "\n".join(lines) + "\n"


def _render(master_key: str, name: str, expires: int) -> str:
    signer = configured_signer(_now)  # asked first: no signer, no playlist at all
    prefix = master_key.rsplit("/", 1)[0]
    body = s3_client().get_object(Bucket=settings.MEDIA_BUCKET, Key=f"{prefix}/{name}")["Body"]
    return _rewrite(body.read().decode(), prefix, expires, signer)


async def render_playlist(master_key: str, name: str, expires: int) -> str:
    """The stored playlist ``name`` with its segment URLs signed until ``expires``."""
    return await asyncio.to_thread(_render, master_key, name, expires)
