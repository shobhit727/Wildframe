"""A logged-out access token is rejected by the shared verifier, or nothing is."""

# covers-invariant: logout-ends-access

import asyncio
import hashlib
import sys
import time
from pathlib import Path

import jwt as pyjwt
import pytest

_AUTH_ROOT = Path(__file__).resolve().parents[1] / "wildframe_auth"
if str(_AUTH_ROOT) not in sys.path:
    sys.path.insert(0, str(_AUTH_ROOT))

from wildframe_auth import revocation, verifier  # noqa: E402

VERIFY = {"audience": "a", "issuer": "i", "url": "http://jwks"}


class FakeRedis:
    def __init__(self):
        self.keys = {}

    async def set(self, key, value, ex):
        self.keys[key] = ex

    async def exists(self, *keys):
        return sum(key in self.keys for key in keys)


@pytest.fixture(autouse=True)
def signed(monkeypatch):
    """Signature checking is covered elsewhere; every token here is well signed."""

    async def verify_signed(token, **kwargs):
        return {"sub": "u", "type": kwargs["expected_type"]}

    monkeypatch.setattr(verifier, "_verify_signed", verify_signed)
    for name in ("REDIS_URL", "REVOCATION_REDIS_URL", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def store(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(revocation, "_client", lambda: fake)
    return fake


async def test_revoked_token_is_rejected(store):
    await revocation.revoke_token("t1", time.time() + 900)

    with pytest.raises(verifier.TokenRevokedError):
        await verifier.verify_token_with_jwks("t1", **VERIFY)
    assert await verifier.verify_token_with_jwks("t2", **VERIFY)


async def test_entry_holds_a_digest_and_outlives_the_token_by_the_leeway(store):
    await revocation.revoke_token("secret.token", time.time() + 900)

    ((key, ttl),) = store.keys.items()
    assert key == revocation.KEY_PREFIX + hashlib.sha256(b"secret.token").hexdigest()
    assert 955 <= ttl <= 960


async def test_long_expired_token_is_not_stored(store):
    await revocation.revoke_token("t", time.time() - 120)

    assert store.keys == {}


async def test_only_access_tokens_are_looked_up(store):
    await revocation.revoke_token("t", time.time() + 900)

    assert await verifier.verify_token_with_jwks("t", expected_type="refresh", **VERIFY)


async def test_unreachable_list_fails_closed(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/3")

    with pytest.raises(verifier.RevocationUnavailableError) as exc:
        await verifier.verify_token_with_jwks("t", **VERIFY)

    # Callers already turn this into 503, not 401.
    assert isinstance(exc.value, verifier.JWKSUnavailableError)
    with pytest.raises(revocation.RevocationStoreError):
        await revocation.revoke_token("t", time.time() + 900)


async def test_missing_configuration_fails_closed_outside_development(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")

    with pytest.raises(verifier.RevocationUnavailableError):
        await verifier.verify_token_with_jwks("t", **VERIFY)


async def test_development_without_redis_has_no_list():
    assert await verifier.verify_token_with_jwks("t", **VERIFY)


def test_every_service_shares_one_logical_database(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://:pw@cache:6379/7")
    assert revocation.revocation_url() == "redis://:pw@cache:6379/0"

    monkeypatch.setenv("REVOCATION_REDIS_URL", "redis://other:6379/2")
    assert revocation.revocation_url() == "redis://other:6379/2"


async def test_a_revoked_session_rejects_every_token_that_carries_it(store):
    token = pyjwt.encode({"sid": "abc"}, "k" * 32, algorithm="HS256")
    other = pyjwt.encode({"sid": "xyz"}, "k" * 32, algorithm="HS256")

    await revocation.revoke_entry(revocation.session_entry("abc"), time.time() + 900)

    with pytest.raises(verifier.TokenRevokedError):
        await verifier.ensure_not_revoked(token)
    await verifier.ensure_not_revoked(other)


async def test_a_dropped_connection_is_retried_once(monkeypatch):
    """Redis closing its connections must not turn the next request into a 503."""
    drop = []

    async def serve(reader, writer):
        while data := await reader.read(4096):
            if b"EXISTS" not in data:
                writer.write(b"+OK\r\n" * data.count(b"*"))
            elif drop:
                drop.pop()
                writer.close()
                return
            else:
                writer.write(b":0\r\n")

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("REDIS_URL", f"redis://127.0.0.1:{port}")
    try:
        assert await revocation.is_revoked("t") is False
        drop.append(True)

        assert await revocation.is_revoked("t") is False
    finally:
        server.close()
