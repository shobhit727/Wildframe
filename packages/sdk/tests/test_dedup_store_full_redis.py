"""A full Redis refuses writes; a processed event must still be committed."""

from wildframe_events.subscriber import RedisDeduplicationStore


class FullRedis:
    async def exists(self, key):
        return 0

    async def set(self, key, value, px):
        raise RuntimeError("OOM command not allowed when used memory > 'maxmemory'.")


async def test_a_mark_that_cannot_be_written_does_not_raise():
    store = RedisDeduplicationStore(redis_client=FullRedis())

    await store.mark("topic:1", 60)

    assert await store.check("topic:1", 60)
