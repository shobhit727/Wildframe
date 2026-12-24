"""Kafka content-sync consumer: event application and consumer loop.

The consumer is driven by an injected fake ``AIOKafkaConsumer`` so the loop's
commit/stop semantics are observable without a broker, and ``_handle`` is
driven with injected collaborators so the applied index mutations are exact.
"""

import ssl
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import asyncio
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import ContentCatalogClient
from app.core.event_consumer import CONSUMER_GROUP, TOPICS, _handle, run_content_sync_consumer

CATALOG_URL = "http://content.test"


def no_alias_error():
    from elasticsearch import NotFoundError

    return NotFoundError(404, "index_not_found_exception", {})


@pytest.fixture
def search_service():
    service = MagicMock()
    service.index_content = AsyncMock()
    service.delete_content = AsyncMock(return_value=True)
    return service


@pytest.fixture
def catalog():
    client = MagicMock()
    client._fetch_detail = AsyncMock(
        return_value={
            "title": "Blade",
            "description": "half vampire",
            "content_type": "movie",
            "genres": [{"name": "Action"}],
            "cast_members": [{"name": "A", "role": "actor"}],
            "release_date": "2023-05-15T00:00:00Z",
            "audience_score": 84.0,
        }
    )
    client.aclose = AsyncMock()
    return client


# ----------------------------------------------------------------------
# _handle — per-topic behaviour
# ----------------------------------------------------------------------


class TestHandlePublished:
    @pytest.mark.asyncio
    async def test_published_event_indexes_the_canonical_document(self, catalog, search_service):
        content_id = str(uuid4())

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "payload": {"content_id": content_id}},
        )

        catalog._fetch_detail.assert_awaited_once_with(content_id)
        args, kwargs = search_service.index_content.await_args
        assert args == (UUID(content_id),)
        assert kwargs["title"] == "Blade"
        assert kwargs["description"] == "half vampire"
        assert kwargs["content_type"] == "movie"
        assert kwargs["genres"] == ["Action"]
        assert kwargs["actors"] == ["A"]
        assert kwargs["director"] == ""
        assert kwargs["release_year"] == 2023
        assert kwargs["rating"] == 84.0
        assert kwargs["status"] == "published"

    @pytest.mark.asyncio
    async def test_published_event_falls_back_to_defaults_on_a_sparse_doc(
        self, catalog, search_service
    ):
        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(return_value={})

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "payload": {"content_id": content_id}},
        )

        _, kwargs = search_service.index_content.await_args
        assert kwargs["title"] == ""
        assert kwargs["description"] == ""
        # ``content_to_doc`` always emits the key, so the ``"movie"`` default in
        # ``doc.get("content_type", "movie")`` can never fire: a sparse detail
        # payload lands as an empty content_type.
        assert kwargs["content_type"] == ""
        assert kwargs["status"] == "published"

    @pytest.mark.asyncio
    async def test_bare_event_document_is_used_as_the_payload(self, catalog, search_service):
        """Older producers send the payload at the top level, without a wrapper."""
        from uuid import uuid4

        content_id = str(uuid4())

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "content_id": content_id},
        )

        search_service.index_content.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_detail_fetch_failure_propagates_to_the_caller(self, catalog, search_service):
        from app.services import CatalogFetchError

        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(side_effect=CatalogFetchError("gone"))

        with pytest.raises(CatalogFetchError):
            await _handle(
                catalog,
                search_service,
                {"topic": "content.published", "payload": {"content_id": content_id}},
            )

        search_service.index_content.assert_not_awaited()


class TestHandlePublishedConvergesOnCurrentState:
    """A (re)delivered content.published must not resurrect removed titles."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["archived", "draft", "unpublished"])
    async def test_non_published_title_is_removed_not_indexed(
        self, catalog, search_service, status
    ):
        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(return_value={"title": "Old", "status": status})

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "payload": {"content_id": content_id}},
        )

        search_service.index_content.assert_not_awaited()
        search_service.delete_content.assert_awaited_once_with(UUID(content_id))

    @pytest.mark.asyncio
    async def test_soft_deleted_title_is_removed_even_if_status_says_published(
        self, catalog, search_service
    ):
        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(
            return_value={
                "title": "Old",
                "status": "published",
                "deleted_at": "2026-12-01T00:00:00",
            }
        )

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "payload": {"content_id": content_id}},
        )

        search_service.index_content.assert_not_awaited()
        search_service.delete_content.assert_awaited_once_with(UUID(content_id))

    @pytest.mark.asyncio
    async def test_title_the_catalog_no_longer_has_is_removed(self, catalog, search_service):
        from app.services import CatalogContentGone

        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(side_effect=CatalogContentGone("404"))

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "payload": {"content_id": content_id}},
        )

        search_service.index_content.assert_not_awaited()
        search_service.delete_content.assert_awaited_once_with(UUID(content_id))

    @pytest.mark.asyncio
    async def test_published_title_is_still_indexed(self, catalog, search_service):
        content_id = str(uuid4())
        catalog._fetch_detail.return_value = {
            **catalog._fetch_detail.return_value,
            "status": "published",
        }

        await _handle(
            catalog,
            search_service,
            {"topic": "content.published", "payload": {"content_id": content_id}},
        )

        search_service.index_content.assert_awaited_once()
        search_service.delete_content.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_redelivered_published_after_removal_leaves_the_index_empty(
        self, catalog, search_service
    ):
        """End to end over a fake index: remove, then the stale publish arrives."""
        content_id = str(uuid4())
        index: dict[UUID, dict] = {}

        async def index_content(cid, **kwargs):
            index[cid] = kwargs

        async def delete_content(cid):
            return index.pop(cid, None) is not None

        search_service.index_content = AsyncMock(side_effect=index_content)
        search_service.delete_content = AsyncMock(side_effect=delete_content)
        catalog._fetch_detail = AsyncMock(return_value={"title": "T", "status": "archived"})

        for topic in ("content.unpublished", "content.published"):
            await _handle(
                catalog, search_service, {"topic": topic, "payload": {"content_id": content_id}}
            )

        assert index == {}


class TestHandleRemoval:
    @pytest.mark.asyncio
    async def test_deleted_topic_deletes_the_document_without_a_lookup(
        self, search_service, catalog
    ):
        content_id = str(uuid4())

        await _handle(
            catalog,
            search_service,
            {"topic": "content.deleted", "payload": {"content_id": content_id}},
        )

        search_service.delete_content.assert_awaited_once_with(UUID(content_id))
        search_service.index_content.assert_not_awaited()
        catalog._fetch_detail.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unpublished_removes_a_title_that_is_no_longer_published(
        self, search_service, catalog
    ):
        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(return_value={"title": "T", "status": "archived"})

        await _handle(
            catalog,
            search_service,
            {"topic": "content.unpublished", "payload": {"content_id": content_id}},
        )

        search_service.delete_content.assert_awaited_with(UUID(content_id))
        search_service.index_content.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stale_unpublished_event_does_not_remove_a_republished_title(
        self, search_service, catalog
    ):
        """An older ``unpublished`` that arrives after a newer ``published`` is ignored."""
        content_id = str(uuid4())
        catalog._fetch_detail = AsyncMock(
            return_value={"id": content_id, "title": "T", "status": "published"}
        )

        await _handle(
            catalog,
            search_service,
            {"topic": "content.unpublished", "payload": {"content_id": content_id}},
        )

        # Removed first (never waits on the catalog), then restored from it.
        search_service.index_content.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unknown_topic_is_ignored(self, search_service, catalog):
        await _handle(
            catalog, search_service, {"topic": "content.updated", "payload": {"content_id": "x"}}
        )

        search_service.delete_content.assert_not_awaited()
        search_service.index_content.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_event_without_content_id_is_dropped(self, search_service, catalog):
        await _handle(catalog, search_service, {"topic": "content.published", "payload": {}})

        catalog._fetch_detail.assert_not_awaited()
        search_service.index_content.assert_not_awaited()
        search_service.delete_content.assert_not_awaited()


# ----------------------------------------------------------------------
# run_content_sync_consumer — the loop
# ----------------------------------------------------------------------


class _Msg:
    def __init__(self, topic: str, partition: int, offset: int, value: bytes):
        self.topic = topic
        self.partition = partition
        self.offset = offset
        self.value = value


class _TopicPartition:
    """Stand-in for ``aiokafka.structs.TopicPartition`` (compared by value)."""

    def __init__(self, topic: str, partition: int):
        self.topic = topic
        self.partition = partition

    def __eq__(self, other):
        return (self.topic, self.partition) == (other.topic, other.partition)

    def __hash__(self):
        return hash((self.topic, self.partition))

    def __repr__(self):
        return f"TopicPartition({self.topic!r}, {self.partition})"


class _SessionContext:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc):
        return False


class _SessionFactory:
    def __init__(self):
        self.sessions: list[MagicMock] = []

    def begin(self):
        session = MagicMock(spec=AsyncSession)
        self.sessions.append(session)
        return _SessionContext(session)


class _FakeConsumer:
    """Fake ``AIOKafkaConsumer`` that replays a fixed message list."""

    instances: list["_FakeConsumer"] = []

    def __init__(self, *topics, **kwargs):
        self.topics = topics
        self.kwargs = kwargs
        self.messages: list[_Msg] = []
        self.started = False
        self.stopped = False
        self.commits: list[dict] = []
        self._fail_on_start: Exception | None = None
        _FakeConsumer.instances.append(self)

    async def start(self):
        if self._fail_on_start is not None:
            raise self._fail_on_start
        self.started = True

    async def stop(self):
        self.stopped = True

    async def commit(self, offsets):
        self.commits.append(offsets)

    def seek(self, tp, offset):
        self._rewind = offset

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        position = 0
        while position < len(self.messages):
            self._rewind = None
            yield self.messages[position]
            if self._rewind is None:
                position += 1


@pytest.fixture
def consumer_env(monkeypatch):
    """Wire the consumer loop onto fakes: ES, DB, catalog and Kafka."""
    import aiokafka
    import aiokafka.structs
    import app.core.database as database_mod
    import app.core.event_consumer as consumer_mod
    import app.services as services_mod

    built: list[_FakeConsumer] = []

    def build(*topics, **kwargs):
        consumer = _FakeConsumer(*topics, **kwargs)
        built.append(consumer)
        return consumer

    # ``run_content_sync_consumer`` imports AIOKafkaConsumer *inside* the
    # function, so the real ``aiokafka`` module attribute is the seam.
    monkeypatch.setattr(aiokafka, "AIOKafkaConsumer", build)
    monkeypatch.setattr(consumer_mod, "_reconcile_forever", AsyncMock())
    monkeypatch.setattr(aiokafka.structs, "TopicPartition", _TopicPartition)

    factory = _SessionFactory()
    monkeypatch.setattr(database_mod.DatabaseManager, "session_factory", factory, raising=False)

    attempts: dict[tuple, int] = {}

    class _Attempts:
        def __init__(self, session):
            pass

        async def bump(self, *key):
            attempts[key] = attempts.get(key, 0) + 1
            return attempts[key]

        async def clear(self, *key):
            attempts.pop(key, None)

    import app.repositories as repositories_mod

    monkeypatch.setattr(repositories_mod, "ContentEventAttemptRepository", _Attempts, raising=False)

    catalog = MagicMock()
    catalog.fetch_published = AsyncMock(return_value=[])
    catalog._fetch_detail = AsyncMock(return_value={"title": "T", "content_type": "movie"})
    catalog.aclose = AsyncMock()
    monkeypatch.setattr(services_mod, "ContentCatalogClient", MagicMock(return_value=catalog))

    es = MagicMock()
    es.index = AsyncMock()
    es.delete = AsyncMock(return_value={"result": "deleted"})

    return MagicMock(es=es, catalog=catalog, factory=factory, built=built)


def _envelope(topic: str, payload: dict, *, partition: int, offset: int) -> _Msg:
    """A Kafka message whose value is a real ``DomainEvent`` serialization.

    ``partition`` is required and keyword-only on purpose. It used to default to
    0 and no call site passed it, so every message in the suite arrived on
    partition 0 -- which meant the commit assertions were satisfied just as well
    by ``TopicPartition(msg.topic, 0)`` as by the correct
    ``TopicPartition(msg.topic, msg.partition)``. An off-by-one on partition
    means skipping or replaying events in a multi-partition topic.
    """
    from wildframe_events import DomainEvent

    event = DomainEvent(topic=topic, key=f"key:{payload.get('content_id')}", payload=payload)
    return _Msg(topic, partition, offset, event.to_json().encode("utf-8"))


class TestConsumerLoop:
    @pytest.mark.asyncio
    async def test_consumer_uses_configured_sasl_ssl_security(self, consumer_env, monkeypatch):
        monkeypatch.setenv("KAFKA_SECURITY_PROTOCOL", "SASL_SSL")
        monkeypatch.setenv("KAFKA_SASL_MECHANISM", "PLAIN")
        monkeypatch.setenv("KAFKA_SASL_USERNAME", "search-service")
        monkeypatch.setenv("KAFKA_SASL_PASSWORD", "test-password")
        monkeypatch.setenv("KAFKA_SSL_INSECURE", "true")

        await run_content_sync_consumer(consumer_env.es)

        kwargs = consumer_env.built[-1].kwargs
        assert kwargs["security_protocol"] == "SASL_SSL"
        assert kwargs["sasl_mechanism"] == "PLAIN"
        assert kwargs["sasl_plain_username"] == "search-service"
        assert kwargs["sasl_plain_password"] == "test-password"
        ssl_context = kwargs["ssl_context"]
        assert ssl_context.check_hostname is False
        assert ssl_context.verify_mode == ssl.CERT_NONE

    @pytest.mark.asyncio
    async def test_consumes_indexes_and_commits_offsets(self, consumer_env):
        import aiokafka

        content_id = str(uuid4())
        es_index, es_delete = consumer_env.es.index, consumer_env.es.delete

        def capture_first(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer.messages = [
                _envelope("content.published", {"content_id": content_id}, partition=2, offset=41),
                _envelope("content.deleted", {"content_id": content_id}, partition=5, offset=42),
            ]
            consumer_env.built.append(consumer)
            return consumer

        consumer_env.built.clear()
        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture_first)
            await run_content_sync_consumer(consumer_env.es)

        consumer = consumer_env.built[-1]
        assert consumer.started is True
        assert consumer.stopped is True
        assert consumer.kwargs["bootstrap_servers"] == "kafka:29092"
        assert consumer.kwargs["group_id"] == CONSUMER_GROUP
        assert consumer.kwargs["enable_auto_commit"] is False
        assert consumer.kwargs["auto_offset_reset"] == "earliest"
        assert consumer.topics == TOPICS

        # Offsets are committed one past the processed message, against the
        # partition that message actually arrived on -- neither is a constant.
        committed = [
            (next(iter(offsets)).topic, next(iter(offsets)).partition, list(offsets.values())[0])
            for offsets in consumer.commits
        ]
        assert committed == [
            ("content.published", 2, 42),
            ("content.deleted", 5, 43),
        ]
        assert es_index.await_count == 1
        assert es_delete.await_count == 1
        assert len(consumer_env.factory.sessions) == 2
        consumer_env.catalog.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_handler_failure_stops_the_loop_before_committing(self, consumer_env):
        """A later commit must never skip an event that was not applied."""
        content_id = str(uuid4())
        consumer_env.catalog._fetch_detail = AsyncMock(
            side_effect=RuntimeError("detail fetch exploded")
        )
        import aiokafka

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer.messages = [
                _envelope("content.published", {"content_id": content_id}, partition=1, offset=7),
            ]
            consumer_env.built.append(consumer)
            return consumer

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            await run_content_sync_consumer(consumer_env.es)  # must not raise

        consumer = consumer_env.built[-1]
        assert consumer.commits == []
        assert consumer.stopped is True
        consumer_env.es.index.assert_not_awaited()
        consumer_env.catalog.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_start_failure_is_swallowed_and_catalog_is_closed(self, consumer_env):
        import aiokafka

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer._fail_on_start = RuntimeError("broker down")
            consumer_env.built.append(consumer)
            return consumer

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            await run_content_sync_consumer(consumer_env.es)  # must not raise

        consumer = consumer_env.built[-1]
        assert consumer.started is False
        assert consumer.stopped is True
        consumer_env.catalog.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_stop_failure_does_not_mask_the_original_error(self, consumer_env):
        import aiokafka

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer._fail_on_start = RuntimeError("broker down")

            async def boom():
                raise RuntimeError("stop failed")

            consumer.stop = boom
            consumer_env.built.append(consumer)
            return consumer

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            await run_content_sync_consumer(consumer_env.es)  # must not raise

        consumer_env.catalog.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_kafka_bootstrap_is_read_from_the_environment(self, consumer_env, monkeypatch):
        import aiokafka

        monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker:19092")

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer_env.built.append(consumer)
            return consumer

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            await run_content_sync_consumer(consumer_env.es)

        assert consumer_env.built[-1].kwargs["bootstrap_servers"] == "broker:19092"

    @pytest.mark.asyncio
    async def test_missing_aiokafka_disables_the_consumer(self, consumer_env, monkeypatch):
        """Without the Kafka client installed the task must exit quietly."""
        import sys

        monkeypatch.setitem(sys.modules, "aiokafka", None)
        consumer_env.catalog.aclose.assert_not_awaited()

        await run_content_sync_consumer(consumer_env.es)  # must not raise

        assert consumer_env.built == []
        consumer_env.catalog.aclose.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_session_factory_is_a_programming_error(self, consumer_env, monkeypatch):
        """The guard fires before a broker client or catalog client is built."""
        import aiokafka
        import app.core.database as database_mod
        import app.services as services_mod

        monkeypatch.setattr(database_mod.DatabaseManager, "session_factory", None)
        catalog_factory = services_mod.ContentCatalogClient

        def capture(*topics, **kwargs):
            # Reached only if the guard is removed; the assert below then fails.
            consumer_env.built.append(_FakeConsumer(*topics, **kwargs))
            return consumer_env.built[-1]

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            with pytest.raises(AssertionError, match="session_factory not initialized"):
                await run_content_sync_consumer(consumer_env.es)

        assert consumer_env.built == []
        assert services_mod.ContentCatalogClient is catalog_factory
        consumer_env.catalog.aclose.assert_not_awaited()


class TestConsumerLoopCommitPartition:
    """The committed offset must be recorded against the partition the message
    arrived on.

    ``_envelope`` used to default ``partition`` to 0 and every call site passed
    only ``offset=``, so every message in the suite arrived on partition 0 and
    the existing commit assertion (``"content.published", 0, 42``) was equally
    satisfied by a hardcoded ``TopicPartition(msg.topic, 0)``. That mutant left
    all 398 tests green.

    Committing against the wrong partition is silent and asymmetric in a real
    multi-partition topic: an offset belonging to partition 3 recorded against
    partition 0 makes partition 0 skip ahead (events dropped, never indexed) and
    leaves partition 3 replaying from its last committed position (events
    re-applied). Nothing raises; the index is quietly wrong.
    """

    @staticmethod
    def _commits(consumer: _FakeConsumer) -> list[tuple[str, int, int]]:
        return [
            (next(iter(offsets)).topic, next(iter(offsets)).partition, list(offsets.values())[0])
            for offsets in consumer.commits
        ]

    async def _drive(self, consumer_env, messages: list[_Msg]) -> _FakeConsumer:
        import aiokafka

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer.messages = messages
            consumer_env.built.append(consumer)
            return consumer

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            await run_content_sync_consumer(consumer_env.es)  # must not raise
        return consumer_env.built[-1]

    @pytest.mark.asyncio
    async def test_a_message_on_a_high_partition_is_committed_against_that_partition(
        self, consumer_env
    ):
        content_id = str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [_envelope("content.published", {"content_id": content_id}, partition=7, offset=3)],
        )

        assert self._commits(consumer) == [("content.published", 7, 4)]

    @pytest.mark.asyncio
    async def test_each_message_is_committed_against_its_own_partition(self, consumer_env):
        """Interleaved partitions: the commit tracks the message, not the topic."""
        published, deleted = str(uuid4()), str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [
                _envelope("content.published", {"content_id": published}, partition=0, offset=0),
                _envelope("content.published", {"content_id": published}, partition=4, offset=0),
                _envelope("content.deleted", {"content_id": deleted}, partition=2, offset=11),
            ],
        )

        assert self._commits(consumer) == [
            ("content.published", 0, 1),
            ("content.published", 4, 1),
            ("content.deleted", 2, 12),
        ]

    @pytest.mark.asyncio
    async def test_a_commit_dict_holds_exactly_one_partition_the_message_arrived_on(
        self, consumer_env
    ):
        """A stray or duplicated TopicPartition in the commit map advances the
        group's position on a partition that was never consumed."""
        content_id = str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [_envelope("content.deleted", {"content_id": content_id}, partition=5, offset=42)],
        )

        assert len(consumer.commits) == 1
        offsets = consumer.commits[0]
        assert len(offsets) == 1
        (topic_partition,) = offsets
        assert (topic_partition.topic, topic_partition.partition) == ("content.deleted", 5)

    @pytest.mark.asyncio
    async def test_a_later_offset_does_not_leak_into_an_earlier_commit(self, consumer_env):
        """Offsets are per-partition, so message two's offset must not be
        committed against message one's partition."""
        first, second = str(uuid4()), str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [
                _envelope("content.published", {"content_id": first}, partition=1, offset=0),
                _envelope("content.published", {"content_id": second}, partition=1, offset=99),
            ],
        )

        assert self._commits(consumer) == [
            ("content.published", 1, 1),
            ("content.published", 1, 100),
        ]

    @pytest.mark.asyncio
    async def test_partition_zero_is_not_special_cased(self, consumer_env):
        """The assertion that kills ``TopicPartition(msg.topic, 0)`` on its own.

        One message in this class does arrive on partition 0, so a hardcoded 0
        looks right for it; this one is on partition 9, where a constant 0 would
        record the group's position against a partition that was never consumed
        and leave partition 9 replaying forever.
        """
        content_id = str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [_envelope("content.unpublished", {"content_id": content_id}, partition=9, offset=0)],
        )

        assert self._commits(consumer) == [("content.unpublished", 9, 1)]


# ----------------------------------------------------------------------
# #1114 — one bad event must not stop the loop
# ----------------------------------------------------------------------


class TestConsumerLoopPoisonResilience:
    """One malformed or unapplicable event must be skipped and the loop must
    continue; only genuine dependency failures may stop it."""

    async def _drive(self, consumer_env, messages: list[_Msg]) -> _FakeConsumer:
        import aiokafka

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer.messages = messages
            consumer_env.built.append(consumer)
            return consumer

        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(aiokafka, "AIOKafkaConsumer", capture)
            await run_content_sync_consumer(consumer_env.es)  # must not raise
        return consumer_env.built[-1]

    @staticmethod
    def _commits(consumer: _FakeConsumer) -> list[tuple[str, int, int]]:
        return [
            (next(iter(offsets)).topic, next(iter(offsets)).partition, list(offsets.values())[0])
            for offsets in consumer.commits
        ]

    @pytest.mark.asyncio
    async def test_a_malformed_event_is_skipped_and_the_loop_continues(self, consumer_env):
        """The loop-death regression: a bad payload followed by a good event —
        before #1114 the good event was never applied."""
        content_id = str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [
                _Msg("content.published", 1, 0, b"not json at all {{{"),
                _envelope("content.published", {"content_id": content_id}, partition=1, offset=1),
            ],
        )

        assert self._commits(consumer) == [("content.published", 1, 1), ("content.published", 1, 2)]
        consumer_env.es.index.assert_awaited_once()  # the good event WAS applied
        consumer_env.catalog.aclose.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_undecodable_payload_is_skipped(self, consumer_env):
        consumer = await self._drive(
            consumer_env,
            [_Msg("content.published", 0, 5, b"\xff\xfe\xfa")],
        )
        assert self._commits(consumer) == [("content.published", 0, 6)]

    @pytest.mark.asyncio
    async def test_a_missing_content_id_event_is_skipped_without_stopping(self, consumer_env):
        good = str(uuid4())
        consumer = await self._drive(
            consumer_env,
            [
                _envelope("content.published", {"no_content_id": True}, partition=3, offset=0),
                _envelope("content.published", {"content_id": good}, partition=3, offset=1),
            ],
        )
        assert self._commits(consumer) == [
            ("content.published", 3, 1),
            ("content.published", 3, 2),
        ]
        consumer_env.es.index.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_unparseable_content_id_is_skipped(self, consumer_env):
        consumer = await self._drive(
            consumer_env,
            [_envelope("content.published", {"content_id": "not-a-uuid"}, partition=2, offset=9)],
        )
        assert self._commits(consumer) == [("content.published", 2, 10)]
        consumer_env.es.index.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["http_403", "malformed_response", "oversized"])
    async def test_a_catalog_rejection_is_parked_not_lost(
        self, consumer_env, failure, caplog, monkeypatch
    ):
        """403 or a bad body: the title is recorded for reconciliation, then committed."""
        first, second = str(uuid4()), str(uuid4())

        async def get(url):
            request = httpx.Request("GET", "http://content" + url)
            if not url.endswith(first):
                return httpx.Response(200, json={"title": "T"}, request=request)
            if failure == "http_403":
                return httpx.Response(403, request=request)
            body = b"{nope" if failure == "malformed_response" else b" " * 2048
            return httpx.Response(200, content=body, request=request)

        import app.services as services_mod

        monkeypatch.setattr(services_mod, "MAX_UPSTREAM_BODY_BYTES", 1024)
        real = object.__new__(_REAL_CATALOG_CLIENT)
        real.client = MagicMock(get=get)
        consumer_env.catalog._fetch_detail = real._fetch_detail

        consumer = await self._drive(
            consumer_env,
            [
                _envelope("content.published", {"content_id": first}, partition=0, offset=0),
                _envelope("content.published", {"content_id": second}, partition=0, offset=1),
            ],
        )

        assert self._commits(consumer) == [
            ("content.published", 0, 1),
            ("content.published", 0, 2),
        ]
        parked = _parked_rows(consumer_env)
        assert [str(p["content_id"]) for p in parked] == [first]
        assert parked[0]["last_error"].startswith(failure)
        assert f"kind={failure}" in caplog.text

    @pytest.mark.asyncio
    async def test_an_es_failure_stops_the_loop_without_committing(self, consumer_env):
        """Dependency failure keeps the pre-existing invariant: no commit, loop
        stops, offset replays on restart."""
        consumer_env.es.index = AsyncMock(side_effect=RuntimeError("ES down"))
        content_id = str(uuid4())

        consumer = await self._drive(
            consumer_env,
            [
                _envelope("content.published", {"content_id": content_id}, partition=1, offset=7),
                _envelope("content.published", {"content_id": str(uuid4())}, partition=1, offset=8),
            ],
        )

        assert consumer.commits == []
        assert consumer.stopped is True
        consumer_env.catalog.aclose.assert_awaited_once()


_REAL_CATALOG_CLIENT = ContentCatalogClient


def _parked_rows(consumer_env) -> list[dict]:
    return [
        call.args[0].compile().params
        for session in consumer_env.factory.sessions
        for call in session.execute.await_args_list
        if str(call.args[0]).startswith("INSERT INTO parked_content_events")
    ]


class TestCatalogOutage:
    """A catalog 503 must neither skip a removal nor commit an unapplied event."""

    async def _drive(self, consumer_env, monkeypatch, topic: str, content_id: str):
        import aiokafka

        calls = []

        async def get(url):
            calls.append(url)
            status = 503 if len(calls) < 3 else 200
            return httpx.Response(
                status,
                json={"title": "T", "status": "archived", "content_type": "movie"},
                request=httpx.Request("GET", "http://content" + url),
            )

        real = object.__new__(_REAL_CATALOG_CLIENT)
        real.client = MagicMock(get=get)
        consumer_env.catalog._fetch_detail = real._fetch_detail
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())

        def capture(*topics, **kwargs):
            consumer = _FakeConsumer(*topics, **kwargs)
            consumer.messages = [
                _envelope(topic, {"content_id": content_id}, partition=0, offset=4)
            ]
            consumer_env.built.append(consumer)
            return consumer

        monkeypatch.setattr(aiokafka, "AIOKafkaConsumer", capture)
        await run_content_sync_consumer(consumer_env.es)
        return consumer_env.built[-1], calls

    @pytest.mark.asyncio
    async def test_unpublish_removes_the_title_even_while_the_catalog_is_down(
        self, consumer_env, monkeypatch
    ):
        deleted_before_fetch = []
        consumer_env.es.delete = AsyncMock(
            side_effect=lambda *a, **kw: deleted_before_fetch.append(True) or {"result": "deleted"}
        )

        consumer, calls = await self._drive(
            consumer_env, monkeypatch, "content.unpublished", str(uuid4())
        )

        assert deleted_before_fetch, "the hidden title stayed searchable"
        assert len(calls) == 3
        assert [list(c.values()) for c in consumer.commits] == [[5]]

    @pytest.mark.asyncio
    async def test_a_transient_failure_is_retried_not_committed(self, consumer_env, monkeypatch):
        consumer, calls = await self._drive(
            consumer_env, monkeypatch, "content.published", str(uuid4())
        )

        assert len(calls) == 3, "the event was committed without being applied"
        assert [list(c.values()) for c in consumer.commits] == [[5]]
        consumer_env.es.delete.assert_awaited()


@pytest.mark.asyncio
async def test_one_failing_title_does_not_block_a_later_unpublish(consumer_env, monkeypatch):
    """Title A always 5xxes; title B is unpublished behind it on the same partition."""
    import aiokafka

    from app.services import CatalogUnavailable

    bad, hidden = str(uuid4()), str(uuid4())
    calls = []

    async def fetch(content_id):
        calls.append(content_id)
        assert len(calls) < 50, "title A is retried without limit"
        if content_id == bad:
            raise CatalogUnavailable("500")
        return {"title": "B", "status": "archived"}

    consumer_env.catalog._fetch_detail = fetch
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    def capture(*topics, **kwargs):
        consumer = _FakeConsumer(*topics, **kwargs)
        consumer.messages = [
            _envelope("content.unpublished", {"content_id": bad}, partition=0, offset=0),
            _envelope("content.unpublished", {"content_id": hidden}, partition=0, offset=1),
        ]
        consumer_env.built.append(consumer)
        return consumer

    monkeypatch.setattr(aiokafka, "AIOKafkaConsumer", capture)
    await run_content_sync_consumer(consumer_env.es)

    removed = [str(c) for c in consumer_env.es.delete.await_args_list]
    assert any(hidden in c for c in removed), "title B stayed searchable"
    assert [list(c.values()) for c in consumer_env.built[-1].commits] == [[1], [2]]
    parked = [
        call.args[0].compile().params
        for session in consumer_env.factory.sessions
        for call in session.execute.await_args_list
        if str(call.args[0]).startswith("INSERT INTO parked_content_events")
    ]
    assert [str(p["content_id"]) for p in parked] == [bad]


class _PartitionedConsumer(_FakeConsumer):
    """Like a broker: partitions are served in turn, a seek rewinds only its own."""

    def seek(self, tp, offset):
        self._positions[tp.partition] = next(
            i for i, m in enumerate(self._logs[tp.partition]) if m.offset == offset
        )

    async def _iterate(self):
        self._logs = {}
        for msg in self.messages:
            self._logs.setdefault(msg.partition, []).append(msg)
        self._positions = dict.fromkeys(self._logs, 0)
        while any(self._positions[p] < len(log) for p, log in self._logs.items()):
            for partition, log in self._logs.items():
                position = self._positions[partition]
                if position < len(log):
                    self._positions[partition] = position + 1
                    yield log[position]


async def _run_messages(monkeypatch, consumer_env, messages, cls=_PartitionedConsumer):
    import aiokafka

    def capture(*topics, **kwargs):
        consumer = cls(*topics, **kwargs)
        consumer.messages = messages
        consumer_env.built.append(consumer)
        return consumer

    monkeypatch.setattr(aiokafka, "AIOKafkaConsumer", capture)
    await run_content_sync_consumer(consumer_env.es)
    return consumer_env.built[-1]


@pytest.mark.asyncio
async def test_successes_on_another_partition_do_not_reset_the_retry_count(
    consumer_env, monkeypatch
):
    from app.services import CatalogUnavailable

    bad = str(uuid4())
    calls = []

    async def fetch(content_id):
        if content_id == bad:
            calls.append(content_id)
            assert len(calls) <= 5, "the retry count is shared between partitions"
            raise CatalogUnavailable("500")
        return {"title": "T"}

    consumer_env.catalog._fetch_detail = fetch
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    messages = [_envelope("content.published", {"content_id": bad}, partition=0, offset=0)]
    messages += [
        _envelope("content.published", {"content_id": str(uuid4())}, partition=1, offset=i)
        for i in range(20)
    ]

    await _run_messages(monkeypatch, consumer_env, messages)

    assert len(calls) == 5
    assert [str(p["content_id"]) for p in _parked_rows(consumer_env)] == [bad]


@pytest.mark.asyncio
async def test_the_retry_count_survives_a_consumer_restart(consumer_env, monkeypatch):
    from app.services import CatalogUnavailable

    consumer_env.catalog._fetch_detail = AsyncMock(side_effect=CatalogUnavailable("500"))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    message = _envelope("content.published", {"content_id": str(uuid4())}, partition=0, offset=3)

    class Restarted(_FakeConsumer):
        def seek(self, tp, offset):
            if consumer_env.catalog._fetch_detail.await_count == 3:
                raise RuntimeError("process killed")
            super().seek(tp, offset)

    await _run_messages(monkeypatch, consumer_env, [message], cls=Restarted)
    second = await _run_messages(monkeypatch, consumer_env, [message])

    assert consumer_env.catalog._fetch_detail.await_count == 5
    assert [list(c.values()) for c in second.commits] == [[4]]


@pytest.mark.asyncio
async def test_parking_raises_the_gauges_even_if_the_consumer_then_dies(consumer_env, monkeypatch):
    from app.core import event_consumer as mod
    from app.services import CatalogFetchError

    mod.EVENTS_PARKED.set(0)
    consumer_env.catalog._fetch_detail = AsyncMock(side_effect=CatalogFetchError("403"))
    consumer_env.es.index = AsyncMock()
    consumer = await _run_messages(
        monkeypatch,
        consumer_env,
        [_envelope("content.published", {"content_id": str(uuid4())}, partition=0, offset=0)],
    )

    assert consumer.stopped is True
    assert mod.EVENTS_PARKED._value.get() == 1
    assert mod.EVENTS_OLDEST_PARKED._value.get() > 0
