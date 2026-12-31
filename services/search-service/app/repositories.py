"""Search service repositories."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, delete, desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ContentEventAttempt,
    ParkedContentEvent,
    SearchIndex,
    SearchQuery,
    SEARCH_INDEX_UPDATED_AT_DEFAULT,
    _naive_now,
)


def _resolve_python_default(default):
    """Evaluate a Python default without depending on SQLAlchemy ColumnDefault internals."""
    return default() if callable(default) else default


class SearchQueryRepository:
    """Reads and writes the search history (what each user searched for)."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, user_id: UUID, query_text: str, result_count: int = 0) -> SearchQuery:
        q = SearchQuery(user_id=user_id, query_text=query_text, result_count=result_count)
        self.session.add(q)
        await self.session.flush()
        return q

    async def get_recent(self, user_id: UUID, limit: int = 20) -> list[SearchQuery]:
        """The newest searches of one user, newest first, at most ``limit``."""
        stmt = (
            select(SearchQuery)
            .where(SearchQuery.user_id == user_id)
            .order_by(desc(SearchQuery.created_at), SearchQuery.id.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return result.scalars().all()  # type: ignore[return-value]


class ParkedContentEventRepository:
    """Stores content events that were given up on after retries, so the reconciler can retry them
    later."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def park(self, content_id: UUID, topic: str, error: str) -> None:
        """Park a title, or update it if it is already parked. The first-parked time is kept; the
        error text is cut to 500 characters."""
        values = {
            "topic": topic,
            "last_error": error[:500],
            "parked_at": datetime.now(UTC).replace(tzinfo=None),
        }
        stmt = pg_insert(ParkedContentEvent).values(
            content_id=content_id, first_parked_at=values["parked_at"], **values
        )
        await self.session.execute(
            stmt.on_conflict_do_update(index_elements=["content_id"], set_=values)
        )

    async def list_all(self) -> list[tuple[UUID, datetime]]:
        """Every parked title with the time it was parked, oldest first."""
        rows = await self.session.execute(
            select(ParkedContentEvent.content_id, ParkedContentEvent.parked_at).order_by(
                ParkedContentEvent.parked_at
            )
        )
        return [(row.content_id, row.parked_at) for row in rows]

    async def oldest(self) -> datetime | None:
        """When the longest-waiting title was first parked (UTC, naive)."""
        rows = await self.session.execute(select(func.min(ParkedContentEvent.first_parked_at)))
        return rows.scalar_one()

    async def resolve(self, content_id: UUID, parked_at: datetime) -> None:
        """Delete the row, unless the title was parked again in the meantime."""
        await self.session.execute(
            delete(ParkedContentEvent).where(
                ParkedContentEvent.content_id == content_id,
                ParkedContentEvent.parked_at == parked_at,
            )
        )


class ContentEventAttemptRepository:
    """Counts failed tries per Kafka message (topic, partition, offset) in the database, so a
    restart does not reset the count."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def bump(self, topic: str, partition: int, offset: int) -> int:
        """Count one more failed attempt on a message and return the total."""
        stmt = pg_insert(ContentEventAttempt).values(
            topic=topic, event_partition=partition, event_offset=offset, attempts=1
        )
        result = await self.session.execute(
            stmt.on_conflict_do_update(
                index_elements=["topic", "event_partition", "event_offset"],
                set_={"attempts": ContentEventAttempt.attempts + 1},
            ).returning(ContentEventAttempt.attempts)
        )
        return int(result.scalar_one())

    async def clear(self, topic: str, partition: int, offset: int) -> None:
        """Forget the failed-try count of one message, once it is applied or parked."""
        await self.session.execute(
            delete(ContentEventAttempt).where(
                ContentEventAttempt.topic == topic,
                ContentEventAttempt.event_partition == partition,
                ContentEventAttempt.event_offset == offset,
            )
        )


class SearchIndexRepository:
    """Keeps the title mirror table (search_indexes) in step with the catalog: add, update, read,
    delete."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def upsert(
        self,
        content_id: UUID,
        *,
        title: str,
        content_type: str,
        description: str = "",
        genres: list[str] | None = None,
        actors: list[str] | None = None,
        director: str | None = None,
        release_year: int | None = None,
        rating: float | None = None,
    ) -> SearchIndex:
        """Upsert the search_index mirror row (PostgreSQL ON CONFLICT)."""
        stmt = (
            pg_insert(SearchIndex)
            .values(
                content_id=content_id,
                title=title,
                content_type=content_type,
                description=description,
                genres=genres or [],
                actors=actors or [],
                director=director or "",
                release_year=release_year,
                rating=int(rating) if rating is not None else None,  # column is Integer
            )
            .on_conflict_do_update(
                index_elements=[SearchIndex.content_id],
                set_={
                    "title": title,
                    "content_type": content_type,
                    "description": description,
                    "genres": genres or [],
                    "actors": actors or [],
                    "director": director or "",
                    "release_year": release_year,
                    "rating": int(rating) if rating is not None else None,
                    "updated_at": (
                        _resolve_python_default(SEARCH_INDEX_UPDATED_AT_DEFAULT)
                        if SEARCH_INDEX_UPDATED_AT_DEFAULT is not None
                        else _naive_now()
                    ),
                },
            )
            .returning(SearchIndex)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one()

    async def get_by_content_id(self, content_id: UUID) -> SearchIndex | None:
        stmt = select(SearchIndex).where(SearchIndex.content_id == content_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def delete(self, content_id: UUID) -> None:
        stmt = delete(SearchIndex).where(SearchIndex.content_id == content_id)
        await self.session.execute(stmt)
        await self.session.flush()
