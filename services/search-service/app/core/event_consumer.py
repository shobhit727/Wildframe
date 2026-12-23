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
from typing import Any

logger = logging.getLogger(__name__)

CONSUMER_GROUP = "search-service"
TOPICS = ("content.published", "content.deleted", "content.unpublished")
# Longest pause between retries of an event while the catalog is unavailable.
MAX_RETRY_DELAY_SECONDS = 30.0


async def _handle(catalog, search_service, event: dict) -> None:
    from uuid import UUID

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


def _kafka_consumer_options() -> dict:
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
    from app.repositories import SearchIndexRepository, SearchQueryRepository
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
        retry_delay = 1.0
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
            except CatalogUnavailable as exc:
                # Transient: never commit. Rewind to this offset and try again;
                # polling continues, so the group membership is kept.
                logger.warning(
                    "catalog unavailable, retrying topic=%s partition=%s offset=%s: %s",
                    msg.topic,
                    msg.partition,
                    msg.offset,
                    exc,
                )
                consumer.seek(TopicPartition(msg.topic, msg.partition), msg.offset)
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, MAX_RETRY_DELAY_SECONDS)
                continue
            except (CatalogFetchError, ValueError) as exc:
                # Rejected event: missing content_id (ValueError from UUID)
                # or a catalog response the domain rejects. Retrying cannot
                # succeed while the event stays in the log; skip it.
                logger.error(
                    "skipping unapplicable event topic=%s partition=%s offset=%s: %s",
                    msg.topic,
                    msg.partition,
                    msg.offset,
                    exc,
                )
                await consumer.commit({TopicPartition(msg.topic, msg.partition): msg.offset + 1})
                continue
            # Stop on failure: a later commit must never skip an unapplied event.
            retry_delay = 1.0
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
