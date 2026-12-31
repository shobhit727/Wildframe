"""Write the logouts PostgreSQL knows back into the shared Redis list.

Services that verify tokens locally only see that list, so a Redis that restarts
empty would accept logged-out tokens again until they expire.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from wildframe_auth import revoke_entry, session_entry

from app.core.settings import settings
from app.repositories import AuthSessionRepository, TokenBlacklistRepository

logger = logging.getLogger(__name__)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# Copies the logouts still in the database into the shared Redis revocation list, and the sessions
# that ended recently. Each entry is kept until the access tokens it covers would have expired
# anyway.
async def refill_once(db: AsyncSession) -> None:
    for row in await TokenBlacklistRepository(db).live_entries():
        await revoke_entry(row.token_hash, _aware(row.expires_at).timestamp())
    # No access token outlives one access lifetime after its session ended.
    lifetime = timedelta(minutes=settings.JWT_EXPIRATION_MINUTES)
    cutoff = datetime.now(UTC) - lifetime - timedelta(seconds=60)
    for sid, ended_at in await AuthSessionRepository(db).ended_since(cutoff):
        await revoke_entry(session_entry(sid), (_aware(ended_at) + lifetime).timestamp())


async def run_revocation_refill(sessions: async_sessionmaker[AsyncSession]) -> None:
    """Refill at start, then every ``REVOCATION_REFILL_SECONDS``; never gives up."""
    while True:
        try:
            async with sessions() as db:
                await refill_once(db)
        except Exception as exc:  # noqa: BLE001
            logger.error("Revocation list refill failed (%s)", type(exc).__name__)
        await asyncio.sleep(settings.REVOCATION_REFILL_SECONDS)
