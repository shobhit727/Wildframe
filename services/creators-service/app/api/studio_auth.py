"""Sign-in checks of the studio routes.

Stronger sign-in for studio members belongs in this module: every studio route
takes its caller from :func:`studio_user`, and every step-up goes through
:func:`require_studio_step_up`.
"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, HTTPException

from app.api.creators_routes import current_account, current_user, redeem_step_up


async def studio_user(user_id: Annotated[UUID, Depends(current_user)]) -> UUID:
    return user_id


async def verified_email(
    user_id: Annotated[UUID, Depends(studio_user)],
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> str:
    """The caller's address, as auth-service has it now, once confirmed."""
    account = await current_account(authorization or "")
    if str(account.get("id")) != str(user_id):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if account.get("email_verified") is not True or not account.get("email"):
        raise HTTPException(status_code=403, detail="confirm your e-mail address first")
    return str(account["email"])


class StepUp:
    """The caller's step-up, redeemed only when a route asks for it."""

    def __init__(self, user_id: UUID, grant: str | None) -> None:
        self.user_id = user_id
        self.grant = grant

    async def require(self) -> None:
        await redeem_step_up(self.user_id, self.grant)


async def require_studio_step_up(
    user_id: Annotated[UUID, Depends(studio_user)],
    x_admin_reauth: Annotated[str | None, Header(alias="X-Admin-Reauth")] = None,
) -> StepUp:
    """The single place step-up for studio members is decided.

    A route calls ``require()`` after it has checked the caller's role, so a
    refused request does not use up the single-use grant.
    """
    return StepUp(user_id, x_admin_reauth)
