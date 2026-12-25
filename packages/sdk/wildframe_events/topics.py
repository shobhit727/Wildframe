"""Canonical topic names for the Wildframe event backbone.

Every topic is a string constant. Producing services emit to the topic;
consuming services subscribe. Topic names use dot-notation grouping:
  <domain>.<action>

Idempotency: every event carries an ``idempotency_key`` derived from
the domain entity's identity (e.g. ``billing.payout.accrued`` uses
``payout:{creator_id}:{cycle_start}``). Retried events with the same
key are deduplicated at the consumer.

Ordering: within a partition key (typically the entity ID), events are
strictly ordered. Cross-key ordering is not guaranteed. Partition keys
are set via the event ``key`` field (see :class:`wildframe_events.event.DomainEvent`).

Retry strategy: exponential backoff with jitter, max 3 attempts before
DLQ. Non-retryable errors (e.g. virus_detected) fail immediately.

DLQ: ``<topic>.dlq`` — every stuck event lands here with its error
context, never in a black hole. The DLQ payload includes the original
envelope, error type/message, attempt count, and consumer group. See
:mod:`wildframe_events.subscriber` for the quarantine contract.

Schema evolution: events are versioned via the ``schema_version`` field
(default 1). Consumers MUST handle missing optional fields gracefully
and MUST reject events with a schema_version they do not understand
(:class:`wildframe_events.event.SchemaVersionError`). Breaking changes
require a new topic name (e.g. ``content.published.v2``), never a
schema_version bump on the same topic.

Least-privilege ACL: use :func:`topic_acl` to generate the produce/
consume permission matrix for each service role. Services should only
be granted the topics they actually need.
"""

from __future__ import annotations

from typing import Dict, List, Set


class Topic:
    """Canonical Kafka topic names for all Wildframe domain events."""

    # -----------------------------------------------------------------------
    # Content domain (producer: uploads-service, media-pipeline, content-service)
    # -----------------------------------------------------------------------

    #: Emitted when an upload session completes and the file is stored.
    #: Producer: uploads-service. Consumers: media-pipeline, content-service.
    #: Idempotency key: ``upload:{upload_session_id}``
    CONTENT_UPLOADED = "content.uploaded"

    #: An upload was aborted or timed out.
    #: Producer: uploads-service. Consumers: content-service (cleanup).
    #: Idempotency key: ``upload:aborted:{upload_session_id}``
    CONTENT_UPLOAD_ABORTED = "content.uploaded.aborted"

    #: Virus scan result (pass or fail). If fail, pipeline halts immediately.
    #: Producer: media-pipeline. Consumers: moderation-service, notification-service.
    #: Idempotency key: ``scan:{pipeline_job_id}``
    CONTENT_SCANNED = "content.scanned"

    #: Technical metadata (resolution, codec, duration) extracted.
    #: Producer: media-pipeline. Consumers: content-service, search-service.
    #: Idempotency key: ``metadata:{pipeline_job_id}``
    CONTENT_METADATA_EXTRACTED = "content.metadata_extracted"

    #: Encoding complete (all bitrates + HLS/DASH packages).
    #: Producer: media-pipeline. Consumers: streaming-service, content-service.
    #: Idempotency key: ``encoded:{pipeline_job_id}``
    CONTENT_ENCODED = "content.encoded"

    #: Content is packaged (HLS + DASH) and uploaded to object storage.
    #: Producer: media-pipeline. Consumers: streaming-service, content-service.
    #: Idempotency key: ``packaged:{pipeline_job_id}``
    CONTENT_PACKAGED = "content.packaged"

    #: Content is published and available for discovery/playback.
    #: Producer: content-service. Consumers: search-service, recommendation-service,
    #:   notification-service, analytics-service.
    #: Idempotency key: ``published:{content_id}``
    CONTENT_PUBLISHED = "content.published"

    #: Content was removed (admin delete). Consumers must drop the document
    #: from their indexes/stores. A re-delivery must be a no-op.
    #: Producer: content-service. Consumers: search-service, recommendation-service.
    #: Idempotency key: ``deleted:{content_id}``
    CONTENT_DELETED = "content.deleted"

    #: Published content was unpublished/archived and must no longer be
    #: discoverable or searchable.
    #: Producer: content-service. Consumers: search-service, recommendation-service.
    #: Idempotency key: ``unpublished:{content_id}``
    CONTENT_UNPUBLISHED = "content.unpublished"

    #: Pipeline failed irrecoverably (virus detected, encoding error, etc.).
    #: Producer: media-pipeline. Consumers: notification-service, content-service.
    #: Idempotency key: ``failed:{pipeline_job_id}``
    CONTENT_PIPELINE_FAILED = "content.pipeline.failed"

    # -----------------------------------------------------------------------
    # Billing domain (producer: billing-service)
    # -----------------------------------------------------------------------

    #: New subscription created (AVOD→SVOD upgrade).
    #: Producer: billing-service (via Stripe webhook). Consumers: user-service,
    #:   notification-service, analytics-service, creators-service.
    #: Idempotency key: ``sub:created:{stripe_customer_id}``
    BILLING_SUBSCRIPTION_CREATED = "billing.subscription.created"

    #: Subscription updated (tier change, payment method change).
    #: Producer: billing-service. Consumers: user-service, notification-service.
    #: Idempotency key: ``sub:updated:{subscription_id}:{updated_at}``
    BILLING_SUBSCRIPTION_UPDATED = "billing.subscription.updated"

    #: Subscription cancelled (SVOD→AVOD).
    #: Producer: billing-service. Consumers: user-service, notification-service,
    #:   analytics-service.
    #: Idempotency key: ``sub:cancelled:{subscription_id}``
    BILLING_SUBSCRIPTION_CANCELLED = "billing.subscription.cancelled"

    #: Stripe Checkout Session created (pending payment).
    #: Producer: billing-service. Consumers: analytics-service.
    #: Idempotency key: ``checkout:{stripe_session_id}``
    BILLING_CHECKOUT_SESSION_CREATED = "billing.checkout.session.created"

    #: Creator payout accrued (earned but not yet transferred).
    #: Producer: billing-service (accrue_payout). Consumers: creators-service.
    #: Idempotency key: the payout's idempotency_key
    BILLING_PAYOUT_ACCRUED = "billing.payout.accrued"

    #: Creator payout transferred via Stripe Connect.
    #: Producer: billing-service. Consumers: creators-service, notification-service.
    #: Idempotency key: the payout's idempotency_key
    BILLING_PAYOUT_TRANSFERRED = "billing.payout.transferred"

    # -----------------------------------------------------------------------
    # Creator domain (producer: creators-service)
    # -----------------------------------------------------------------------

    #: Creator onboarded (profile created, Stripe Connect initiated).
    #: Producer: creators-service. Consumers: billing-service, notification-service.
    #: Idempotency key: ``creator:onboarded:{creator_id}``
    CREATOR_ONBOARDED = "creator.onboarded"

    #: A milestone was reached (tranche eligible for release).
    #: Producer: creators-service. Consumers: billing-service, notification-service.
    #: Idempotency key: ``milestone:{milestone_id}:{tranche_number}``
    CREATOR_MILESTONE_REACHED = "creator.milestone.reached"

    #: A creator's living-wage floor was adjusted (quarterly review).
    #: Producer: creators-service. Consumers: billing-service, analytics-service.
    #: Idempotency key: ``floor:{creator_id}:{effective_date}``
    CREATOR_FLOOR_ADJUSTED = "creator.floor.adjusted"

    #: Creator suspended (3 active strikes).
    #: Producer: moderation-service. Consumers: billing-service, content-service,
    #:   notification-service, creators-service.
    #: Idempotency key: ``suspended:{creator_id}``
    CREATOR_SUSPENDED = "creator.suspended"

    # -----------------------------------------------------------------------
    # Moderation domain (producer: moderation-service)
    # -----------------------------------------------------------------------

    #: Content flagged for review.
    #: Producer: moderation-service. Consumers: notification-service, analytics-service.
    #: Idempotency key: ``flagged:{flag_id}``
    MODERATION_FLAGGED = "moderation.flagged"

    #: Moderation decision made (approve/reject/escalate).
    #: Producer: moderation-service. Consumers: notification-service, creators-service,
    #:   analytics-service, content-service.
    #: Idempotency key: ``decision:{decision_id}``
    MODERATION_DECISION_MADE = "moderation.decision_made"

    #: A new user registered. Producer: auth-service. Consumers: user-service
    #:   (provisions the default profile), notification-service (welcome).
    #: Idempotency key: ``registered:{user_id}``
    USER_REGISTERED = "user.registered"

    #: A user account's moderation status changed (suspend/ban/activate).
    #: Producer: admin-service. Consumers: auth-service (enforces at login).
    #: Partition key: ``moderated:{user_id}``; event_id identifies each change.
    USER_MODERATED = "user.moderated"

    # Account deletion (docs/runbooks/account-deletion.md)
    USER_DELETION_REQUESTED = "user.deletion_requested"

    USER_DATA_ERASED = "user.data_erased"

    # -----------------------------------------------------------------------
    # Dead-letter topics
    # -----------------------------------------------------------------------

    #: DLQ for any event that exhausted retries.
    #: Every service that consumes events also produces to its DLQ on failure.
    #: Convention: ``<original_topic>.dlq``
    DLQ_SUFFIX = ".dlq"


# ---------------------------------------------------------------------------
# Topic metadata — for documentation, validation, and tooling
# ---------------------------------------------------------------------------

TOPIC_METADATA = {
    Topic.CONTENT_UPLOADED: {
        "producer": "uploads-service",
        "consumers": ["media-pipeline", "content-service"],
        "idempotency_key_pattern": "upload:{upload_session_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3, base=1s, cap=60s)",
    },
    Topic.CONTENT_UPLOAD_ABORTED: {
        "producer": "uploads-service",
        "consumers": ["content-service"],
        "idempotency_key_pattern": "upload:aborted:{upload_session_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_SCANNED: {
        "producer": "media-pipeline",
        "consumers": ["moderation-service", "notification-service"],
        "idempotency_key_pattern": "scan:{pipeline_job_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
        "non_retryable": ["virus_detected"],
    },
    Topic.CONTENT_METADATA_EXTRACTED: {
        "producer": "media-pipeline",
        "consumers": ["content-service", "search-service"],
        "idempotency_key_pattern": "metadata:{pipeline_job_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_ENCODED: {
        "producer": "media-pipeline",
        "consumers": ["streaming-service", "content-service"],
        "idempotency_key_pattern": "encoded:{pipeline_job_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_PACKAGED: {
        "producer": "media-pipeline",
        "consumers": ["streaming-service", "content-service"],
        "idempotency_key_pattern": "packaged:{pipeline_job_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_PUBLISHED: {
        "producer": "content-service",
        "consumers": [
            "search-service",
            "recommendation-service",
            "notification-service",
            "analytics-service",
        ],
        "idempotency_key_pattern": "published:{content_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_DELETED: {
        "producer": "content-service",
        "consumers": ["search-service", "recommendation-service"],
        "idempotency_key_pattern": "deleted:{content_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_UNPUBLISHED: {
        "producer": "content-service",
        "consumers": ["search-service", "recommendation-service"],
        "idempotency_key_pattern": "unpublished:{content_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CONTENT_PIPELINE_FAILED: {
        "producer": "media-pipeline",
        "consumers": ["notification-service", "content-service"],
        "idempotency_key_pattern": "failed:{pipeline_job_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.BILLING_SUBSCRIPTION_CREATED: {
        "producer": "billing-service",
        "consumers": [
            "user-service",
            "notification-service",
            "analytics-service",
            "creators-service",
        ],
        "idempotency_key_pattern": "sub:created:{stripe_customer_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.BILLING_SUBSCRIPTION_UPDATED: {
        "producer": "billing-service",
        "consumers": ["user-service", "notification-service"],
        "idempotency_key_pattern": "sub:updated:{subscription_id}:{updated_at}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.BILLING_SUBSCRIPTION_CANCELLED: {
        "producer": "billing-service",
        "consumers": ["user-service", "notification-service", "analytics-service"],
        "idempotency_key_pattern": "sub:cancelled:{subscription_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.BILLING_CHECKOUT_SESSION_CREATED: {
        "producer": "billing-service",
        "consumers": ["analytics-service"],
        "idempotency_key_pattern": "checkout:{stripe_session_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.BILLING_PAYOUT_ACCRUED: {
        "producer": "billing-service",
        "consumers": ["creators-service"],
        "idempotency_key_pattern": "payout:{creator_id}:{cycle_start}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.BILLING_PAYOUT_TRANSFERRED: {
        "producer": "billing-service",
        "consumers": ["creators-service", "notification-service"],
        "idempotency_key_pattern": "payout:{creator_id}:{cycle_start}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CREATOR_ONBOARDED: {
        "producer": "creators-service",
        "consumers": ["billing-service", "notification-service"],
        "idempotency_key_pattern": "creator:onboarded:{creator_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CREATOR_MILESTONE_REACHED: {
        "producer": "creators-service",
        "consumers": ["billing-service", "notification-service"],
        "idempotency_key_pattern": "milestone:{milestone_id}:{tranche_number}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CREATOR_FLOOR_ADJUSTED: {
        "producer": "creators-service",
        "consumers": ["billing-service", "analytics-service"],
        "idempotency_key_pattern": "floor:{creator_id}:{effective_date}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.CREATOR_SUSPENDED: {
        "producer": "moderation-service",
        "consumers": [
            "billing-service",
            "content-service",
            "notification-service",
            "creators-service",
        ],
        "idempotency_key_pattern": "suspended:{creator_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.MODERATION_FLAGGED: {
        "producer": "moderation-service",
        "consumers": ["notification-service", "analytics-service"],
        "idempotency_key_pattern": "flagged:{flag_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.MODERATION_DECISION_MADE: {
        "producer": "moderation-service",
        "consumers": [
            "notification-service",
            "creators-service",
            "analytics-service",
            "content-service",
        ],
        "idempotency_key_pattern": "decision:{decision_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.USER_REGISTERED: {
        "producer": "auth-service",
        "consumers": ["user-service", "notification-service"],
        "idempotency_key_pattern": "registered:{user_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.USER_MODERATED: {
        "producer": "admin-service",
        "consumers": ["auth-service"],
        "idempotency_key_pattern": "moderated:{user_id}",
        "retry_strategy": "exponential_backoff(max_attempts=3)",
    },
    Topic.USER_DELETION_REQUESTED: {
        "producer": "auth-service",
        "consumers": [
            "user-service",
            "billing-service",
            "streaming-service",
            "analytics-service",
            "recommendation-service",
            "search-service",
            "notification-service",
            "content-service",
            "creators-service",
            "uploads-service",
            "moderation-service",
            "admin-service",
        ],
        "idempotency_key_pattern": "deletion:{request_id}",
        "retry_strategy": "exponential_backoff(max_attempts=12) by the coordinator, then alert",
    },
    Topic.USER_DATA_ERASED: {
        "producer": "user-service",
        # A shared reply topic: every other service answers on it too.
        "co_producers": [
            "billing-service",
            "streaming-service",
            "analytics-service",
            "recommendation-service",
            "search-service",
            "notification-service",
            "content-service",
            "creators-service",
            "uploads-service",
            "moderation-service",
            "admin-service",
        ],
        "consumers": ["auth-service"],
        "idempotency_key_pattern": "erased:{request_id}:{service}",
        "retry_strategy": "exponential_backoff(max_attempts=12), one answer per deletion event",
    },
}


# ---------------------------------------------------------------------------
# Least-privilege ACL matrix
# ---------------------------------------------------------------------------

# Map service role -> { "produce": [topics], "consume": [topics] }
# This is the source of truth for Kafka ACLs / RBAC policy.
# Services should ONLY be granted the topics they actually need.
_SERVICE_ACL: Dict[str, Dict[str, List[str]]] = {
    "uploads-service": {
        "produce": [
            Topic.CONTENT_UPLOADED,
            Topic.CONTENT_UPLOAD_ABORTED,
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "media-pipeline": {
        "produce": [
            Topic.CONTENT_SCANNED,
            Topic.CONTENT_METADATA_EXTRACTED,
            Topic.CONTENT_ENCODED,
            Topic.CONTENT_PACKAGED,
            Topic.CONTENT_PIPELINE_FAILED,
        ],
        "consume": [
            Topic.CONTENT_UPLOADED,
        ],
    },
    "content-service": {
        "produce": [
            Topic.CONTENT_PUBLISHED,
            Topic.CONTENT_DELETED,
            Topic.CONTENT_UNPUBLISHED,
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_UPLOADED,
            Topic.CONTENT_UPLOAD_ABORTED,
            Topic.CONTENT_METADATA_EXTRACTED,
            Topic.CONTENT_ENCODED,
            Topic.CONTENT_PACKAGED,
            Topic.CONTENT_PIPELINE_FAILED,
            Topic.CREATOR_SUSPENDED,
            Topic.MODERATION_DECISION_MADE,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "streaming-service": {
        "produce": [
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_ENCODED,
            Topic.CONTENT_PACKAGED,
            Topic.CONTENT_PUBLISHED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "search-service": {
        "produce": [
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_METADATA_EXTRACTED,
            Topic.CONTENT_PUBLISHED,
            Topic.CONTENT_DELETED,
            Topic.CONTENT_UNPUBLISHED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "recommendation-service": {
        "produce": [
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_PUBLISHED,
            Topic.CONTENT_DELETED,
            Topic.CONTENT_UNPUBLISHED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "billing-service": {
        "produce": [
            Topic.BILLING_SUBSCRIPTION_CREATED,
            Topic.BILLING_SUBSCRIPTION_UPDATED,
            Topic.BILLING_SUBSCRIPTION_CANCELLED,
            Topic.BILLING_CHECKOUT_SESSION_CREATED,
            Topic.BILLING_PAYOUT_ACCRUED,
            Topic.BILLING_PAYOUT_TRANSFERRED,
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CREATOR_ONBOARDED,
            Topic.CREATOR_MILESTONE_REACHED,
            Topic.CREATOR_FLOOR_ADJUSTED,
            Topic.CREATOR_SUSPENDED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "creators-service": {
        "produce": [
            Topic.CREATOR_ONBOARDED,
            Topic.CREATOR_MILESTONE_REACHED,
            Topic.CREATOR_FLOOR_ADJUSTED,
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.BILLING_SUBSCRIPTION_CREATED,
            Topic.BILLING_SUBSCRIPTION_CANCELLED,
            Topic.BILLING_PAYOUT_ACCRUED,
            Topic.BILLING_PAYOUT_TRANSFERRED,
            Topic.CREATOR_SUSPENDED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "moderation-service": {
        "produce": [
            Topic.MODERATION_FLAGGED,
            Topic.MODERATION_DECISION_MADE,
            Topic.CREATOR_SUSPENDED,
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_SCANNED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "notification-service": {
        "produce": [
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_SCANNED,
            Topic.CONTENT_PUBLISHED,
            Topic.CONTENT_PIPELINE_FAILED,
            Topic.BILLING_SUBSCRIPTION_CREATED,
            Topic.BILLING_SUBSCRIPTION_UPDATED,
            Topic.BILLING_SUBSCRIPTION_CANCELLED,
            Topic.CREATOR_ONBOARDED,
            Topic.CREATOR_MILESTONE_REACHED,
            Topic.CREATOR_SUSPENDED,
            Topic.MODERATION_FLAGGED,
            Topic.MODERATION_DECISION_MADE,
            Topic.BILLING_PAYOUT_TRANSFERRED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "analytics-service": {
        "produce": [
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.CONTENT_PUBLISHED,
            Topic.BILLING_SUBSCRIPTION_CREATED,
            Topic.BILLING_SUBSCRIPTION_CANCELLED,
            Topic.BILLING_CHECKOUT_SESSION_CREATED,
            Topic.CREATOR_FLOOR_ADJUSTED,
            Topic.MODERATION_FLAGGED,
            Topic.MODERATION_DECISION_MADE,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    "user-service": {
        "produce": [
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.BILLING_SUBSCRIPTION_CREATED,
            Topic.BILLING_SUBSCRIPTION_UPDATED,
            Topic.BILLING_SUBSCRIPTION_CANCELLED,
            Topic.USER_REGISTERED,
            Topic.USER_DELETION_REQUESTED,
        ],
    },
    # auth-service and admin-service were absent here entirely even though
    # TOPIC_METADATA names them as the producers of user.registered /
    # user.moderated and both run with EVENT_PUBLISHER=kafka in
    # deployments/docker-compose.dev.yml. An ACL bootstrap that walks this
    # table therefore granted them NOTHING, so their first publish died with
    # TOPIC_AUTHORIZATION_FAILED (#893). Only the relationships with a live
    # publisher/consumer behind them are listed:
    #   auth-service  publishes user.registered (app/services/__init__.py)
    #                 consumes  user.moderated  (app/core/event_consumer.py)
    #   admin-service publishes user.moderated  (app/core/events.py)
    #   user-service  consumes  user.registered (app/core/event_consumer.py)
    # notification-service<-user.registered and
    # creators-service<-moderation.decision_made are still declared in
    # TOPIC_METADATA but have no consumer in code; granting them would be an
    # ACL no code path can use, so they stay out until a consumer exists.
    "auth-service": {
        "produce": [
            Topic.USER_REGISTERED,
            Topic.USER_DELETION_REQUESTED,
        ],
        "consume": [
            Topic.USER_MODERATED,
            Topic.USER_DATA_ERASED,
        ],
    },
    "admin-service": {
        "produce": [
            Topic.USER_MODERATED,
            Topic.USER_DATA_ERASED,
        ],
        "consume": [
            Topic.USER_DELETION_REQUESTED,
        ],
    },
}


def topic_acl(
    service_role: str,
    *,
    include_dlq: bool = True,
) -> Dict[str, List[str]]:
    """Return the least-privilege produce/consume topic set for a service.

    Args:
        service_role: The service name (e.g. ``"billing-service"``).
        include_dlq: If True, append the DLQ topic (``<topic>.dlq``) to
            the produce set for every topic the service consumes, since
            the consumer also produces to its DLQ on failure.

    Returns:
        Dict with keys ``"produce"`` and ``"consume"`` containing topic
        names. Returns empty lists for unknown service roles.
    """
    acl = _SERVICE_ACL.get(service_role, {"produce": [], "consume": []})
    produce = list(acl["produce"])
    consume = list(acl["consume"])
    if include_dlq:
        for topic in consume:
            produce.append(topic + Topic.DLQ_SUFFIX)
    return {"produce": produce, "consume": consume}


def all_topics() -> Set[str]:
    """Return the set of all canonical topic names (excludes DLQs)."""
    return {
        getattr(Topic, attr)
        for attr in dir(Topic)
        if not attr.startswith("_")
        and attr != "DLQ_SUFFIX"
        and isinstance(getattr(Topic, attr), str)
    }


def all_dlq_topics() -> Set[str]:
    """Return the set of all DLQ topic names (``<topic>.dlq``)."""
    return {t + Topic.DLQ_SUFFIX for t in all_topics()}


def validate_topic_metadata() -> None:
    """Assert every Topic constant appears in TOPIC_METADATA and vice versa.

    Raises:
        AssertionError: if the sets differ.
    """
    declared = all_topics()
    metadata_keys = set(TOPIC_METADATA.keys())
    assert declared == metadata_keys, (
        "TOPIC_METADATA keys mismatch: "
        f"missing={metadata_keys - declared}, extra={declared - metadata_keys}"
    )
