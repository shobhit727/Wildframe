"""Requests and responses for viewing profiles."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Name = Field(min_length=1, max_length=50)
PIN_PATTERN = r"^[0-9]{4,6}$"


class _Request(BaseModel):
    # A client that sends max_age, profile_id and the like is refused outright.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ViewingProfileCreate(_Request):
    kind: str = Field(pattern="^(adult|teen)$")
    name: str = Name
    avatar_key: str | None = Field(None, pattern=r"^[a-z0-9_-]{1,50}$")
    # Teen profiles only.
    birth_month: str | None = Field(None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    guardian_declaration_version: str | None = Field(None, max_length=20)


class ViewingProfileUpdate(_Request):
    name: str | None = Field(None, min_length=1, max_length=50)
    avatar_key: str | None = Field(None, pattern=r"^[a-z0-9_-]{1,50}$")
    age_limit: int | None = Field(None, ge=0)


class PinSet(_Request):
    pin: str = Field(pattern=PIN_PATTERN)


class ViewingProfileResponse(BaseModel):
    id: UUID
    kind: str
    name: str
    avatar_key: str | None
    status: str
    max_age: int
    age_limit: int | None
    # Teen profiles where the country now asks for one: locked until it is done.
    id_check_required: bool
    # A teen profile whose person is now an adult, waiting for the holder.
    needs_adult_confirmation: bool


class ViewingProfileList(BaseModel):
    profiles: list[ViewingProfileResponse]
    max_profiles: int
    has_pin: bool
    guardian_declaration_version: str
