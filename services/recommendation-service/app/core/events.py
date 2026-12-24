"""Event-bus subscriber for recommendation-service.

Consumes content lifecycle events so stored recommendation rows never
reference content that no longer exists or is no longer published (#228):

- ``content.deleted`` — drop every stored recommendation for the content.
- ``content.unpublished`` — same: the row must not be served to anyone.

The subscriber behind the ``EventSubscriber`` port is selected via
``settings.EVENT_PUBLISHER``: in-memory for dev/test, Kafka in production.
Deliveries are deduplicated (``RedisDeduplicationStore``) so retries can
never double-process an event; a duplicate delivery is a no-op because
deleting already-absent rows is a no-op.
"""

import logging
from contextlib import suppress
from uuid import UUID

from wildframe_events import DomainEvent, EventSubscriber, InMemoryEventSubscriber
from wildframe_events.subscriber import KafkaEventSubscriber, RedisDeduplicationStore

from app.core.database import DatabaseManager
from app.core.settings import settings
from app.repositories import RecommendationRepository
from app.services import _cache_invalidate

logger = logging.getLogger(__name__)

_subscriber: EventSubscriber | None = None


async def _handle_content_gone(event: DomainEvent, action: str) -> None:
    """Evict every stored recommendation for a deleted/unpublished title.

    Idempotent by construction: deleting rows that do not exist is a no-op,
    and the subscriber dedups at the event level (key
    ``deleted:{content_id}`` / ``unpublished:{content_id}``).
    """
    content_id = event.payload.get("content_id")
    if not content_id:
        logger.warning("dropping %s event without content_id: %s", action, event.event_id)
        return
    try:
        content_uuid = UUID(content_id)
    except (ValueError, TypeError):
        logger.warning("dropping %s event with invalid content_id=%r", action, content_id)
        return
    factory = DatabaseManager.session_factory
    if factory is None:
        logger.warning("database not initialized; skipping %s eviction", action)
        return
    async with factory() as session:
        users = await RecommendationRepository(session).delete_for_content(content_uuid)
        await session.commit()
    for user_id in users:
        await _cache_invalidate(user_id)
    logger.info("content %s %s -> affected_users=%s", content_id, action, len(users))


async def _handle_content_deleted(event: DomainEvent) -> None:
    await _handle_content_gone(event, "deleted")


async def _handle_content_unpublished(event: DomainEvent) -> None:
    await _handle_content_gone(event, "unpublished")


async def _handle_billing_subscription_change(event: DomainEvent) -> None:
    """Evict user recommendations on subscription lifecycle changes.

    When a subscription is created, updated, or cancelled, the user's
    entitlements may change, so we invalidate their cached recommendations
    to force regeneration with the new access level.
    """
    user_id = event.payload.get("user_id")
    if not user_id:
        logger.warning("dropping billing event %s without user_id: %s", event.topic, event.event_id)
        return
    try:
        user_uuid = UUID(user_id)
    except (ValueError, TypeError):
        logger.warning("dropping billing event %s with invalid user_id=%r", event.topic, user_id)
        return
    factory = DatabaseManager.session_factory
    if factory is None:
        logger.warning("database not initialized; skipping billing eviction")
        return
    async with factory() as session:
        await RecommendationRepository(session).clear_for_user(user_uuid)
        await session.commit()
    # Invalidate Redis cache as well (#456)
    await _cache_invalidate(user_uuid)
    logger.info(
        "billing event %s for user %s -> cleared recommendations",
        event.topic,
        user_id,
    )


def get_event_subscriber() -> EventSubscriber:
    """Return the process-wide subscriber selected by ``EVENT_PUBLISHER``."""
    global _subscriber
    if _subscriber is None:
        if settings.EVENT_PUBLISHER == "kafka":
            from wildframe_events import KafkaEventPublisher

            dedup_store = None
            try:
                dedup_store = RedisDeduplicationStore(
                    redis_url=settings.REDIS_URL,
                    key_prefix="wf:dedup:rec",
                    socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
                    socket_connect_timeout=settings.REDIS_SOCKET_CONNECT_TIMEOUT,
                )
            except Exception:
                logger.exception("failed to build Redis dedup store; dedup disabled")
            bootstrap_servers = settings.KAFKA_BOOTSTRAP_SERVERS
            if not bootstrap_servers:
                raise RuntimeError("KAFKA_BOOTSTRAP_SERVERS is not configured")
            _subscriber = KafkaEventSubscriber(
                bootstrap_servers=bootstrap_servers,
                group_id=settings.KAFKA_CONSUMER_GROUP,
                client_id=settings.KAFKA_CONSUMER_GROUP,
                dedup_store=dedup_store,
                dlq_publisher=KafkaEventPublisher(
                    bootstrap_servers=bootstrap_servers,
                    client_id=f"{settings.KAFKA_CONSUMER_GROUP}-dlq",
                ),
            )
            logger.info("event subscriber: kafka (%s)", bootstrap_servers)
        else:
            _subscriber = InMemoryEventSubscriber()
            logger.info("event subscriber: in-memory")
    return _subscriber


def reset_event_subscriber() -> None:
    """Drop the cached subscriber (test seam)."""
    global _subscriber
    _subscriber = None


async def start_event_subscriber() -> None:
    """Register handlers and start consuming (tolerant of failures)."""
    try:
        subscriber = get_event_subscriber()
        await subscriber.subscribe("content.deleted", _handle_content_deleted)
        await subscriber.subscribe("content.unpublished", _handle_content_unpublished)
        await subscriber.subscribe(
            "billing.subscription.created", _handle_billing_subscription_change
        )
        await subscriber.subscribe(
            "billing.subscription.updated", _handle_billing_subscription_change
        )
        await subscriber.subscribe(
            "billing.subscription.cancelled", _handle_billing_subscription_change
        )
        await subscriber.start()
    except Exception:
        logger.exception("event subscriber failed to start; rows stay fresh via regeneration")


async def stop_event_subscriber() -> None:
    """Stop the subscriber if it is running."""
    if _subscriber is not None:
        with suppress(Exception):
            await _subscriber.stop()
