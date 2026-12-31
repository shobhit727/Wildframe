"""Media pipeline service repositories."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    OutboxEvent,
    OutboxEventStatus,
    PipelineJob,
    PipelineJobStatus,
    PipelineStageLog,
)


class PipelineJobRepository:
    """Persistence for pipeline jobs."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, job: PipelineJob) -> PipelineJob:
        self.session.add(job)
        await self.session.flush()
        return job

    async def get(self, job_id: UUID) -> PipelineJob | None:
        result = await self.session.execute(select(PipelineJob).where(PipelineJob.id == job_id))
        return result.scalar_one_or_none()

    async def lock(self, job_id: UUID) -> PipelineJob | None:
        """Lock the job row for this transaction. Returns None if the job is missing or another
        transaction already holds the lock."""
        result = await self.session.execute(
            select(PipelineJob)
            .where(PipelineJob.id == job_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def lock_owned(self, job_id: UUID, owner: str) -> PipelineJob | None:
        """Lock the job only if ``owner`` still holds its lease (lease fence).

        Waits for the row lock (no SKIP LOCKED): a peer's brief claim attempt
        must not read as a lost lease.
        """
        result = await self.session.execute(
            select(PipelineJob)
            .where(PipelineJob.id == job_id, PipelineJob.leased_by == owner)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def renew_lease(self, job_id: UUID, owner: str) -> None:
        """Set the job's lease time to now, so other workers see it is still being worked on. Only
        the
        current owner can renew."""
        await self.session.execute(
            update(PipelineJob)
            .where(PipelineJob.id == job_id, PipelineJob.leased_by == owner)
            .values(leased_at=datetime.now(UTC))
        )

    async def next_runnable(self, stale_before: datetime) -> PipelineJob | None:
        """The least recently touched job no live worker is advancing."""
        result = await self.session.execute(
            select(PipelineJob)
            .where(
                PipelineJob.status.in_([PipelineJobStatus.PENDING, PipelineJobStatus.RUNNING]),
                or_(PipelineJob.leased_at.is_(None), PipelineJob.leased_at < stale_before),
            )
            .order_by(PipelineJob.updated_at)
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_by_upload_session(self, upload_session_id: UUID) -> PipelineJob | None:
        result = await self.session.execute(
            select(PipelineJob).where(PipelineJob.upload_session_id == upload_session_id)
        )
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(self, key: str) -> PipelineJob | None:
        result = await self.session.execute(
            select(PipelineJob).where(PipelineJob.idempotency_key == key)
        )
        return result.scalar_one_or_none()

    async def save(self, job: PipelineJob) -> PipelineJob:
        job.updated_at = datetime.now(UTC)  # type: ignore[assignment]
        await self.session.flush()
        return job

    async def list_by_status(self, status: PipelineJobStatus, limit: int = 50) -> list[PipelineJob]:
        result = await self.session.execute(
            select(PipelineJob).where(PipelineJob.status == status).limit(limit)
        )
        return list(result.scalars().all())

    async def list_stale(
        self, before: datetime, status: PipelineJobStatus | None = None
    ) -> list[PipelineJob]:
        """Return jobs with leased_at < before (optionally filtered by status)."""
        stmt = (
            select(PipelineJob)
            .where(PipelineJob.leased_at.is_not(None), PipelineJob.leased_at < before)
            .with_for_update(skip_locked=True)
        )
        if status is not None:
            stmt = stmt.where(PipelineJob.status == status)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    # -- Transactional outbox -------------------------------------------------

    async def enqueue_event(self, topic: str, event_key: str, payload: dict) -> OutboxEvent:
        """Persist an event row in the current transaction (transactional outbox)."""
        row = OutboxEvent(topic=topic, event_key=event_key, payload=payload)
        self.session.add(row)
        await self.session.flush()
        return row

    async def pending_events(self, limit: int = 100) -> list[OutboxEvent]:
        # SELECT FOR UPDATE SKIP LOCKED ensures two workers can't claim
        # the same outbox rows (#295).
        result = await self.session.execute(
            select(OutboxEvent)
            .where(OutboxEvent.status == OutboxEventStatus.PENDING)
            .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(result.scalars().all())

    async def mark_dispatched(self, event_id: UUID) -> None:
        """Mark an outbox row as sent and record when. A missing row is ignored."""
        row = await self.session.get(OutboxEvent, event_id)
        if row is not None:
            row.status = OutboxEventStatus.DISPATCHED
            row.dispatched_at = datetime.now(UTC)
            await self.session.flush()


class PipelineStageLogRepository:
    """Persistence for the append-only stage audit log."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def record(self, log: PipelineStageLog) -> PipelineStageLog:
        self.session.add(log)
        await self.session.flush()
        return log

    async def list_for_job(self, job_id: UUID) -> list[PipelineStageLog]:
        """Every stage log row of one job, oldest first."""
        result = await self.session.execute(
            select(PipelineStageLog)
            .where(PipelineStageLog.job_id == job_id)
            .order_by(PipelineStageLog.created_at.asc(), PipelineStageLog.id.asc())
        )
        return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Legacy compatibility repository.
#
# Kept so existing imports of ``TranscodingJobRepository`` still resolve. It is
# unused by the new pipeline.
# ---------------------------------------------------------------------------

from app.models import TranscodingJob


class TranscodingJobRepository:
    """Legacy repository for the old transcoding table. Only kept so old imports still work."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, content_id: UUID, source_url: str) -> TranscodingJob:
        job = TranscodingJob(content_id=content_id, source_url=source_url)
        self.session.add(job)
        await self.session.flush()
        return job

    async def get_by_content_id(self, content_id: UUID) -> TranscodingJob | None:
        result = await self.session.execute(
            select(TranscodingJob).where(TranscodingJob.content_id == content_id)
        )
        return result.scalar_one_or_none()

    async def update_progress(self, job_id: UUID, progress: int) -> TranscodingJob:
        """Store a percentage on a legacy job row. The current pipeline does not call this."""
        job = await self.session.get(TranscodingJob, job_id)
        if job:
            job.progress_percentage = progress  # type: ignore[assignment]
            await self.session.flush()
        return job  # type: ignore[return-value]
