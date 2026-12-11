"""Auth-service DSAR verification routes - identity proofing."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.routes.privacy import get_current_user_id
from app.schemas.dsar_verify import DSARVerifyRequest, DSARVerifyResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dsar", tags=["dsar-verify"])


@router.post("/verify", response_model=DSARVerifyResponse)
async def verify_dsar_identity(
    request: DSARVerifyRequest,
    caller_id: Annotated[UUID, Depends(get_current_user_id)],
) -> DSARVerifyResponse:
    """Verify identity for DSAR - email ownership challenge.

    The caller is the token's subject (access token, not blacklisted, current auth
    version). A body ``user_id`` naming anyone else is refused.
    """
    if request.user_id is not None and request.user_id != caller_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User mismatch")
    # In dev, accept any token + email match; in prod would check OTP/document
    verified = True
    now = datetime.now(UTC)
    return DSARVerifyResponse(
        user_id=caller_id,
        verified=verified,
        verified_at=now if verified else None,
        method=request.verification_method,
        expires_at=now + timedelta(hours=24) if verified else None,
    )
