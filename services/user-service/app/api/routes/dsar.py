"""User-service DSAR routes - Data Subject Rights workflow.

Not connected yet: app/main.py does not include this router, so no request reaches it.
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session

# from app.models.dsar import DSARRequest
from app.repositories.dsar import DSARRepository
from app.schemas.dsar import DSARCreateRequest, DSARResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dsar", tags=["dsar"])


async def get_dsar_repo(db: Annotated[AsyncSession, Depends(get_db_session)]) -> DSARRepository:
    return DSARRepository(db)


# Opens a new data-rights request (DSAR) for a user. The repository sets its status to pending and
# its 30-day deadline, then the change is saved.
@router.post("", response_model=DSARResponse, status_code=status.HTTP_201_CREATED)
async def create_dsar(
    request: DSARCreateRequest,
    repo: Annotated[DSARRepository, Depends(get_dsar_repo)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> DSARResponse:
    dsar = await repo.create(
        request.user_id, request.request_type, request.data_categories, request.reason
    )
    await db.commit()
    await db.refresh(dsar)
    return DSARResponse.model_validate(dsar)


# Returns one data-rights request by its id, or 404 if it does not exist.
@router.get("/{dsar_id}", response_model=DSARResponse)
async def get_dsar(
    dsar_id: UUID,
    repo: Annotated[DSARRepository, Depends(get_dsar_repo)],
) -> DSARResponse:
    dsar = await repo.get_by_id(dsar_id)
    if not dsar:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DSAR not found")
    return DSARResponse.model_validate(dsar)
