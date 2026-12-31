"""Content rights schemas."""

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.core.licensing import ANYWHERE

# Two-letter codes that are not countries, so a licence for them would match nobody.
_NOT_COUNTRIES = {"EU", "UK"}


# The columns' lengths; PostgreSQL also refuses a NUL in any text.
_NO_NUL = r"^[^\x00]*$"
Text255 = Annotated[str, StringConstraints(max_length=255, pattern=_NO_NUL)]
Text50 = Annotated[str, StringConstraints(max_length=50, pattern=_NO_NUL)]
Text20 = Annotated[str, StringConstraints(max_length=20, pattern=_NO_NUL)]


class RightsHolderCreate(BaseModel):
    name: Text255
    type: Text50
    contact: Text255 | None = None


class LicenseWindow(BaseModel):
    """Start (inclusive) and end (exclusive), with a time zone."""

    avail_start: AwareDatetime
    avail_end: AwareDatetime

    @model_validator(mode="after")
    def _ends_after_it_starts(self) -> Self:
        if self.avail_end <= self.avail_start:
            raise ValueError("avail_end must be after avail_start")
        return self


# Request body for a new licence: which title, holder and territory (a country or GLOBAL), and the
# window.
class TerritorialLicenseCreate(LicenseWindow):
    content_id: UUID
    rights_holder_id: UUID
    territory: str
    exclusive: bool = True
    royalty_rate: Text20 = "0.30"

    @field_validator("territory")
    @classmethod
    def _country_or_global(cls, value: str) -> str:
        """Accept a two-letter country code or GLOBAL; EU and UK are not countries here, so they are
        refused."""
        code = value.strip().upper()
        is_country = len(code) == 2 and code.isascii() and code.isalpha()
        if code != ANYWHERE and (not is_country or code in _NOT_COUNTRIES):
            raise ValueError("territory must be an ISO 3166-1 alpha-2 country code or GLOBAL")
        return code


# A licence as returned to callers.
class LicenseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    content_id: UUID
    rights_holder_id: UUID
    territory: str
    exclusive: bool
    avail_start: datetime
    avail_end: datetime
    royalty_rate: str


# A published title that has no licence running now.
class UnlicensedTitle(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    slug: str


class Availability(BaseModel):
    available: bool
    available_until: datetime | None = None


class BatchAvailability(BaseModel):
    available: list[UUID]
