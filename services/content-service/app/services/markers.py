"""Set and read the skip markers of one uploaded version."""

import json
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TitleMarker
from app.models.audit import ContentAudit
from app.repositories import markers as repository
from app.schemas.markers import Marker, MarkersResponse


class PastTheEnd(Exception):
    """A time lies after the end of the film or episode."""


def _response(upload_id: UUID, rows: list[TitleMarker]) -> MarkersResponse:
    return MarkersResponse(
        upload_id=upload_id,
        markers=[Marker.model_validate(row) for row in rows],
        updated_by=rows[0].updated_by if rows else None,
        updated_at=rows[0].updated_at if rows else None,
    )


async def read_markers(session: AsyncSession, upload_id: UUID) -> MarkersResponse:
    if await repository.get_version(session, upload_id) is None:
        raise LookupError("No such version")
    return _response(upload_id, await repository.list_markers(session, upload_id))


async def set_markers(
    session: AsyncSession, upload_id: UUID, markers: list[Marker], actor: UUID
) -> MarkersResponse:
    """Replace all markers of a version and record who did it, in one transaction."""
    # The row lock keeps two editors from mixing their sets.
    version = await repository.get_version(session, upload_id, lock=True)
    if version is None:
        raise LookupError("No such version")

    # A version has no stored length. The catalogue's running time is in whole
    # minutes, so allow one more: this catches typing errors, not frames.
    minutes = await repository.runtime_minutes(session, version)
    if minutes is not None:
        limit = (minutes + 1) * 60_000
        if any(m.start_ms >= limit or (m.end_ms or 0) > limit for m in markers):
            raise PastTheEnd(f"A time lies after the running time of {minutes} minutes")

    now = datetime.now(UTC).replace(tzinfo=None)
    await repository.replace_markers(
        session,
        upload_id,
        [
            TitleMarker(upload_id=upload_id, updated_by=actor, updated_at=now, **m.model_dump())
            for m in markers
        ],
    )
    session.add(
        ContentAudit(
            event_type="title_markers_set",
            content_id=version.content_id,
            details=json.dumps(
                {
                    "actor": str(actor),
                    "upload_id": str(upload_id),
                    "markers": [m.model_dump() for m in markers],
                }
            ),
            encrypted=False,
        )
    )
    await session.commit()
    return _response(upload_id, await repository.list_markers(session, upload_id))
