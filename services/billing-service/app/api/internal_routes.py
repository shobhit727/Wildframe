"""Routes only auth-service may call: the subscription of a deleted account.

The gateway refuses ``/api/v1/internal``; the caller signs in with a token
auth-service signs (docs/runbooks/account-deletion.md).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from wildframe_compliance.erasure import require_internal_caller

from app.api.billing_routes import get_billing_service
from app.core.settings import settings
from app.services import BillingService, CancellationFailed

# Written out: the readiness matrix reads prefixes from the source.
router = APIRouter(prefix="/api/v1/internal/subscription", tags=["internal"])
caller = require_internal_caller(settings.JWT_JWKS_URL, settings.JWT_ISSUER)


@router.post("/{user_id}/cancel-renewal", status_code=204)
async def cancel_renewal(
    user_id: Annotated[UUID, Depends(caller)],
    service: Annotated[BillingService, Depends(get_billing_service)],
) -> None:
    """Deletion was asked for: no further charge, the paid period stays."""
    try:
        await service.stop_renewal(user_id)
    except CancellationFailed as exc:
        raise HTTPException(502, "Not stopped at Stripe") from exc


@router.post("/{user_id}/end", status_code=204)
async def end_subscription(
    user_id: Annotated[UUID, Depends(caller)],
    service: Annotated[BillingService, Depends(get_billing_service)],
) -> None:
    """The account is being deleted: end the subscription now."""
    try:
        await service.end_subscriptions(user_id)
    except CancellationFailed as exc:
        raise HTTPException(502, "Not ended at Stripe") from exc
