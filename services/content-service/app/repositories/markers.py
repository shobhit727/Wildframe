"""Queries for skip markers."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Content, Episode, TitleMarker, TitleVersion


async def get_version(
    session: AsyncSession, upload_id: UUID, *, lock: bool = False
) -> TitleVersion | None:
    return await session.get(TitleVersion, upload_id, with_for_update=lock)


async def list_markers(session: AsyncSession, upload_id: UUID) -> list[TitleMarker]:
    rows = await session.scalars(
        select(TitleMarker)
        .where(TitleMarker.upload_id == upload_id)
        .order_by(TitleMarker.start_ms)
    )
    return list(rows)


async def replace_markers(session: AsyncSession, upload_id: UUID, rows: list[TitleMarker]) -> None:
    # The delete runs first: a flush alone would insert before it deletes.
    await session.execute(delete(TitleMarker).where(TitleMarker.upload_id == upload_id))
    session.add_all(rows)


async def runtime_minutes(session: AsyncSession, version: TitleVersion) -> int | None:
    """The catalogue's running time of this film or episode, if it has one."""
    if version.episode_id is not None:
        episode = await session.get(Episode, version.episode_id)
        return None if episode is None else episode.duration_minutes
    content = await session.get(Content, version.content_id)
    return None if content is None else content.duration_minutes
