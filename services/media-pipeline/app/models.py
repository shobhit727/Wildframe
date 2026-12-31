"""Database tables of the media pipeline (the SQLAlchemy models), as this service uses them.

The tables the pipeline uses: pipeline_jobs (one row per upload being processed),
pipeline_stage_logs (one row per stage attempt, never edited) and outbox_events (events waiting to
be sent to Kafka). transcoding_jobs, video_manifest and streaming_quality_profile are old or
placeholder tables that the current pipeline does not use. Change a column only together with a new
migration in migrations/versions."""

import uuid
from datetime import datetime, UTC
from enum import Enum
from typing import Any

"""Media pipeline service models.

The pipeline is an event-driven state machine over ``pipeline_jobs``. Each job
moves through a fixed ordered set of stages (see ``app/core/stages.py``); every
attempt at a stage is recorded in ``pipeline_stage_log`` so the pipeline is
fully auditable and replayable.

PipelineJob.status machine::

    pending → running → completed
                ↘ failed   (a critical stage exhausted retries → DLQ)
    # PostgreSQL‑specific types may be unavailable in test env; fallback to generic types.
    try:
        from sqlalchemy.dialects.postgresql import JSONB, UUID
    except Exception:  # pragma: no cover
        from sqlalchemy import JSON as JSONB, String as UUID
resumed job can skip stages already done. ``retries`` counts attempts at the
*current* stage (reset when the job advances past it).
"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Boolean,
    ARRAY,
    Enum as SQLEnum,
    JSON,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 declarative base (mypy-friendly vs declarative_base())."""


class PipelineJobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    FAILED = "failed"
    COMPLETED = "completed"


class PipelineStageStatus(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class PipelineJob(Base):
    """A single piece of content moving through the animation pipeline."""

    __tablename__ = "pipeline_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    content_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    upload_session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, unique=True, index=True
    )
    current_stage = Column(String(100), nullable=True)
    status: Mapped[PipelineJobStatus] = mapped_column(
        SQLEnum(PipelineJobStatus),
        default=PipelineJobStatus.PENDING,
        nullable=False,
        index=True,
    )
    # stage_name -> {output summary, completed_at}. Lets a resumed job skip work.
    stage_versions = Column(JSONB, nullable=False, default=dict)
    # Number of attempts at ``current_stage`` so far (drives retry/backoff).
    retries = Column(Integer, default=0, nullable=False)
    error = Column(Text, nullable=True)
    # Per-job mutable state passed between stages. Persisted as JSONB so the
    # orchestrator can resume across requests (see app.services.advance()).
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    started_at = Column(DateTime(timezone=True), nullable=True)
    leased_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    leased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    __table_args__ = (
        Index("idx_pipeline_job_status", "status"),
        Index("idx_pipeline_job_upload_session", "upload_session_id"),
        Index("idx_pipeline_job_idempotency_key", "idempotency_key"),
    )


class PipelineStageLog(Base):
    """One attempt at one stage of one job. Append-only audit trail."""

    __tablename__ = "pipeline_stage_logs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pipeline_jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stage = Column(String(50), nullable=False)
    status: Mapped[PipelineStageStatus] = mapped_column(
        SQLEnum(PipelineStageStatus), nullable=False
    )
    duration_ms = Column(Integer, nullable=False, default=0)
    message = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    __table_args__ = (
        Index("idx_stage_log_job", "job_id", "created_at"),
        Index("idx_stage_log_stage", "stage"),
    )


# ---------------------------------------------------------------------------
# Legacy compatibility model.
#
# The previous media-pipeline exposed a ``TranscodingJob`` model and a
# ``/media/transcode`` route. We keep the name defined (not re-exported) so
# anything that imported it still resolves; the canonical model is now
# ``PipelineJob``. Kept minimal and unused by the new pipeline.
# ---------------------------------------------------------------------------


class TranscodingStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class OutboxEventStatus(str, Enum):
    """Delivery status of a transactional-outbox row."""

    PENDING = "pending"
    DISPATCHED = "dispatched"


class OutboxEvent(Base):
    """A domain event persisted in the same transaction as its business state.

    The transactional outbox guarantees the event becomes durable exactly
    when the job state it describes becomes durable: both rows share one
    database transaction. A background worker publishes PENDING rows
    (at-least-once; consumers dedupe on ``event_key``) and marks them
    DISPATCHED, so a broker outage never loses an event and a successful
    commit always implies a recoverable event trail.
    """

    __tablename__ = "outbox_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    event_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[OutboxEventStatus] = mapped_column(
        SQLEnum(OutboxEventStatus),
        default=OutboxEventStatus.PENDING,
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (Index("idx_outbox_status_created", "status", "created_at"),)


class TranscodingJob(Base):
    """Legacy video transcoding job (kept for import compatibility)."""

    __tablename__ = "transcoding_jobs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    content_id = Column(UUID(as_uuid=True), nullable=False, unique=True, index=True)
    source_url = Column(String(2048), nullable=False)
    status = Column(SQLEnum(TranscodingStatus), default=TranscodingStatus.PENDING)  # type: ignore[var-annotated]
    progress_percentage = Column(Integer, default=0)
    output_hls_url = Column(String(2048), nullable=True)
    output_dash_url = Column(String(2048), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    __table_args__ = (Index("idx_transcoding_status", "status"),)


from enum import Enum


class DeliveryProtocol(str, Enum):
    """Supported streaming manifest protocols."""

    HLS = "hls"
    DASH = "dash"


class VideoManifest(Base):
    """Minimal manifest model for media‑pipeline tests."""

    __tablename__ = "video_manifest"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    episode_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    content_id = Column(UUID(as_uuid=True), nullable=False, index=True)

    protocol: Mapped[DeliveryProtocol] = mapped_column(SQLEnum(DeliveryProtocol), nullable=False)
    manifest_url = Column(String(500), nullable=False)
    manifest_content = Column(Text, nullable=False)

    variants: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    available_bitrates: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list
    )

    include_subtitles = Column(Boolean, default=True)
    include_closed_captions = Column(Boolean, default=True)
    live_edge_seconds = Column(Integer, default=6)
    target_segment_duration_seconds = Column(Integer, default=10)

    generated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )


class StreamingQualityProfile(Base):
    """Placeholder quality profile model for tests.

    Stores bitrate and resolution options for adaptive streaming.
    """

    __tablename__ = "streaming_quality_profile"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    bitrates: Mapped[list[int]] = mapped_column(ARRAY(Integer), nullable=False, default=list)
    resolutions: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
