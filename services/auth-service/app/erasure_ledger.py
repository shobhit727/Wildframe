"""Apply account deletions again after a backup restore.

    python -m app.erasure_ledger export > ledger.json    # from the live database
    python -m app.erasure_ledger replay ledger.json      # on the restored one

See docs/runbooks/account-deletion.md.
"""

import asyncio
import json
import sys
import uuid
from datetime import datetime

from sqlalchemy import select

from app.core.database import DatabaseManager
from app.erasure import utcnow
from app.models import ErasureRequest


async def export_ledger(session_factory) -> list[dict]:
    async with session_factory() as db:
        rows = await db.execute(
            select(ErasureRequest).where(ErasureRequest.status.in_(("running", "completed")))
        )
        return [
            {
                "request_id": str(r.id),
                "user_id": str(r.user_id),
                "requested_at": r.requested_at.isoformat(),
            }
            for r in rows.scalars()
        ]


async def replay_ledger(session_factory, entries: list[dict]) -> int:
    """Queue every listed account for deletion, due now. Safe to run twice."""
    now = utcnow()
    async with session_factory() as db:
        for entry in entries:
            user_id = uuid.UUID(entry["user_id"])
            row = (
                await db.execute(select(ErasureRequest).where(ErasureRequest.user_id == user_id))
            ).scalar_one_or_none()
            if row is None:
                row = ErasureRequest(id=uuid.UUID(entry["request_id"]), user_id=user_id)
                db.add(row)
            row.status = "scheduled"
            row.requested_at = datetime.fromisoformat(entry["requested_at"])
            row.execute_after = now
            row.completed_at = None
            row.answers = {}
            row.attempts = row.attempts or 0
        await db.commit()
    return len(entries)


async def _main(argv: list[str]) -> int:
    factory = DatabaseManager.get_session_factory()
    try:
        if argv[:1] == ["export"]:
            print(json.dumps(await export_ledger(factory), indent=1))
        elif len(argv) == 2 and argv[0] == "replay":
            with open(argv[1], encoding="utf-8") as handle:
                entries = json.load(handle)
            print(f"queued {await replay_ledger(factory, entries)} deletions")
        else:
            print(__doc__)
            return 2
    finally:
        await DatabaseManager.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
