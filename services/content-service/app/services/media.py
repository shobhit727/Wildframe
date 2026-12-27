"""Uploaded versions of a title, and which one a viewer may play."""

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Content, ContentStatus, ContentType, Episode, TitleVersion


class NotPlayable(Exception):
    """The title cannot be published: nothing playable is attached to it."""


class UploadRefused(Exception):
    """This creator may not attach media to this title or episode."""


class ApprovalRefused(Exception):
    """This version cannot be made the live one."""


PENDING, APPROVED = "pending", "approved"


async def live_version(
    session: AsyncSession, content_id: UUID, episode_id: UUID | None
) -> TitleVersion | None:
    """The version viewers get: the newest upload an admin has approved."""
    version: TitleVersion | None = await session.scalar(
        select(TitleVersion)
        .where(
            TitleVersion.content_id == content_id,
            TitleVersion.episode_id == episode_id,
            TitleVersion.status == APPROVED,
        )
        .order_by(TitleVersion.uploaded_at.desc())
        .limit(1)
    )
    return version


async def require_playable(session: AsyncSession, content_id: UUID) -> None:
    """Raise ``NotPlayable`` unless the title has an approved version.

    A series needs at least one approved episode, any other title its own.
    A missing title is left to the caller's not-found handling.
    """
    content = await session.get(Content, content_id)
    if content is None:
        return
    episodic = content.content_type == ContentType.SERIES
    approved = await session.scalar(
        select(TitleVersion.upload_id)
        .where(
            TitleVersion.content_id == content_id,
            TitleVersion.status == APPROVED,
            (
                TitleVersion.episode_id.is_not(None)
                if episodic
                else TitleVersion.episode_id.is_(None)
            ),
        )
        .limit(1)
    )
    if approved is None:
        raise NotPlayable("Title has no playable media: no version has been approved")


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


async def record_version(
    session: AsyncSession,
    *,
    content_id: UUID,
    episode_id: UUID | None,
    upload_id: UUID,
    job_id: UUID,
    sha256: str,
    uploaded_at: datetime,
) -> None:
    """Record one processed upload.

    A new version waits for approval. A decided version is never changed.
    """
    if uploaded_at.tzinfo is not None:
        uploaded_at = uploaded_at.astimezone(UTC).replace(tzinfo=None)
    row = await session.get(TitleVersion, upload_id, with_for_update=True)
    if row is None:
        row = TitleVersion(upload_id=upload_id, content_id=content_id, episode_id=episode_id)
        session.add(row)
    elif (row.content_id, row.episode_id) != (content_id, episode_id):
        raise UploadRefused("Upload belongs to another title")
    elif row.status == APPROVED:
        return
    row.job_id = job_id
    row.sha256 = sha256
    row.uploaded_at = uploaded_at
    row.status = PENDING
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
    # None for a series asked for without an episode: it has no media of its own.
    live = await live_version(session, UUID(str(content.id)), episode_id)
    return {
        "content_id": str(content.id),
        "is_premium": bool(content.is_premium),
        "price_usd": cast("float | None", content.price_usd),
        "job_id": None if live is None else str(live.job_id),
    }


async def approve_version(session: AsyncSession, upload_id: UUID, admin_id: UUID) -> TitleVersion:
    """Make the named upload the live version of its film or episode."""
    row = await session.get(TitleVersion, upload_id, with_for_update=True)
    if row is None:
        raise LookupError("No such version")
    if row.status == APPROVED:
        return row
    live = await live_version(session, row.content_id, row.episode_id)
    if live is not None and live.uploaded_at > row.uploaded_at:
        raise ApprovalRefused("A newer upload is already live")
    row.status = APPROVED
    row.decided_by = admin_id
    row.decided_at = datetime.now(UTC).replace(tzinfo=None)
    await session.commit()
    return row
