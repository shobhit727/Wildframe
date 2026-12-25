"""Viewing profiles: list, create, change, lock, delete and the account PIN.

Every change needs the account PIN once one is set, or a fresh sign-in
(``X-Account-Reauth``), so holding a signed-in device is not enough.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import get_current_user_id
from app.core.billing import has_paid_plan
from app.core.database import get_db_session
from app.core.settings import DEV_ENVIRONMENTS, settings
from app.models.viewing import MAX_PROFILES
from app.schemas.viewing import (
    PinSet,
    ViewingProfileCreate,
    ViewingProfileList,
    ViewingProfileResponse,
    ViewingProfileUpdate,
)
from app.security.manager import TokenManager
from app.services import viewing

router = APIRouter(prefix="/viewing-profiles", tags=["Viewing profiles"])

UserId = Annotated[UUID, Depends(get_current_user_id)]
Db = Annotated[AsyncSession, Depends(get_db_session)]


def viewer_country(
    x_viewer_country: str | None = Header(None, alias="X-Viewer-Country"),
) -> str | None:
    """The gateway sets this header and drops any copy a client sends."""
    country = (x_viewer_country or "").strip().upper()
    if not country and settings.ENVIRONMENT in DEV_ENVIRONMENTS:
        country = settings.DEV_VIEWER_COUNTRY.strip().upper()
    return country if len(country) == 2 and country.isalpha() else None


async def _reauthenticated(token: str, authorization: str, user_id: UUID) -> bool:
    """A fresh password sign-in for this account, newer than any password change."""
    grant = await TokenManager.verify_token(token, token_type="account_step_up")
    access = await TokenManager.verify_token(authorization.removeprefix("Bearer "))
    return bool(
        grant
        and access
        and grant.get("sub") == str(user_id)
        and grant.get("av") == access.get("av")
    )


async def holder_proof(
    user_id: UserId,
    db: Db,
    authorization: str = Header(..., alias="Authorization"),
    x_account_pin: str | None = Header(None, alias="X-Account-Pin"),
    x_account_reauth: str | None = Header(None, alias="X-Account-Reauth"),
) -> bool:
    """``True`` when the caller proved they hold the account, ``False`` when the
    account has no PIN to ask for. Otherwise refused."""
    if x_account_reauth:
        if await _reauthenticated(x_account_reauth, authorization, user_id):
            return True
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Sign in again")
    if not await viewing.has_pin(db, user_id):
        return False
    if not x_account_pin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account PIN required")
    await viewing.check_pin(db, user_id, x_account_pin)
    return True


Holder = Annotated[bool, Depends(holder_proof)]


@router.get("", response_model=ViewingProfileList)
async def list_viewing_profiles(user_id: UserId, db: Db) -> ViewingProfileList:
    profiles = await viewing.list_profiles(db, user_id)
    evidence = await viewing.evidence_methods(db, user_id)
    return ViewingProfileList(
        profiles=[viewing.view(p, evidence) for p in profiles],
        max_profiles=MAX_PROFILES,
        has_pin=await viewing.has_pin(db, user_id),
        guardian_declaration_version=viewing.GUARDIAN_DECLARATION_VERSION,
    )


@router.post("", response_model=ViewingProfileResponse, status_code=status.HTTP_201_CREATED)
async def create_viewing_profile(
    request: ViewingProfileCreate,
    user_id: UserId,
    proved: Holder,
    db: Db,
    country: Annotated[str | None, Depends(viewer_country)],
    authorization: str = Header(..., alias="Authorization"),
) -> ViewingProfileResponse:
    if request.kind == "adult":
        return await viewing.present(
            db, user_id, await viewing.create_adult_profile(db, user_id, request, country)
        )
    viewing.teen_birth_month(request)
    if not proved:
        raise HTTPException(status_code=409, detail="Set an account PIN first")
    if not await has_paid_plan(user_id, authorization):
        raise HTTPException(status_code=402, detail="A teen profile needs a paid plan")
    return await viewing.present(
        db, user_id, await viewing.create_teen_profile(db, user_id, request, country)
    )


@router.put("/pin", status_code=status.HTTP_204_NO_CONTENT)
async def set_account_pin(request: PinSet, user_id: UserId, proved: Holder, db: Db) -> None:
    await viewing.set_pin(db, user_id, request.pin)


@router.delete("/pin", status_code=status.HTTP_204_NO_CONTENT)
async def remove_account_pin(user_id: UserId, proved: Holder, db: Db) -> None:
    await viewing.remove_pin(db, user_id)


@router.patch("/{profile_id}", response_model=ViewingProfileResponse)
async def update_viewing_profile(
    profile_id: UUID, request: ViewingProfileUpdate, user_id: UserId, proved: Holder, db: Db
) -> ViewingProfileResponse:
    return await viewing.present(
        db, user_id, await viewing.update_profile(db, user_id, profile_id, request)
    )


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_viewing_profile(profile_id: UUID, user_id: UserId, proved: Holder, db: Db) -> None:
    await viewing.delete_profile(db, user_id, profile_id)


@router.post("/{profile_id}/lock", response_model=ViewingProfileResponse)
async def lock_viewing_profile(
    profile_id: UUID, user_id: UserId, proved: Holder, db: Db
) -> ViewingProfileResponse:
    return await viewing.present(
        db, user_id, await viewing.set_locked(db, user_id, profile_id, True)
    )


@router.post("/{profile_id}/unlock", response_model=ViewingProfileResponse)
async def unlock_viewing_profile(
    profile_id: UUID, user_id: UserId, proved: Holder, db: Db
) -> ViewingProfileResponse:
    return await viewing.present(
        db, user_id, await viewing.set_locked(db, user_id, profile_id, False)
    )


@router.post("/{profile_id}/convert-to-adult", response_model=ViewingProfileResponse)
async def convert_viewing_profile(
    profile_id: UUID, user_id: UserId, proved: Holder, db: Db
) -> ViewingProfileResponse:
    return await viewing.present(
        db, user_id, await viewing.convert_to_adult(db, user_id, profile_id)
    )
