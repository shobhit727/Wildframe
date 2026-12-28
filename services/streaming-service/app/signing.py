"""Signed links to stored media, behind one small interface.

A ``LinkSigner`` signs one path prefix once per playback, with an expiry, and
then names any object under that prefix. There is no unsigned implementation:
with nothing configured, ``configured_signer`` raises and playback is refused.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from typing import Protocol
from urllib.parse import urlunsplit

from app.core.settings import DEV_ENVIRONMENTS, settings

logger = logging.getLogger(__name__)


class DeliveryNotConfigured(Exception):
    pass


class LinkSigner(Protocol):
    def sign_prefix(self, prefix: str, expires: int) -> Callable[[str], str]:
        """A link for any object name under ``prefix``, dead after ``expires``."""


@lru_cache(maxsize=1)
def load_private_key(pem: str):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        return load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError) as exc:
        logger.error("the media signing key is not a readable PEM private key")
        raise DeliveryNotConfigured from exc


_private_key = load_private_key


class CloudFrontLinkSigner:
    """One signature over ``prefix/*``, shared by every link under it."""

    def __init__(self, domain: str, key_pair_id: str, private_key: str) -> None:
        self.domain, self.key_pair_id, self.private_key = domain, key_pair_id, private_key

    def _url(self, key: str) -> str:
        # The address the viewer's player fetches, not a call from here.
        return urlunsplit(("https", self.domain, key, "", ""))

    def sign_prefix(self, prefix: str, expires: int) -> Callable[[str], str]:
        from botocore.signers import CloudFrontSigner
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        def rsa_sign(message: bytes) -> bytes:
            private = _private_key(self.private_key)
            return bytes(private.sign(message, padding.PKCS1v15(), hashes.SHA256()))

        signer = CloudFrontSigner(self.key_pair_id, rsa_sign)
        resource = self._url(f"{prefix}/*")
        policy = signer.build_policy(resource, datetime.fromtimestamp(expires, UTC))
        signed = signer.generate_presigned_url(resource, policy=policy)
        # CloudFront assumes SHA-1 unless the URL says otherwise. The resource has
        # no query of its own, so the query starts at the first "?".
        query = f"{signed.split('?', 1)[1]}&Hash-Algorithm=SHA256"
        return lambda name: f"{self._url(f'{prefix}/{name}')}?{query}"


def s3_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        region_name=settings.S3_REGION,
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        config=Config(signature_version="s3v4"),
    )


def _local_store_signer(now: Callable[[], float]) -> LinkSigner:
    """Development and tests only: presigns each object of a local S3 store."""

    class LocalStore:
        def sign_prefix(self, prefix: str, expires: int) -> Callable[[str], str]:
            client = s3_client()
            return lambda name: str(
                client.generate_presigned_url(
                    "get_object",
                    Params={"Bucket": settings.MEDIA_BUCKET, "Key": f"{prefix}/{name}"},
                    ExpiresIn=max(1, expires - int(now())),
                )
            )

    return LocalStore()


def configured_signer(now: Callable[[], float]) -> LinkSigner:
    if settings.MEDIA_URL_SIGNER == "s3" and settings.ENVIRONMENT in DEV_ENVIRONMENTS:
        return _local_store_signer(now)
    cloudfront = (
        settings.CLOUDFRONT_MEDIA_DOMAIN.strip(),
        settings.CLOUDFRONT_KEY_PAIR_ID.strip(),
        settings.CLOUDFRONT_PRIVATE_KEY.strip(),
    )
    if settings.MEDIA_URL_SIGNER == "cloudfront" and all(cloudfront):
        return CloudFrontLinkSigner(*cloudfront)
    raise DeliveryNotConfigured
