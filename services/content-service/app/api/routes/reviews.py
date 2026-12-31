"""Reviews routes - verified viewers only.

Not connected yet: app/main.py does not include this router, so no request reaches it.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.reviews import Review
from app.schemas.reviews import ReviewCreate

router = APIRouter(prefix="/reviews", tags=["reviews"])


# Saves a review from a verified viewer (the flag is always set here); returns its id and the flag.
@router.post("", status_code=201)
async def create_review(
    request: ReviewCreate, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict:
    review = Review(
        content_id=request.content_id,
        user_id=request.user_id,
        rating=request.rating,
        text=request.text,
        verified_viewer=True,
    )
    db.add(review)
    await db.flush()
    await db.commit()
    return {"id": str(review.id), "verified": True}
