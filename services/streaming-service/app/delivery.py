"""Serve a title's playlists with every segment URL signed.

A grant in the URL path (session, expiry, signature) authorises the playlists,
so a player needs no headers and the variant playlists a master names resolve
under the same grant. Segments are fetched straight from the CDN or object
store with their own signed URLs.
"""

import asyncio
import hashlib
import hmac
import re
import time
from datetime import UTC, datetime
from functools import lru_cache
from urllib.parse import urlunsplit
from uuid import UUID

from app.core.settings import settings

_NAME = r"[A-Za-z0-9_-]+\.(?:m3u8|ts|m4s|mp4|vtt)"
_SAFE_NAME = re.compile(_NAME)
_URI_ATTRIBUTE = re.compile(r'URI="([^"]*)"')
_now = time.time


class DeliveryNotConfigured(Exception):
    pass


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


def _s3():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        region_name=settings.S3_REGION,
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        config=Config(signature_version="s3v4"),
    )


@lru_cache(maxsize=1)
def _private_key(pem: str):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    return load_pem_private_key(pem.encode(), password=None)


def sign_media_url(key: str, expires: int) -> str:
    """A URL for one stored object that stops working at ``expires``."""
    if settings.MEDIA_URL_SIGNER == "s3":
        return str(
            _s3().generate_presigned_url(
                "get_object",
                Params={"Bucket": settings.MEDIA_BUCKET, "Key": key},
                ExpiresIn=max(1, expires - int(_now())),
            )
        )
    if settings.MEDIA_URL_SIGNER == "cloudfront" and settings.CLOUDFRONT_PRIVATE_KEY:
        from botocore.signers import CloudFrontSigner
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        def rsa_sign(message: bytes) -> bytes:
            private = _private_key(settings.CLOUDFRONT_PRIVATE_KEY)
            return bytes(private.sign(message, padding.PKCS1v15(), hashes.SHA256()))

        signer = CloudFrontSigner(settings.CLOUDFRONT_KEY_PAIR_ID, rsa_sign)
        url = signer.generate_presigned_url(
            # The address the viewer's player fetches, not a call from here.
            urlunsplit(("https", settings.CLOUDFRONT_MEDIA_DOMAIN, key, "", "")),
            date_less_than=datetime.fromtimestamp(expires, UTC),
        )
        # CloudFront assumes SHA-1 unless the URL says otherwise.
        return f"{url}&Hash-Algorithm=SHA256"
    raise DeliveryNotConfigured


def _rewrite(playlist: str, prefix: str, expires: int) -> str:
    def target(name: str) -> str:
        if _SAFE_NAME.fullmatch(name) is None:
            raise ValueError("playlist names something outside its own directory")
        # Variant playlists stay relative: they come back through this route.
        return name if name.endswith(".m3u8") else sign_media_url(f"{prefix}/{name}", expires)

    lines = []
    for line in playlist.splitlines():
        if line.startswith("#"):
            line = _URI_ATTRIBUTE.sub(lambda m: f'URI="{target(m.group(1))}"', line)
        elif line.strip():
            line = target(line.strip())
        lines.append(line)
    return "\n".join(lines) + "\n"


def _render(master_key: str, name: str, expires: int) -> str:
    prefix = master_key.rsplit("/", 1)[0]
    body = _s3().get_object(Bucket=settings.MEDIA_BUCKET, Key=f"{prefix}/{name}")["Body"]
    return _rewrite(body.read().decode(), prefix, expires)


async def render_playlist(master_key: str, name: str, expires: int) -> str:
    """The stored playlist ``name`` with its segment URLs signed until ``expires``."""
    return await asyncio.to_thread(_render, master_key, name, expires)
