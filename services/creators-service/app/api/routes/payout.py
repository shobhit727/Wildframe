"""Payout routes (schedule and currency of a creator payout).

NOT mounted: app/main.py does not include this router, so these paths are not served.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models import CreatorPayout
from app.schemas.payout import PayoutCreate

router = APIRouter(prefix="/payouts", tags=["payouts"])


# POST /payouts: records a payout row as pending. Not mounted in app/main.py, so not reachable now.
@router.post("", status_code=201)
async def create_payout(
    request: PayoutCreate, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict:
    payout = CreatorPayout(
        creator_id=request.creator_id,
        amount_cents=request.amount_cents,
        currency=request.currency,
        schedule=request.schedule,
    )
    db.add(payout)
    await db.flush()
    await db.commit()
    return {"id": str(payout.id), "status": "pending"}
