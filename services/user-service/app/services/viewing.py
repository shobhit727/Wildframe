"""Rules for viewing profiles. Ages and limits are decided here, never by a client."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from wildframe_compliance.ages import ADULT_AGE, age_from_month, today_utc
from wildframe_compliance.launch_regions import (
    ID_CHECK,
    SELF_DECLARED,
    TEEN_MIN_AGE,
    launch_region,
)

from app.models import AccountPin, AdultEvidence, GuardianDeclaration, ViewingProfile
from app.models.viewing import MAX_PROFILES
from app.schemas.viewing import (
    ViewingProfileCreate,
    ViewingProfileResponse,
    ViewingProfileUpdate,
)
from app.security.manager import PasswordManager

logger = logging.getLogger(__name__)

GUARDIAN_DECLARATION_VERSION = "1"
PIN_MAX_ATTEMPTS = 5
PIN_LOCKOUT = timedelta(minutes=15)
PIN_MAX_LOCKOUT = timedelta(hours=24)


def _refuse(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


def _age(profile: ViewingProfile) -> int:
    assert profile.birth_year is not None and profile.birth_month is not None
    return age_from_month(profile.birth_year, profile.birth_month)


def max_age(profile: ViewingProfile) -> int:
    """The highest title age this profile may watch."""
    if profile.kind == "adult":
        return ADULT_AGE
    age = min(_age(profile), ADULT_AGE - 1)
    return age if profile.age_limit is None else min(profile.age_limit, age)


async def evidence_methods(db: AsyncSession, user_id: UUID) -> set[str]:
    rows = await db.execute(
        select(AdultEvidence.method).where(
            AdultEvidence.account_user_id == user_id, AdultEvidence.revoked_at.is_(None)
        )
    )
    return set(rows.scalars())


def id_check_missing(country: str | None, evidence: set[str]) -> bool:
    """A teen profile here now needs an identity check that has not happened."""
    region = launch_region(country)
    since = region.teen_needs_id_check_from if region else None
    return since is not None and today_utc() >= since and ID_CHECK not in evidence


def effective_status(profile: ViewingProfile, evidence: set[str]) -> str:
    """The stored status, or ``locked`` while a required identity check is missing.

    Anything that lets a profile be used must ask this, not ``profile.status``.
    """
    if (
        profile.status == "active"
        and profile.kind == "teen"
        and id_check_missing(profile.created_country, evidence)
    ):
        return "locked"
    return profile.status


async def present(
    db: AsyncSession, user_id: UUID, profile: ViewingProfile
) -> ViewingProfileResponse:
    return view(profile, await evidence_methods(db, user_id))


def view(profile: ViewingProfile, evidence: set[str]) -> ViewingProfileResponse:
    return ViewingProfileResponse(
        id=profile.id,
        kind=profile.kind,
        name=profile.name,
        avatar_key=profile.avatar_key,
        status=effective_status(profile, evidence),
        id_check_required=profile.kind == "teen"
        and id_check_missing(profile.created_country, evidence),
        max_age=max_age(profile),
        age_limit=profile.age_limit,
        needs_adult_confirmation=profile.kind == "teen" and _age(profile) >= ADULT_AGE,
    )


async def _live(db: AsyncSession, user_id: UUID) -> list[ViewingProfile]:
    rows = await db.execute(
        select(ViewingProfile)
        .where(ViewingProfile.account_user_id == user_id, ViewingProfile.status != "deleted")
        .order_by(ViewingProfile.slot)
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars())


async def _insert(db: AsyncSession, user_id: UUID, **values) -> ViewingProfile:
    """Put a profile in the first free slot; the unique slot settles races."""
    for _ in range(MAX_PROFILES):
        taken = {p.slot for p in await _live(db, user_id)}
        free = [s for s in range(1, MAX_PROFILES + 1) if s not in taken]
        if not free:
            break
        profile = ViewingProfile(account_user_id=user_id, slot=free[0], **values)
        try:
            async with db.begin_nested():
                db.add(profile)
                await db.flush()
            return profile
        except IntegrityError:
            continue
    raise _refuse(status.HTTP_409_CONFLICT, f"An account has at most {MAX_PROFILES} profiles")


async def ensure_adult_profile(db: AsyncSession, user_id: UUID) -> None:
    if any(p.kind == "adult" for p in await _live(db, user_id)):
        return
    slot_one = ViewingProfile(account_user_id=user_id, slot=1, kind="adult", name="Profile 1")
    try:
        async with db.begin_nested():
            db.add(slot_one)
            await db.flush()
    except IntegrityError:
        pass  # A concurrent request made it.
    await db.commit()


async def list_profiles(db: AsyncSession, user_id: UUID) -> list[ViewingProfile]:
    await ensure_adult_profile(db, user_id)
    return await _live(db, user_id)


async def get_profile(db: AsyncSession, user_id: UUID, profile_id: UUID) -> ViewingProfile:
    """Another account's profile answers exactly like one that does not exist."""
    profile = next((p for p in await _live(db, user_id) if p.id == profile_id), None)
    if profile is None:
        raise _refuse(status.HTTP_404_NOT_FOUND, "Profile not found")
    return profile


async def record_declared_adult(db: AsyncSession, user_id: UUID, country: str | None) -> None:
    """Keep, once, that the holder gave an adult birth date at sign-up."""
    existing = await db.execute(
        select(AdultEvidence.id)
        .where(AdultEvidence.account_user_id == user_id, AdultEvidence.method == SELF_DECLARED)
        .limit(1)
    )
    if existing.first() is None:
        db.add(AdultEvidence(account_user_id=user_id, method=SELF_DECLARED, country=country))
    await db.commit()


# --- PIN ---------------------------------------------------------------------


async def lock_account(db: AsyncSession, user_id: UUID) -> AccountPin:
    """The account's row, locked until commit."""
    query = (
        select(AccountPin)
        .where(AccountPin.account_user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    row = (await db.execute(query)).scalar_one_or_none()
    if row is None:
        try:
            async with db.begin_nested():
                db.add(AccountPin(account_user_id=user_id))
                await db.flush()
        except IntegrityError:
            pass
        row = (await db.execute(query)).scalar_one()
    return row


async def has_pin(db: AsyncSession, user_id: UUID) -> bool:
    row = await db.get(AccountPin, user_id, populate_existing=True)
    return row is not None and row.pin_hash is not None


async def check_pin(db: AsyncSession, user_id: UUID, pin: str) -> None:
    """Raise unless ``pin`` is right. The attempt is counted before it is checked,
    under a row lock, so parallel guesses cannot exceed the limit. Commits."""
    row = await lock_account(db, user_id)
    if row.pin_hash is None:
        await db.commit()
        raise _refuse(status.HTTP_403_FORBIDDEN, "No PIN is set for this account")
    now = datetime.now(UTC)
    until = row.locked_until
    if until is not None and until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    if until is not None and until > now:
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many wrong PINs. Try again later.",
            headers={"Retry-After": str(int((until - now).total_seconds()) + 1)},
        )
    pin_hash = row.pin_hash
    row.failed_attempts += 1
    if row.failed_attempts >= PIN_MAX_ATTEMPTS:
        row.locked_until = now + min(PIN_LOCKOUT * 2 ** min(row.lockouts, 10), PIN_MAX_LOCKOUT)
        row.lockouts += 1
        row.failed_attempts = 0
    await db.commit()
    if not await asyncio.to_thread(PasswordManager.verify_password, pin, pin_hash):
        raise _refuse(status.HTTP_403_FORBIDDEN, "Wrong PIN")
    row = await lock_account(db, user_id)
    row.failed_attempts, row.lockouts, row.locked_until = 0, 0, None
    await db.commit()


async def set_pin(db: AsyncSession, user_id: UUID, pin: str) -> None:
    pin_hash = await asyncio.to_thread(PasswordManager.hash_password, pin)
    row = await lock_account(db, user_id)
    row.pin_hash = pin_hash
    row.failed_attempts, row.lockouts, row.locked_until = 0, 0, None
    for profile in await _live(db, user_id):
        profile.token_version += 1
    await db.commit()


async def remove_pin(db: AsyncSession, user_id: UUID) -> None:
    row = await lock_account(db, user_id)
    if any(p.kind == "teen" for p in await _live(db, user_id)):
        raise _refuse(status.HTTP_409_CONFLICT, "A PIN is required while a teen profile exists")
    row.pin_hash = None
    await db.commit()


# --- changes -----------------------------------------------------------------


async def create_adult_profile(
    db: AsyncSession, user_id: UUID, request: ViewingProfileCreate, country: str | None
) -> ViewingProfile:
    if request.birth_month or request.guardian_declaration_version:
        raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY, "An adult profile takes no birth month")
    await ensure_adult_profile(db, user_id)
    profile = await _insert(
        db,
        user_id,
        kind="adult",
        name=request.name,
        avatar_key=request.avatar_key,
        created_country=country,
    )
    await db.commit()
    return profile


def teen_birth_month(request: ViewingProfileCreate, min_age: int = TEEN_MIN_AGE) -> tuple[int, int]:
    """The month of birth of a teen profile, refused unless it gives a teen."""
    if not request.birth_month:
        raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY, "A teen profile needs a birth month")
    year, month = (int(part) for part in request.birth_month.split("-"))
    if not 1 <= year or not min_age <= age_from_month(year, month) < ADULT_AGE:
        raise _refuse(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"A teen profile is for ages {min_age} to {ADULT_AGE - 1}",
        )
    if request.guardian_declaration_version != GUARDIAN_DECLARATION_VERSION:
        raise _refuse(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Declare that you are this young person's parent or guardian",
        )
    return year, month


async def create_teen_profile(
    db: AsyncSession, user_id: UUID, request: ViewingProfileCreate, country: str | None
) -> ViewingProfile:
    """The caller has proved they hold the account and that it has a paid plan."""
    region = launch_region(country)
    if region is None or country is None:
        raise _refuse(status.HTTP_403_FORBIDDEN, "Teen profiles are not offered in this country")
    year, month = teen_birth_month(request, region.teen_min_age)
    await ensure_adult_profile(db, user_id)
    if (await lock_account(db, user_id)).pin_hash is None:
        raise _refuse(status.HTTP_409_CONFLICT, "Set an account PIN first")
    evidence = await evidence_methods(db, user_id)
    if id_check_missing(country, evidence):
        raise _refuse(status.HTTP_403_FORBIDDEN, "An identity check is needed first")
    profile = await _insert(
        db,
        user_id,
        kind="teen",
        name=request.name,
        avatar_key=request.avatar_key,
        birth_year=year,
        birth_month=month,
        created_country=country,
    )
    if not evidence:
        db.add(AdultEvidence(account_user_id=user_id, method=SELF_DECLARED, country=country))
    db.add(
        GuardianDeclaration(
            profile_id=profile.id,
            account_user_id=user_id,
            text_version=GUARDIAN_DECLARATION_VERSION,
            country=country,
            method=SELF_DECLARED,
        )
    )
    await db.commit()
    return profile


async def update_profile(
    db: AsyncSession, user_id: UUID, profile_id: UUID, request: ViewingProfileUpdate
) -> ViewingProfile:
    await lock_account(db, user_id)
    profile = await get_profile(db, user_id, profile_id)
    sent = request.model_fields_set
    if "name" in sent and request.name is not None:
        profile.name = request.name
    if "avatar_key" in sent:
        profile.avatar_key = request.avatar_key
    if "age_limit" in sent:
        if profile.kind != "teen":
            raise _refuse(status.HTTP_422_UNPROCESSABLE_ENTITY, "Only a teen profile has a limit")
        if request.age_limit is not None and request.age_limit > _age(profile):
            raise _refuse(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "A limit cannot be above the teen's age"
            )
        profile.age_limit = request.age_limit
        profile.token_version += 1
    await db.commit()
    return profile


async def set_locked(
    db: AsyncSession, user_id: UUID, profile_id: UUID, locked: bool
) -> ViewingProfile:
    await lock_account(db, user_id)
    profile = await get_profile(db, user_id, profile_id)
    if locked and profile.kind == "adult":
        await _keep_one_adult(db, user_id, profile)
    if not locked and profile.kind == "teen":
        if id_check_missing(profile.created_country, await evidence_methods(db, user_id)):
            raise _refuse(status.HTTP_403_FORBIDDEN, "An identity check is needed first")
    profile.status = "locked" if locked else "active"
    profile.token_version += 1
    await db.commit()
    return profile


async def _keep_one_adult(db: AsyncSession, user_id: UUID, leaving: ViewingProfile) -> None:
    others = [p for p in await _live(db, user_id) if p.id != leaving.id]
    if not any(p.kind == "adult" and p.status == "active" for p in others):
        raise _refuse(status.HTTP_409_CONFLICT, "An account keeps one usable adult profile")


async def delete_profile(db: AsyncSession, user_id: UUID, profile_id: UUID) -> None:
    await lock_account(db, user_id)
    profile = await get_profile(db, user_id, profile_id)
    if profile.kind == "adult":
        await _keep_one_adult(db, user_id, profile)
    profile.status = "deleted"
    profile.token_version += 1
    profile.slot = None
    profile.name = ""
    profile.avatar_key = profile.birth_year = profile.birth_month = profile.age_limit = None
    declarations = await db.execute(
        select(GuardianDeclaration).where(
            GuardianDeclaration.profile_id == profile.id,
            GuardianDeclaration.withdrawn_at.is_(None),
        )
    )
    for declaration in declarations.scalars():
        declaration.withdrawn_at = datetime.now(UTC)
    await db.commit()


async def convert_to_adult(db: AsyncSession, user_id: UUID, profile_id: UUID) -> ViewingProfile:
    await lock_account(db, user_id)
    profile = await get_profile(db, user_id, profile_id)
    if profile.kind != "teen" or _age(profile) < ADULT_AGE:
        raise _refuse(status.HTTP_409_CONFLICT, "Only a teen profile of an adult can be converted")
    profile.kind = "adult"
    profile.birth_year = profile.birth_month = profile.age_limit = None
    profile.token_version += 1
    await db.commit()
    return profile
