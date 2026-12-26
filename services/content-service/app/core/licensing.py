"""Where and when a title may be shown, from its territorial licences.

A title is available in a country while a licence for that country (or a GLOBAL
one) is running: ``avail_start <= now < avail_end``. Back-to-back and
overlapping licences count as one period.
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Content
from app.models.rights import TerritorialLicense

ANYWHERE = "GLOBAL"


def utcnow() -> datetime:
    return datetime.now(UTC)


def country_code(value: str | None) -> str:
    """``value`` as a two-letter code, or "" (unknown: only GLOBAL licences match)."""
    code = (value or "").upper()
    return (
        code
        if len(code) == 2 and code.isascii() and code.isalpha()  # noqa: PLR2004 - alpha-2 code
        else ""
    )


def _covers(country: str) -> ColumnElement[bool]:
    return TerritorialLicense.territory.in_((country.strip().upper(), ANYWHERE))


def licensed_clause(country: str) -> ColumnElement[bool]:
    """SQL condition on ``Content``: a licence for ``country`` is running now."""
    now = utcnow()
    return exists().where(
        TerritorialLicense.content_id == Content.id,
        _covers(country),
        TerritorialLicense.avail_start <= now,
        TerritorialLicense.avail_end > now,
    )


async def available_until(session: AsyncSession, content_id: UUID, country: str) -> datetime | None:
    """When the current period of availability ends, or None if not available now."""
    now = utcnow()
    windows = await session.execute(
        select(TerritorialLicense.avail_start, TerritorialLicense.avail_end)
        .where(
            TerritorialLicense.content_id == content_id,
            _covers(country),
            TerritorialLicense.avail_end > now,
        )
        .order_by(TerritorialLicense.avail_start)
    )
    end = now
    for start, stop in windows:
        if start > end:
            break
        end = max(end, stop)
    return end if end > now else None
