"""Recommendation service repositories."""

from uuid import UUID

from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.models import Recommendation, UserPreferences


class UserPreferencesRepository:
    """Database access for each user's liked and disliked genres (one row per user)."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_or_create(self, user_id: UUID) -> UserPreferences:
        """Return the user's preference row, creating an empty one on the first request."""
        stmt = select(UserPreferences).where(UserPreferences.user_id == user_id)
        result = await self.session.execute(stmt)
        pref = result.scalar_one_or_none()
        if not pref:
            try:
                async with self.session.begin_nested():
                    pref = UserPreferences(user_id=user_id)
                    self.session.add(pref)
                    await self.session.flush()
            except IntegrityError:
                # A concurrent first request may have inserted this user's row.
                result = await self.session.execute(stmt)
                pref = result.scalar_one_or_none()
                if pref is None:
                    raise
        return pref


class RecommendationRepository:
    """Database access for stored recommendation rows (one row per user and title)."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(
        self, user_id: UUID, content_id: UUID, score: float, reason: str = "", algorithm: str = "cf"
    ) -> Recommendation:
        """Add one row. Refuses NaN or infinite scores. Flushes but does not commit."""
        import math

        if not math.isfinite(score):
            raise ValueError("score must be a finite number (not NaN or infinity)")
        rec = Recommendation(
            user_id=user_id, content_id=content_id, score=score, reason=reason, algorithm=algorithm
        )
        self.session.add(rec)
        await self.session.flush()
        return rec

    async def clear_for_user(self, user_id: UUID) -> None:
        stmt = delete(Recommendation).where(Recommendation.user_id == user_id)
        await self.session.execute(stmt)

    async def get_for_user(self, user_id: UUID, limit: int = 20) -> list[Recommendation]:
        """Return the user's stored recommendations, highest score first, at most limit rows."""
        stmt = (
            select(Recommendation)
            .where(Recommendation.user_id == user_id)
            .order_by(desc(Recommendation.score), Recommendation.id.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def latest_created_at(self, user_id: UUID):
        """Most recent generation timestamp for a user's stored rows (None if none)."""
        stmt = (
            select(Recommendation.created_at)
            .where(Recommendation.user_id == user_id)
            .order_by(desc(Recommendation.created_at), Recommendation.id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete_for_content(self, content_id: UUID) -> list[UUID]:
        """Evict rows for a title, returning affected users for cache eviction.

        Called from the content.deleted / content.unpublished event
        handlers; idempotent (deleting absent rows is a no-op) (#228 F3).
        """
        stmt = (
            delete(Recommendation)
            .where(Recommendation.content_id == content_id)
            .returning(Recommendation.user_id)
        )
        result = await self.session.execute(stmt)
        return list(set(result.scalars().all()))
