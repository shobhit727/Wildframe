"""Run queued pipeline jobs, and pick up the ones a dead worker left behind."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.catalog import Catalog, CatalogUnavailable, UploadTargetRefused
from app.core.settings import settings
from app.models import PipelineJobStatus
from app.repositories import PipelineJobRepository, PipelineStageLogRepository
from app.services import (
    ConcurrencyLimitExceeded,
    LeaseAcquisitionFailed,
    LeaseLost,
    MediaPipelineService,
)

logger = logging.getLogger(__name__)


async def run_next_job(sessions: async_sessionmaker, catalog: Catalog | None = None) -> bool:
    """Advance one job. False when there was nothing it could run."""
    async with sessions() as session:
        jobs = PipelineJobRepository(session)
        service = MediaPipelineService(jobs, PipelineStageLogRepository(session))
        if catalog is not None:
            service._ports["catalog"] = catalog
        stale = datetime.now(UTC) - timedelta(seconds=settings.PIPELINE_JOB_LEASE_SECONDS)
        job = await jobs.next_runnable(stale)
        if job is None:
            return False
        context = job.context or {}
        if context.get("_creator_id"):
            # Ask before spending an encode on a title the uploader does not own.
            try:
                await service._ports["catalog"].check_target(
                    str(job.content_id), context.get("episode_id"), context["_creator_id"]
                )
            except UploadTargetRefused as exc:
                await service.fail_job(job.id, "upload_target", str(exc))
                return True
            except CatalogUnavailable:
                logger.exception("job %s waits: the catalog cannot be asked", job.id)
                await jobs.save(job)  # to the back of the queue
                await session.commit()
                return False
        if job.status == PipelineJobStatus.RUNNING and "s3_upload" not in job.stage_versions:
            # Interrupted before anything was stored; its work files may be gone.
            job.stage_versions = {}  # type: ignore[assignment]
            await jobs.save(job)
            await session.commit()
        try:
            await service.advance(job.id)
        except (LeaseAcquisitionFailed, LeaseLost, ConcurrencyLimitExceeded):
            return False
        return True


async def run_worker(sessions: async_sessionmaker) -> None:
    while True:
        try:
            if await run_next_job(sessions):
                continue
        except Exception:  # noqa: BLE001 - the loop must outlive one bad job
            logger.exception("pipeline worker iteration failed")
        await asyncio.sleep(settings.PIPELINE_WORKER_POLL_SECONDS)
