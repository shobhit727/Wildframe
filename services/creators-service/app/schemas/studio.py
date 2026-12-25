"""Request and response bodies of the studio routes."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models import StudioRole, StudioStatus


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MyStudio(BaseModel):
    studio_id: UUID
    name: str
    status: StudioStatus
    role: StudioRole
    all_titles: bool
    two_person_approval: bool


class Member(BaseModel):
    user_id: UUID
    role: StudioRole
    all_titles: bool
    content_ids: list[UUID] = []


class MemberChange(_Body):
    role: StudioRole | None = None
    all_titles: bool | None = None
    content_ids: list[UUID] | None = Field(None, max_length=500)


class InvitationCreate(_Body):
    email: str = Field(..., max_length=254, pattern=r"^\s*[^@\s]+@[^@\s]+\s*$")
    role: StudioRole
    all_titles: bool | None = None


class InvitationCreated(BaseModel):
    id: UUID
    token: str
    expires_at: datetime


class InvitationAccept(_Body):
    token: str = Field(..., min_length=1, max_length=128)


class StudioSettings(_Body):
    two_person_approval: bool


class AuditEvent(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    actor_id: UUID
    action: str
    object_type: str
    object_id: UUID | None
    outcome: str
    source_ip: str
    created_at: datetime


class StudioAccess(BaseModel):
    allowed: bool
    role: StudioRole | None = None
    all_titles: bool = False
