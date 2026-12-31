"""User-service child account schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# Body for linking a child account to a parent: both user ids, the relationship (parent or
# guardian), and how consent is checked (email code, document or credit card).
class ChildAccountCreate(BaseModel):
    child_user_id: UUID
    parent_user_id: UUID
    relationship: str = Field(default="parent", pattern="^(parent|guardian)$")
    verification_method: str = Field(
        default="email_otp", pattern="^(email_otp|document|credit_card)$"
    )


# What the child-account routes return: the link, and whether parental consent is verified and when.
class ChildAccountResponse(BaseModel):
    id: UUID
    child_user_id: UUID
    parent_user_id: UUID
    relationship: str
    parental_consent_verified: bool
    verification_method: str
    verified_at: datetime | None
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
