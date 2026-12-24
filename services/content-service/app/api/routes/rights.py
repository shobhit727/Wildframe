"""Rights holders, territorial licences, and who may see a title where."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import get_admin_identity
from app.core.database import get_db
from app.core.licensing import available_until, utcnow
from app.core.settings import settings
from app.models import Content, ContentStatus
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

# Administration: every route here needs an administrator.
router = APIRouter(prefix="/rights", tags=["rights"], dependencies=[Depends(get_admin_identity)])
# Availability answers, for playback and search. They reveal no licence terms.
public_router = APIRouter(tags=["rights"])


@router.post("/holders", status_code=201)
async def create_holder(request: RightsHolderCreate, db: Session) -> dict:
    holder = RightsHolder(name=request.name, type=request.type, contact=request.contact)
    db.add(holder)
    await db.commit()
    return {"id": str(holder.id), **request.model_dump()}


@router.get("/holders")
async def list_holders(db: Session) -> list[dict]:
    holders = await db.scalars(select(RightsHolder).order_by(RightsHolder.name, RightsHolder.id))
    return [
        {"id": str(h.id), "name": h.name, "type": h.type, "contact": h.contact} for h in holders
    ]


@router.post("/licenses", status_code=201, response_model=LicenseResponse)
async def create_license(request: TerritorialLicenseCreate, db: Session):
    if await db.get(Content, request.content_id) is None:
        raise HTTPException(status_code=404, detail="Content not found")
    if await db.get(RightsHolder, request.rights_holder_id) is None:
        raise HTTPException(status_code=404, detail="Rights holder not found")
    licence = TerritorialLicense(**request.model_dump())
    db.add(licence)
    await db.commit()
    return licence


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


@router.put("/licenses/{licence_id}", response_model=LicenseResponse)
async def change_license_window(licence_id: UUID, request: LicenseWindow, db: Session):
    licence = await _licence(db, licence_id)
    licence.avail_start, licence.avail_end = request.avail_start, request.avail_end
    await db.commit()
    return licence


@router.delete("/licenses/{licence_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_license(licence_id: UUID, db: Session) -> Response:
    await db.delete(await _licence(db, licence_id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/unlicensed", response_model=list[UnlicensedTitle])
async def list_unlicensed_titles(
    db: Session,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Published titles with no running or future licence.

    These disappear for users when TITLE_LICENCE_ENFORCEMENT is switched on.
    """
    licensed = select(TerritorialLicense.content_id).where(TerritorialLicense.avail_end > utcnow())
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
    until = await available_until(db, content_id, country) if country else None
    return Availability(available=until is not None, available_until=until)


@public_router.get("/availability", response_model=BatchAvailability)
async def filter_available(
    db: Session,
    country: Annotated[str, Query(min_length=2, max_length=2)],
    content_id: Annotated[list[UUID], Query(max_length=100)],
):
    """The subset of the ``content_id`` values that may be shown in ``country`` now."""
    if not settings.TITLE_LICENCE_ENFORCEMENT:
        return BatchAvailability(available=content_id)
    ids = [i for i in content_id if await available_until(db, i, country)]
    return BatchAvailability(available=ids)
