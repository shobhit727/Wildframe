"""Run queued pipeline jobs, and pick up the ones a dead worker left behind."""

import asyncio
import logging
import os
import shutil
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.catalog import Catalog, CatalogUnavailable, UploadTargetRefused
from app.core.metrics import OLDEST_JOB_SECONDS
from app.core.settings import settings
from app.models import PipelineJob, PipelineJobStatus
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
        if job.status == PipelineJobStatus.RUNNING:
            # Its last worker stopped mid-run. Count that before trying again.
            restarts = int((job.context or {}).get("_restarts", 0)) + 1
            job.context = {**(job.context or {}), "_restarts": restarts}
            if restarts > settings.PIPELINE_MAX_JOB_RESTARTS:
                await service.fail_job(
                    job.id,
                    str(job.current_stage or "quarantine_store"),
                    f"processing stopped unexpectedly {restarts} times",
                )
                return True
            if "s3_upload" not in job.stage_versions:
                # Nothing was stored yet, and its work files may be gone.
                job.stage_versions = {}  # type: ignore[assignment]
            await jobs.save(job)
            await session.commit()
        try:
            await service.advance(job.id)
        except (LeaseAcquisitionFailed, LeaseLost, ConcurrencyLimitExceeded):
            return False
        return True


async def sweep_orphans(sessions: async_sessionmaker) -> None:
    """Remove the work folders of jobs that no live worker holds."""
    if settings.OBJECT_STORAGE_BACKEND != "s3":
        return  # without durable storage a failed job's folder is the only copy
    stale = datetime.now(UTC) - timedelta(seconds=settings.PIPELINE_JOB_LEASE_SECONDS)
    async with sessions() as session:
        held = set(
            await session.scalars(
                select(PipelineJob.id).where(
                    PipelineJob.status == PipelineJobStatus.RUNNING,
                    PipelineJob.leased_at >= stale,
                )
            )
        )
    for root in (settings.PIPELINE_WORK_ROOT, settings.PIPELINE_QUARANTINE_ROOT):
        for name in os.listdir(root) if os.path.isdir(root) else []:
            try:
                job_id = UUID(name)
            except ValueError:
                continue  # not a job's folder
            if job_id not in held:
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)


async def record_queue_age(sessions: async_sessionmaker) -> None:
    """Set the alerting gauge to the age in seconds of the oldest job that is not finished yet (0 if
    none)."""
    async with sessions() as session:
        oldest = await session.scalar(
            select(func.min(PipelineJob.created_at)).where(
                PipelineJob.status.in_([PipelineJobStatus.PENDING, PipelineJobStatus.RUNNING])
            )
        )
    if oldest is not None and oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=UTC)
    OLDEST_JOB_SECONDS.set((datetime.now(UTC) - oldest).total_seconds() if oldest else 0)


def pod_cpus() -> int:
    """The CPUs this container may use (its cgroup limit, else the machine's)."""
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as handle:
            quota, period = handle.read().split()
        return max(1, int(quota) // int(period))
    except (OSError, ValueError):
        return os.cpu_count() or 1


def worker_count() -> int:
    """Encodes this pod runs at once: the setting, within what its CPU can feed."""
    fits = pod_cpus() // max(1, settings.PIPELINE_MAX_CPU_THREADS)
    return max(1, min(settings.PIPELINE_ENCODES_PER_POD, fits))


async def run_worker(sessions: async_sessionmaker) -> None:
    """The endless loop of one encode worker: take a job and advance it, or clean up orphan folders
    when idle.

    Errors are logged and the loop goes on. It sleeps between rounds so an idle pod does not spin.
    """
    while True:
        try:
            await record_queue_age(sessions)
            if await run_next_job(sessions):
                continue
            await sweep_orphans(sessions)
        except Exception:  # noqa: BLE001 - the loop must outlive one bad job
            logger.exception("pipeline worker iteration failed")
        await asyncio.sleep(settings.PIPELINE_WORKER_POLL_SECONDS)
