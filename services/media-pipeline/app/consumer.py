"""Consume ``content.uploaded``: queue a pipeline job for the worker.

Only the job row is written here, so a message is acknowledged in milliseconds
however long the encode takes. Redelivery finds the same job.
"""

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker
from wildframe_events import DomainEvent
from wildframe_events.subscriber import PermanentFailure

from app.core.metrics import INTAKE_FAILURES
from app.repositories import PipelineJobRepository, PipelineStageLogRepository
from app.services import IdempotencyConflict, MediaPipelineService

logger = logging.getLogger(__name__)


async def handle_content_uploaded(event: DomainEvent, sessions: async_sessionmaker) -> None:
    payload = event.payload
    if not payload.get("content_id"):
        logger.warning("upload %s names no title; not processing", payload.get("session_id"))
        return
    try:
        session_id = UUID(str(payload["session_id"]))
        creator_id = UUID(str(payload["creator_id"]))
        content_id = UUID(str(payload["content_id"]))
        episode_id = UUID(str(payload["episode_id"])) if payload.get("episode_id") else None
        storage_key = str(payload["storage_key"])
    except (KeyError, ValueError) as exc:
        raise PermanentFailure(f"malformed content.uploaded: {exc!r}") from exc
    if storage_key != f"uploads/{session_id}/final":
        raise PermanentFailure("storage_key is not the upload session's object")

    async with sessions() as session:
        service = MediaPipelineService(
            PipelineJobRepository(session), PipelineStageLogRepository(session)
        )
        try:
            await service.start_job(
                content_id=content_id,
                upload_session_id=session_id,
                storage_key=storage_key,
                context={
                    "episode_id": str(episode_id) if episode_id else None,
                    # Versions are ordered by when they were uploaded, not processed.
                    "uploaded_at": event.occurred_at,
                },
                creator_id=creator_id,
            )
        except IdempotencyConflict as exc:
            raise PermanentFailure(str(exc)) from exc
        except Exception:
            INTAKE_FAILURES.inc()  # alerted: the event ends in the dead-letter topic
            raise
