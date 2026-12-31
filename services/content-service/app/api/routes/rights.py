"""Rights holders, territorial licences, and who may see a title where."""

import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import get_admin_identity
from app.core.database import get_db
from app.core.licensing import available_until, country_code, utcnow
from app.core.settings import settings
from app.models import Content, ContentStatus
from app.models.audit import ContentAudit
from app.models.rights import RightsHolder, TerritorialLicense
from app.schemas.rights import (
    Availability,
    BatchAvailability,
    LicenseResponse,
    LicenseWindow,
    RightsHolderCreate,
    TerritorialLicenseCreate,
    UnlicensedTitle,
)

Session = Annotated[AsyncSession, Depends(get_db)]
Admin = Annotated[str, Depends(get_admin_identity)]


def _audit(db: AsyncSession, event: str, actor: str, content_id: UUID | None, **details) -> None:
    """Record who changed what, in the same transaction as the change."""
    db.add(
        ContentAudit(
            event_type=event,
            content_id=content_id,
            details=json.dumps({"actor": actor, **details}, default=str),
            encrypted=False,
        )
    )


def _audit_licence(db: AsyncSession, event: str, actor: str, licence: TerritorialLicense) -> None:
    fields = LicenseResponse.model_validate(licence).model_dump(exclude={"content_id"})
    _audit(db, event, actor, licence.content_id, **fields)


def _codes(setting: str) -> set[str]:
    return {code.strip().upper() for code in setting.split(",") if code.strip()}


# Administration: every route here needs an administrator.
router = APIRouter(prefix="/rights", tags=["rights"], dependencies=[Depends(get_admin_identity)])
# Availability answers, for playback and search. They reveal no licence terms.
public_router = APIRouter(tags=["rights"])


# Adds a rights holder (the company or person who owns a licence). The audit entry is saved in the
# same transaction.
@router.post("/holders", status_code=201)
async def create_holder(request: RightsHolderCreate, db: Session, admin: Admin) -> dict:
    holder = RightsHolder(name=request.name, type=request.type, contact=request.contact)
    db.add(holder)
    await db.flush()
    _audit(
        db, "rights_holder_created", admin, None, id=holder.id, name=holder.name, type=holder.type
    )
    await db.commit()
    return {"id": str(holder.id), **request.model_dump()}


@router.get("/holders")
async def list_holders(db: Session) -> list[dict]:
    holders = await db.scalars(select(RightsHolder).order_by(RightsHolder.name, RightsHolder.id))
    return [
        {"id": str(h.id), "name": h.name, "type": h.type, "contact": h.contact} for h in holders
    ]


# Gives one territory the right to show one title in a time window. 404 if the title or the holder
# is missing. Audited.
@router.post("/licenses", status_code=201, response_model=LicenseResponse)
async def create_license(request: TerritorialLicenseCreate, db: Session, admin: Admin):
    if await db.get(Content, request.content_id) is None:
        raise HTTPException(status_code=404, detail="Content not found")
    if await db.get(RightsHolder, request.rights_holder_id) is None:
        raise HTTPException(status_code=404, detail="Rights holder not found")
    licence = TerritorialLicense(**request.model_dump())
    db.add(licence)
    await db.flush()
    _audit_licence(db, "licence_created", admin, licence)
    await db.commit()
    return licence


# Lists the licences of one title, by territory and start date.
@router.get("/licenses", response_model=list[LicenseResponse])
async def list_licenses(db: Session, content_id: Annotated[UUID, Query()]):
    return list(
        await db.scalars(
            select(TerritorialLicense)
            .where(TerritorialLicense.content_id == content_id)
            .order_by(TerritorialLicense.territory, TerritorialLicense.avail_start)
        )
    )


async def _licence(db: AsyncSession, licence_id: UUID) -> TerritorialLicense:
    licence = await db.get(TerritorialLicense, licence_id)
    if licence is None:
        raise HTTPException(status_code=404, detail="Licence not found")
    return licence


# Moves the start and end of an existing licence. Audited.
@router.put("/licenses/{licence_id}", response_model=LicenseResponse)
async def change_license_window(
    licence_id: UUID, request: LicenseWindow, db: Session, admin: Admin
):
    licence = await _licence(db, licence_id)
    licence.avail_start, licence.avail_end = request.avail_start, request.avail_end
    _audit_licence(db, "licence_changed", admin, licence)
    await db.commit()
    return licence


# Removes a licence. The audit entry is written before the delete, in the same transaction.
@router.delete("/licenses/{licence_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_license(licence_id: UUID, db: Session, admin: Admin) -> Response:
    licence = await _licence(db, licence_id)
    _audit_licence(db, "licence_deleted", admin, licence)
    await db.delete(licence)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/unlicensed", response_model=list[UnlicensedTitle])
async def list_unlicensed_titles(
    db: Session,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Published titles with no licence running now where Wildframe is served.

    Licences that start later or cover only countries we do not serve do not
    count. No viewer sees these titles while TITLE_LICENCE_ENFORCEMENT is on. A
    title licensed in one served country is not listed, though hidden elsewhere.
    """
    now = utcnow()
    licensed = select(TerritorialLicense.content_id).where(
        TerritorialLicense.avail_start <= now, TerritorialLicense.avail_end > now
    )
    served = _codes(settings.ALLOWED_COUNTRIES) - _codes(settings.BLOCKED_COUNTRIES)
    if served:
        licensed = licensed.where(TerritorialLicense.territory.in_(served | {"GLOBAL"}))
    return list(
        await db.scalars(
            select(Content)
            .where(
                Content.status == ContentStatus.PUBLISHED,
                Content.deleted_at.is_(None),
                Content.id.not_in(licensed),
            )
            .order_by(Content.title, Content.id)
            .limit(limit)
            .offset(offset)
        )
    )


@public_router.get("/content/{content_id}/availability", response_model=Availability)
async def get_availability(
    content_id: UUID, db: Session, country: Annotated[str | None, Query(max_length=2)] = None
):
    """May this title be played in ``country`` now, and until when."""
    if not settings.TITLE_LICENCE_ENFORCEMENT:
        return Availability(available=True)
    until = await available_until(db, content_id, country_code(country))
    return Availability(available=until is not None, available_until=until)


@public_router.get("/availability", response_model=BatchAvailability)
async def filter_available(
    db: Session,
    content_id: Annotated[list[UUID], Query(max_length=100)],
    country: Annotated[str, Query(max_length=2)] = "",
):
    """The subset of the ``content_id`` values that may be shown in ``country`` now.

    Without a country, only titles with a GLOBAL licence.
    """
    if not settings.TITLE_LICENCE_ENFORCEMENT:
        return BatchAvailability(available=content_id)
    code = country_code(country)
    ids = [i for i in content_id if await available_until(db, i, code)]
    return BatchAvailability(available=ids)
