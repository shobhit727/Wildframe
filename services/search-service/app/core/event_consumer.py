"""Kafka consumer keeping the search index in sync with the catalog.

content-service publishes lifecycle events (published / unpublished /
deleted). This consumer applies them incrementally to Elasticsearch via
SearchService.index_content / delete_content, so search reflects new
titles without waiting for a manual reindex (startup warm-up and the
reindex endpoint remain the backstop / rebuild path).

At-least-once: index_content is an upsert and delete_content is
idempotent (404-tolerant), so redelivery is harmless.
"""

import asyncio
import logging
import os
import ssl
from datetime import UTC
from typing import Any
from uuid import UUID

from prometheus_client import Counter, Gauge

logger = logging.getLogger(__name__)

CONSUMER_GROUP = "search-service"
TOPICS = ("content.published", "content.deleted", "content.unpublished")
# Longest pause between retries of an event while the catalog is unavailable.
MAX_RETRY_DELAY_SECONDS = 30.0
# Failed attempts on one message before it is parked, so one title cannot block its
# partition (and with it every later removal).
MAX_EVENT_ATTEMPTS = 5
RECONCILE_INTERVAL_SECONDS = 60.0

EVENTS_PARKED_TOTAL = Counter(
    "search_content_events_parked_total", "Content events parked after repeated failures"
)
EVENTS_PARKED = Gauge("search_content_events_waiting", "Titles still waiting for reconciliation")
# A time, not an age: the age keeps growing even if this process stops updating it.
EVENTS_OLDEST_PARKED = Gauge(
    "search_content_events_oldest_parked_timestamp_seconds",
    "When the longest-waiting parked title was first parked (0 when none)",
)


def _content_id(event) -> UUID | None:
    try:
        return UUID(str(event.get("payload", event)["content_id"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


async def _handle(catalog, search_service, event: dict) -> None:
    """Apply one content event to the index.

    Removal happens without the catalog. Publish re-reads the catalog and indexes only if the
    title is still published. Errors are raised, so the caller can retry or park the event.
    """
    topic = event.get("topic")
    payload = event.get("payload", event)
    content_id = payload.get("content_id")
    if not content_id:
        logger.warning("content event without content_id: %s", topic)
        return

    if topic in ("content.published", "content.unpublished"):
        from app.services import CatalogContentGone, content_to_doc

        # A removal must not depend on the catalog being reachable: take the
        # document out first, then re-add it below only if the catalog says the
        # title is published now (published and unpublished are different
        # topics, so an OLDER unpublish can arrive after a newer publish).
        if topic == "content.unpublished":
            await search_service.delete_content(UUID(content_id))

        # The event only says "this happened at some point". Redelivery, a
        # rebalance or cross-topic reordering can hand it to us late, so
        # converge on the catalog's current state instead of trusting it.
        try:
            detail = await catalog._fetch_detail(content_id)
        except CatalogContentGone:
            await search_service.delete_content(UUID(content_id))
            logger.info("content %s no longer exists; removed from index", content_id)
            return
        if detail.get("status", "published") != "published" or detail.get("deleted_at"):
            await search_service.delete_content(UUID(content_id))
            logger.info(
                "content %s is %s, not published; removed from index",
                content_id,
                "deleted" if detail.get("deleted_at") else detail.get("status"),
            )
            return

        doc = content_to_doc(detail)
        await search_service.index_content(
            UUID(content_id),
            title=doc.get("title", ""),
            description=doc.get("description", ""),
            content_type=doc.get("content_type", "movie"),
            **{
                k: v
                for k, v in doc.items()
                if k not in ("title", "description", "content_type", "id")
            },
        )
        logger.info("indexed published content %s (%s event)", content_id, topic.split(".")[1])
    elif topic == "content.deleted":
        await search_service.delete_content(UUID(content_id))
        logger.info("removed deleted content %s", content_id)
    else:
        logger.debug("ignoring topic %s", topic)


async def _reconcile_parked(catalog, es_client, factory) -> None:
    """Apply the catalog's current state to every parked title; keep the failures."""
    from app.repositories import (
        ParkedContentEventRepository,
        SearchIndexRepository,
        SearchQueryRepository,
    )
    from app.services import SearchService

    async def _publish_oldest() -> None:
        async with factory.begin() as session:
            oldest = await ParkedContentEventRepository(session).oldest()
        EVENTS_OLDEST_PARKED.set(oldest.replace(tzinfo=UTC).timestamp() if oldest else 0)

    async with factory.begin() as session:
        parked = await ParkedContentEventRepository(session).list_all()
    # Before the pass too: a hanging catalog must not delay what alerts read.
    EVENTS_PARKED.set(len(parked))
    await _publish_oldest()
    remaining = len(parked)
    for content_id, parked_at in parked:
        try:
            async with factory.begin() as session:
                service = SearchService(
                    es_client=es_client,
                    query_repo=SearchQueryRepository(session),
                    index_repo=SearchIndexRepository(session),
                )
                event = {"topic": "content.published", "content_id": str(content_id)}
                await _handle(catalog, service, event)
                await ParkedContentEventRepository(session).resolve(content_id, parked_at)
            remaining -= 1
        except Exception as exc:  # noqa: BLE001 - one bad title must not stop the rest
            logger.warning("content %s still cannot be reconciled: %s", content_id, exc)
    EVENTS_PARKED.set(remaining)
    await _publish_oldest()


# Runs the parked-title pass forever, one pass every RECONCILE_INTERVAL_SECONDS.
# A failed pass is logged and the next one runs.
async def _reconcile_forever(catalog, es_client, factory) -> None:
    while True:
        try:
            await _reconcile_parked(catalog, es_client, factory)
        except Exception:  # noqa: BLE001 - retried on the next tick
            logger.exception("parked content reconciliation failed")
        await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)


async def run_parked_reconciler(es_client) -> None:
    """Retry parked titles. Its own task: it must outlive the Kafka consumer."""
    from app.core.database import DatabaseManager
    from app.services import ContentCatalogClient

    catalog = ContentCatalogClient()
    try:
        await _reconcile_forever(catalog, es_client, DatabaseManager.session_factory)
    finally:
        await catalog.aclose()


async def _park(es_client, factory, content_id: UUID, msg, error: str) -> None:
    """Hide the title (it may have been unpublished) and record it durably.

    The caller commits the offset afterwards: if either write fails, nothing is
    committed and the event replays.
    """
    from app.repositories import (
        ContentEventAttemptRepository,
        ParkedContentEventRepository,
        SearchIndexRepository,
        SearchQueryRepository,
    )
    from app.services import SearchService

    async with factory.begin() as session:
        await SearchService(
            es_client=es_client,
            query_repo=SearchQueryRepository(session),
            index_repo=SearchIndexRepository(session),
        ).delete_content(content_id)
        await ParkedContentEventRepository(session).park(content_id, msg.topic, error)
        await ContentEventAttemptRepository(session).clear(msg.topic, msg.partition, msg.offset)
    EVENTS_PARKED_TOTAL.inc()
    # Raised here as well, so alerts do not wait for the reconciler.
    EVENTS_PARKED.inc()
    if not EVENTS_OLDEST_PARKED._value.get():
        EVENTS_OLDEST_PARKED.set_to_current_time()


def _kafka_consumer_options() -> dict:
    """Connection options for the Kafka consumer, from the KAFKA_* variables: protocol, client id,
    login and TLS."""
    security_protocol = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    options: dict[str, Any] = {
        "security_protocol": security_protocol,
        "client_id": os.getenv("KAFKA_CLIENT_ID", "search-service"),
    }
    sasl_mechanism = os.getenv("KAFKA_SASL_MECHANISM")
    sasl_username = os.getenv("KAFKA_SASL_USERNAME")
    sasl_password = os.getenv("KAFKA_SASL_PASSWORD")
    if sasl_mechanism:
        options["sasl_mechanism"] = sasl_mechanism
    if sasl_username:
        options["sasl_plain_username"] = sasl_username
    if sasl_password:
        options["sasl_plain_password"] = sasl_password

    ca_location = os.getenv("KAFKA_SSL_CA_LOCATION")
    if ca_location:
        options["ssl_context"] = ssl.create_default_context(cafile=ca_location)
    elif security_protocol in ("SSL", "SASL_SSL") and os.getenv(
        "KAFKA_SSL_INSECURE", "false"
    ).lower() not in ("false", "0", "no"):
        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        options["ssl_context"] = ssl_context
    return options


async def run_content_sync_consumer(es_client) -> None:
    """Long-running consumer task. Exits quietly when Kafka is unreachable."""
    bootstrap = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092")
    try:
        from aiokafka import AIOKafkaConsumer
    except ImportError:  # pragma: no cover
        logger.warning("aiokafka not installed; content sync consumer disabled")
        return

    from app.core.database import DatabaseManager
    from app.repositories import (
        ContentEventAttemptRepository,
        SearchIndexRepository,
        SearchQueryRepository,
    )
    from app.services import (
        CatalogFetchError,
        CatalogUnavailable,
        ContentCatalogClient,
        SearchService,
    )

    factory = DatabaseManager.session_factory
    assert factory is not None, "DatabaseManager.session_factory not initialized"
    catalog = ContentCatalogClient()

    consumer = AIOKafkaConsumer(
        *TOPICS,
        bootstrap_servers=bootstrap,
        group_id=CONSUMER_GROUP,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        **_kafka_consumer_options(),
    )
    try:
        await consumer.start()
        logger.info("content sync consumer started (%s) on %s", bootstrap, TOPICS)
        async for msg in consumer:
            from aiokafka.structs import TopicPartition

            # Per-message boundary (#1114): one poison event or transient
            # dependency failure must not terminate indexing for the lifetime
            # of the process. The message is skipped (committed) only when it
            # is malformed or the event was rejected as unapplicable --
            # redelivery cannot help either class. Any other failure is NOT
            # committed: the loop stops so the offset replays on restart,
            # preserving the invariant that a commit never skips an unapplied
            # event.
            try:
                import json

                event = json.loads(msg.value.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                logger.error(
                    "skipping malformed event (unparseable) topic=%s partition=%s offset=%s",
                    msg.topic,
                    msg.partition,
                    msg.offset,
                )
                await consumer.commit({TopicPartition(msg.topic, msg.partition): msg.offset + 1})
                continue

            try:
                async with factory.begin() as session:
                    search_service = SearchService(
                        es_client=es_client,
                        query_repo=SearchQueryRepository(session),
                        index_repo=SearchIndexRepository(session),
                    )
                    await _handle(catalog, search_service, event)
                    await ContentEventAttemptRepository(session).clear(
                        msg.topic, msg.partition, msg.offset
                    )
            except CatalogUnavailable as exc:
                tp = TopicPartition(msg.topic, msg.partition)
                # Counted per message: other partitions' successes must not reset it.
                async with factory.begin() as session:
                    attempts = await ContentEventAttemptRepository(session).bump(
                        msg.topic, msg.partition, msg.offset
                    )
                if attempts < MAX_EVENT_ATTEMPTS:
                    # Transient: do not commit. Rewind and try again; polling
                    # continues, so the group membership is kept.
                    logger.warning(
                        "catalog unavailable, retrying topic=%s partition=%s offset=%s: %s",
                        msg.topic,
                        msg.partition,
                        msg.offset,
                        exc,
                    )
                    consumer.seek(tp, msg.offset)
                    await asyncio.sleep(min(2.0 ** (attempts - 1), MAX_RETRY_DELAY_SECONDS))
                    continue
                content_id = _content_id(event)
                if content_id is not None:
                    await _park(es_client, factory, content_id, msg, f"unavailable: {exc}")
                logger.error(
                    "parked content %s kind=unavailable after %d attempts "
                    "topic=%s partition=%s offset=%s: %s",
                    content_id,
                    attempts,
                    msg.topic,
                    msg.partition,
                    msg.offset,
                    exc,
                )
                await consumer.commit({tp: msg.offset + 1})
                continue
            except (CatalogFetchError, ValueError) as exc:
                # Retrying now cannot help. A title with a usable id is parked
                # (the reconciler recovers it once the cause is fixed); only an
                # event without one is dropped.
                kind = getattr(exc, "kind", "invalid_data")
                content_id = _content_id(event)
                if content_id is not None:
                    await _park(es_client, factory, content_id, msg, f"{kind}: {exc}")
                logger.error(
                    "%s kind=%s topic=%s partition=%s offset=%s: %s",
                    f"parked content {content_id}" if content_id else "skipping unapplicable event",
                    kind,
                    msg.topic,
                    msg.partition,
                    msg.offset,
                    exc,
                )
                await consumer.commit({TopicPartition(msg.topic, msg.partition): msg.offset + 1})
                continue
            # Stop on failure: a later commit must never skip an unapplied event.
            await consumer.commit({TopicPartition(msg.topic, msg.partition): msg.offset + 1})
    except Exception:  # noqa: BLE001
        logger.exception("content sync consumer stopped")
    finally:
        try:
            await consumer.stop()
        except Exception:  # noqa: BLE001
            pass
        if catalog is not None:
            await catalog.aclose()
