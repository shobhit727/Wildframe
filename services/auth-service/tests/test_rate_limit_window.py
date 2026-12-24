"""The limiter's window against a real Redis (#1242).

A double would have to re-implement the script, so these tests need a server:
set ``WILDFRAME_TEST_REDIS_URL``. CI provides one; without it they skip locally
and fail in CI.
"""

import asyncio
import logging
import os
import uuid

import pytest
from redis.asyncio import Redis

from app.core import rate_limit
from app.core.rate_limit import BucketKind, allow

URL = os.environ.get("WILDFRAME_TEST_REDIS_URL")


@pytest.fixture
async def redis(monkeypatch):
    if not URL:
        if os.environ.get("CI"):
            pytest.fail("CI must set WILDFRAME_TEST_REDIS_URL")
        pytest.skip("set WILDFRAME_TEST_REDIS_URL to a disposable Redis")
    client = Redis.from_url(URL, decode_responses=True)
    monkeypatch.setattr(rate_limit, "_client", client)
    yield client
    await client.aclose()


@pytest.fixture
async def bucket(redis):
    """A fresh per-user bucket key and the Redis key that counts it."""
    subject = str(uuid.uuid4())
    token_key = f"rl:token:{rate_limit._scope(BucketKind.STEP_UP_USER, subject)}"
    yield f"stepup:user:{subject}", token_key
    await redis.delete(token_key)


async def test_rejected_calls_do_not_extend_the_window(redis, bucket):
    key, token_key = bucket
    loop = asyncio.get_running_loop()
    started = loop.time()

    first = [await allow(key, max_requests=3, window_seconds=2) for _ in range(3)]
    assert first == [True, True, True]

    ttls = []
    reopened_after = None
    while loop.time() - started < 5:
        await asyncio.sleep(0.25)
        if await allow(key, max_requests=3, window_seconds=2):
            reopened_after = loop.time() - started
            break
        ttls.append(await redis.pttl(token_key))

    assert reopened_after is not None, f"never reopened under steady traffic; pttl={ttls}"
    assert 1.5 <= reopened_after < 3.5
    assert ttls == sorted(ttls, reverse=True), f"the expiry moved forward: {ttls}"
    # The call that reopened the bucket started a new window with its own quota.
    again = [await allow(key, max_requests=3, window_seconds=2) for _ in range(3)]
    assert again == [True, True, False]


async def test_concurrent_calls_get_exactly_the_quota(redis, bucket):
    key, token_key = bucket
    results = await asyncio.gather(
        *(allow(key, max_requests=5, window_seconds=60) for _ in range(25))
    )
    assert results.count(True) == 5
    assert 0 < await redis.ttl(token_key) <= 60


async def test_a_counter_without_an_expiry_gets_one(redis, bucket):
    key, token_key = bucket
    await redis.set(token_key, 100)

    assert await allow(key, max_requests=3, window_seconds=60) is False
    assert 0 < await redis.ttl(token_key) <= 60


async def test_a_redis_error_denies_and_warns_without_the_subject(monkeypatch, caplog):
    # Nothing listens on port 1, so this needs no server.
    client = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    monkeypatch.setattr(rate_limit, "_client", client)
    email = "someone.private@example.com"

    with caplog.at_level(logging.WARNING, logger=rate_limit.__name__):
        assert await allow(f"resend:email:{email}", max_requests=3, window_seconds=60) is False
    await client.aclose()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "resend:email" in warnings[0].getMessage()
    assert email not in caplog.text
