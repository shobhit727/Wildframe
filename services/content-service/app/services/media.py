"""Which titles have media a viewer can play."""

from datetime import datetime
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Content, ContentStatus, ContentType, Episode, TitleMedia


class NotPlayable(Exception):
    """The title cannot be published: nothing playable is attached to it."""


class UploadRefused(Exception):
    """This creator may not attach media to this title or episode."""


async def require_playable(session: AsyncSession, content_id: UUID) -> None:
    """Raise ``NotPlayable`` unless the title has ready media.

    A series needs at least one ready episode, any other title its own media.
    A missing title is left to the caller's not-found handling.
    """
    content = await session.get(Content, content_id)
    if content is None:
        return
    episodic = content.content_type == ContentType.SERIES
    ready = await session.scalar(
        select(TitleMedia.asset_id)
        .where(
            TitleMedia.content_id == content_id,
            TitleMedia.status == "ready",
            TitleMedia.episode_id.is_not(None) if episodic else TitleMedia.episode_id.is_(None),
        )
        .limit(1)
    )
    if ready is None:
        raise NotPlayable("Title has no playable media yet")


async def check_upload_target(
    session: AsyncSession, content_id: UUID, episode_id: UUID | None, creator_id: UUID
) -> None:
    """Raise ``UploadRefused`` unless ``creator_id`` owns this title and the
    episode (required for a series, forbidden otherwise) belongs to it."""
    content = await session.get(Content, content_id)
    if content is None or cast("datetime | None", content.deleted_at) is not None:
        raise UploadRefused("Title not found")
    if content.creator_id != creator_id:
        raise UploadRefused("Title belongs to another creator")
    if content.content_type != ContentType.SERIES:
        if episode_id is not None:
            raise UploadRefused("Title has no episodes")
        return
    episode = None if episode_id is None else await session.get(Episode, episode_id)
    if episode is None or episode.content_id != content_id:
        raise UploadRefused("A series upload needs one of its episodes")


async def record_media(
    session: AsyncSession,
    *,
    content_id: UUID,
    episode_id: UUID | None,
    job_id: UUID,
    status: str,
) -> None:
    """Upsert the asset's media state. A failed run never hides ready media."""
    asset_id = episode_id or content_id
    row = await session.get(TitleMedia, asset_id, with_for_update=True)
    if row is None:
        row = TitleMedia(asset_id=asset_id, content_id=content_id, episode_id=episode_id)
        session.add(row)
    elif row.status == "ready" and status != "ready":
        return
    row.status = status
    row.job_id = job_id
    await session.commit()


async def access_terms(
    session: AsyncSession, content_id: UUID | None, episode_id: UUID | None
) -> dict[str, str | bool | float | None] | None:
    """None unless the title is published and the episode, if named, is its own."""
    if episode_id is not None:
        episode = await session.get(Episode, episode_id)
        if episode is None or content_id not in (None, episode.content_id):
            return None
        content_id = UUID(str(episode.content_id))
    content = await session.get(Content, content_id)
    if content is None or cast("datetime | None", content.deleted_at) is not None:
        return None
    if content.status != ContentStatus.PUBLISHED:
        return None
    return {
        "content_id": str(content.id),
        "is_premium": bool(content.is_premium),
        "price_usd": cast("float | None", content.price_usd),
    }
