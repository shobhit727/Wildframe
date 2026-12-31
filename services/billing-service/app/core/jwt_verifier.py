"""Checks the login tokens that the billing service receives.

Uses the shared SDK verifier with auth-service's published keys (JWKS). Keys are cached for 5
minutes.
Used by every route that needs a logged-in user, and by the milestone checks.
"""

import time
from typing import Any, cast

import httpx
from wildframe_auth import ensure_not_revoked

# ALLOWED_ALG and _get_jwk_for_kid are re-exported for tests and callers that
# import them from this module.
from wildframe_auth.verifier import ALLOWED_ALGORITHMS as ALLOWED_ALG  # noqa: F401
from wildframe_auth.verifier import get_jwk_for_kid as _get_jwk_for_kid  # noqa: F401
from wildframe_auth.verifier import verify_token as sdk_verify_token

from app.core.settings import settings

_jwks_cache: dict | None = None
_jwks_expiry: float = 0
_jwks_url_cached: str | None = None


def verify_with_jwks(
    token: str,
    jwks: dict,
    audience: str | None = None,
    issuer: str | None = None,
    leeway: int | None = None,
    expected_type: str = "access",
) -> dict[str, Any]:
    """Verify ``token`` against ``jwks`` using the shared SDK verifier.

    This used to be a private copy of the SDK's verification logic that treated
    ``exp``, ``iat`` and ``aud`` as optional (python-jose only checks a claim
    that is present), so a correctly signed token without them was accepted by
    the service that moves money. Delegating means billing gets exactly the SDK
    rules: RS256 only, ``kid`` required, ``REQUIRED_CLAIMS`` (exp, iat, iss, aud,
    sub, type) enforced, token type checked, and ``av`` required on access
    tokens.
    """
    return sdk_verify_token(
        token,
        jwks,
        audience=audience or settings.JWT_AUDIENCE,
        issuer=issuer or settings.JWT_ISSUER,
        leeway=leeway if leeway is not None else settings.JWT_LEEWAY_SECONDS,
        expected_type=expected_type,
    )


async def fetch_jwks(url: str | None = None) -> dict:
    """Download the public key set (JWKS) from auth-service. An HTTP error is raised, not hidden."""
    target = url or settings.JWT_JWKS_URL
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(target)
        resp.raise_for_status()
        # httpx types `Response.json()` as Any. This asserts the auth-service
        # JWKS document really is an object; a non-2xx already raised above and a
        # non-JSON body raises inside `json()`, so the only way to get a
        # non-dict past this point is a JSON array/scalar body, which this does
        # not verify. See the note in the PR description.
        return cast(dict, resp.json())


async def get_cached_jwks(url: str | None = None, ttl: int = 300) -> dict:
    """Return the key set, reusing a copy for ttl seconds (default 5 minutes) for the same URL."""
    global _jwks_cache, _jwks_expiry, _jwks_url_cached
    target = url or settings.JWT_JWKS_URL
    now = time.time()
    if _jwks_cache is not None and _jwks_url_cached == target and now < _jwks_expiry:
        return _jwks_cache
    data = await fetch_jwks(target)
    _jwks_cache = data
    _jwks_url_cached = target
    _jwks_expiry = now + ttl
    return data


async def verify_token(
    token: str, expected_type: str = "access", jwks_override: dict | None = None
) -> dict[str, Any]:
    """Check a token's signature and claims and return them. Access tokens are also checked for
    revocation.

    jwks_override lets tests supply their own keys. A bad token raises JWTError.
    """
    if jwks_override is not None:
        return verify_with_jwks(token, jwks_override, expected_type=expected_type)
    jwks = await get_cached_jwks()
    payload = verify_with_jwks(token, jwks, expected_type=expected_type)
    if expected_type == "access":
        await ensure_not_revoked(token, payload)
    return payload


def verify_token_sync(token: str, jwks: dict, expected_type: str = "access") -> dict[str, Any]:
    return verify_with_jwks(token, jwks, expected_type=expected_type)


def clear_cache() -> None:
    global _jwks_cache, _jwks_expiry, _jwks_url_cached
    _jwks_cache = None
    _jwks_expiry = 0
    _jwks_url_cached = None
