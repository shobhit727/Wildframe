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
    """Every request with its state, cancelled ones too: a backup may hold one
    as still waiting."""
    async with session_factory() as db:
        rows = await db.execute(select(ErasureRequest))
        return [
            {
                "request_id": str(r.id),
                "user_id": str(r.user_id),
                "status": r.status,
                "requested_at": r.requested_at.isoformat(),
                "execute_after": r.execute_after.isoformat(),
            }
            for r in rows.scalars()
        ]


async def replay_ledger(session_factory, entries: list[dict]) -> int:
    """Restore each request. Deleted accounts are queued again, due now; waiting
    and cancelled ones stay so. Safe to run twice."""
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
            gone = entry["status"] in ("running", "completed")
            row.status = "scheduled" if gone else entry["status"]
            row.requested_at = datetime.fromisoformat(entry["requested_at"])
            row.execute_after = now if gone else datetime.fromisoformat(entry["execute_after"])
            row.completed_at = None
            row.billing_next_at = row.billing_failing_since = row.billing_ended_at = None
            row.answers = {}
            row.attempts = 0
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
            print(f"restored {await replay_ledger(factory, entries)} requests")
        else:
            print(__doc__)
            return 2
    finally:
        await DatabaseManager.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
