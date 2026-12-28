"""Account deletion and data export for the signed-in user."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import httpx
import pyotp
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import erasure
from app.api.routes.auth import get_current_user
from app.core.database import get_db
from app.core.rate_limit import allow
from app.core.settings import settings
from app.models import DataExport, ErasureRequest
from app.repositories import UserRepository
from app.security import PasswordManager, SecretCipher


def _require_enabled() -> None:
    if not settings.ACCOUNT_DATA_ROUTES_ENABLED:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Account deletion and export are not enabled"
        )


router = APIRouter(prefix="/auth/account", tags=["account"])


class Credentials(BaseModel):
    """Step-up sign-in: asked again for actions a stolen session must not do."""

    password: str
    mfa_code: str | None = None


class DeletionStatus(BaseModel):
    status: str
    requested_at: datetime
    execute_after: datetime


async def _step_up(db: AsyncSession, user_id: UUID, credentials: Credentials) -> None:
    if not await allow(
        f"stepup:user:{user_id}",
        max_requests=settings.STEP_UP_RATE_LIMIT_ATTEMPTS,
        window_seconds=settings.STEP_UP_RATE_LIMIT_WINDOW,
    ):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try later.")
    user = await UserRepository(db).get_by_id(user_id)
    if not user or not PasswordManager.verify_password(credentials.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid password")
    if user.mfa_enabled:
        if not credentials.mfa_code:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "MFA code required")
        secret = SecretCipher.decrypt(user.mfa_secret) if user.mfa_secret else ""
        if not secret or not pyotp.TOTP(secret).verify(credentials.mfa_code, valid_window=1):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid MFA code")


@router.post(
    "/deletion",
    response_model=DeletionStatus,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_require_enabled)],
)
async def request_deletion(
    credentials: Credentials,
    user_id: Annotated[UUID, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ErasureRequest:
    await _step_up(db, user_id, credentials)
    row = await erasure.schedule(db, user_id)
    await db.commit()
    # Stop the renewal in the same step. If billing is down the request still
    # stands: the coordinator retries and alerts.
    await erasure.sync_billing(db, row.id, erasure.utcnow())
    await db.refresh(row)
    return row


@router.get("/deletion", response_model=DeletionStatus)
async def deletion_status(
    user_id: Annotated[UUID, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ErasureRequest:
    row = (
        await db.execute(select(ErasureRequest).where(ErasureRequest.user_id == user_id))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No deletion was requested")
    return row


@router.delete("/deletion", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_deletion(
    user_id: Annotated[UUID, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    if not await erasure.cancel(db, user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No deletion can be cancelled")
    await db.commit()


@router.post(
    "/export", status_code=status.HTTP_201_CREATED, dependencies=[Depends(_require_enabled)]
)
async def create_export(
    credentials: Credentials,
    user_id: Annotated[UUID, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    await _step_up(db, user_id, credentials)
    async with httpx.AsyncClient(timeout=10) as client:
        row, missing = await erasure.build_export(db, user_id, client)
    await db.commit()
    return {"complete": not missing, "missing": missing, "expires_at": row.expires_at}


@router.post("/export/download", dependencies=[Depends(_require_enabled)])
async def download_export(
    credentials: Credentials,
    user_id: Annotated[UUID, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    await _step_up(db, user_id, credentials)
    row = await db.get(DataExport, user_id)
    if row is None or row.expires_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No export; request one first")
    missing = erasure.missing_parts(row)
    if missing:
        raise HTTPException(status.HTTP_409_CONFLICT, {"incomplete": missing})
    return {"generated_at": row.created_at, "expires_at": row.expires_at, "services": row.parts}
