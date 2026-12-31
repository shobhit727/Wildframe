"""The shared list of access tokens revoked by logout.

auth-service adds a token when its owner logs out; the shared verifier looks
every access token up, so each service that verifies locally honours a logout at
once. One Redis key per revoked token (only its SHA-256) and one per logged-out
session (the ``sid`` claim every token of that session carries), each expiring
when the tokens it covers have.

auth-service keeps the same entries in PostgreSQL and writes them here again at
start and periodically, so an emptied Redis fills up again. Redis must run with
``noeviction``.

The list is shared, so it always lives in logical database 0 of the service's
``REDIS_URL`` (services use different databases for their own data);
``REVOCATION_REDIS_URL`` overrides that. If the list cannot be read the token
cannot be trusted: verification fails closed (callers answer 503).
"""

import asyncio
import hashlib
import os
import time
import weakref
from typing import Any
from urllib.parse import urlsplit, urlunsplit

KEY_PREFIX = "wildframe:revoked:"
#: Matches the verifier's default leeway: a token stays acceptable that long past ``exp``.
EXPIRY_MARGIN_SECONDS = 60
TIMEOUT_SECONDS = 1.0
_DEV_ENVIRONMENTS = {"", "development", "test"}

# A redis.asyncio client belongs to the event loop that opened its connections.
_clients: "weakref.WeakKeyDictionary[Any, dict[str, Any]]" = weakref.WeakKeyDictionary()


class RevocationStoreError(Exception):
    """The revocation list could not be read or written."""


def revocation_url() -> str | None:
    """Where the list lives: REVOCATION_REDIS_URL if set, else REDIS_URL moved to database 0. None
    if neither is set."""
    explicit = os.environ.get("REVOCATION_REDIS_URL")
    if explicit:
        return explicit
    shared = os.environ.get("REDIS_URL")
    if not shared:
        return None
    parts = urlsplit(shared)
    return urlunsplit(parts._replace(path="/0"))


def token_entry(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_entry(session_id: str) -> str:
    return f"sid:{session_id}"


def _client() -> Any:
    """The client for this loop, or None when development runs without Redis."""
    url = revocation_url()
    if url is None:
        if os.environ.get("ENVIRONMENT", "") in _DEV_ENVIRONMENTS:
            return None
        raise RevocationStoreError("REDIS_URL is not configured")
    per_loop = _clients.setdefault(asyncio.get_running_loop(), {})
    client = per_loop.get(url)
    if client is None:
        # Imported here: every service that verifies tokens ships redis.
        from redis.asyncio import Redis
        from redis.asyncio.retry import Retry
        from redis.backoff import NoBackoff
        from redis.exceptions import ConnectionError as RedisConnectionError

        # One retry for a connection Redis has dropped. Not for timeouts: a hung
        # Redis must not double the wait.
        client = per_loop[url] = Redis.from_url(
            url,
            socket_timeout=TIMEOUT_SECONDS,
            socket_connect_timeout=TIMEOUT_SECONDS,
            retry=Retry(NoBackoff(), 1, supported_errors=(RedisConnectionError,)),
            retry_on_error=[RedisConnectionError],
            # RESP2 whatever redis-py's default is (8 switched to RESP3): EXISTS and
            # SET need no more, and the handshake stays the same in every version.
            protocol=2,
        )
    return client


async def is_revoked(token: str, session_id: str | None) -> bool:
    """True when the token, or its logged-out session, is on the list. Raises RevocationStoreError
    if Redis cannot answer."""
    keys = [KEY_PREFIX + token_entry(token)]
    if session_id:
        keys.append(KEY_PREFIX + session_entry(session_id))
    try:
        client = _client()
        return client is not None and bool(await client.exists(*keys))
    except RevocationStoreError:
        raise
    except Exception as exc:
        raise RevocationStoreError("revocation list unavailable") from exc


async def revoke_token(token: str, expires_at: float) -> None:
    """Add ``token`` to the list until it can no longer be accepted anyway."""
    await revoke_entry(token_entry(token), expires_at)


async def revoke_entry(entry: str, expires_at: float) -> None:
    """Add a :func:`token_entry` or :func:`session_entry` until ``expires_at``."""
    ttl = int(expires_at - time.time()) + EXPIRY_MARGIN_SECONDS
    if ttl <= 0:
        return
    try:
        client = _client()
        if client is not None:
            await client.set(KEY_PREFIX + entry, "1", ex=ttl)
    except RevocationStoreError:
        raise
    except Exception as exc:
        raise RevocationStoreError("revocation list unavailable") from exc
