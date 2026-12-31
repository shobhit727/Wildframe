"""Auth-service age verification schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# The body of an age check: user, declared age (0-120), country or region code, and the way the age
# was checked (self_declare, document or id_check). The document type is optional.
class AgeVerifyRequest(BaseModel):
    user_id: UUID
    declared_age: int = Field(..., ge=0, le=120)
    jurisdiction: str = Field(..., min_length=2, max_length=10)
    verification_method: str = Field(
        default="self_declare", pattern="^(self_declare|document|id_check)$"
    )
    document_type: str | None = None


# The result of an age check: the verified age, whether the user counts as a minor, the age of
# consent for that region, and the jwt_claim values that are put in the user's token.
class AgeVerifyResponse(BaseModel):
    user_id: UUID
    verified_age: int | None
    is_minor: bool
    jurisdiction: str
    consent_minor_age: int
    verified: bool
    verified_at: datetime | None
    jwt_claim: dict  # age_verified, is_minor, minor_flag

    model_config = ConfigDict(from_attributes=True)
