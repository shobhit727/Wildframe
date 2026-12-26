"""Make sessions ended in PostgreSQL known to every service at once."""

import logging
import time

from wildframe_auth import RevocationStoreError, revoke_entry, session_entry

from app.core.settings import settings

logger = logging.getLogger(__name__)


async def publish_ended_sessions(session_ids: list[str]) -> None:
    """Write ended sessions to the shared list; call after the commit.

    A failure is logged, not raised: the change that ended them is already
    stored, and the refill writes them as soon as the list is back.
    """
    until = time.time() + settings.JWT_EXPIRATION_MINUTES * 60
    try:
        for sid in session_ids:
            await revoke_entry(session_entry(sid), until)
    except RevocationStoreError:
        logger.error("Ended sessions not yet in the revocation list; the refill will add them")
