"""Pydantic v2 schemas for the Creators service."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------- CreatorAccount
class CreatorAccountCreate(BaseModel):
    display_name: str = Field("", max_length=255)
    bio: str = Field("", max_length=2000)
    region_code: str = Field("US", max_length=8)
    currency: str = Field("USD", max_length=8)


# Fields a creator may change on their own profile. Every field is optional.
class CreatorAccountUpdate(BaseModel):
    display_name: Optional[str] = Field(None, max_length=255)
    bio: Optional[str] = Field(None, max_length=2000)
    region_code: Optional[str] = Field(None, max_length=8)
    currency: Optional[str] = Field(None, max_length=8)
    stripe_connect_account_id: Optional[str] = Field(None, max_length=255)


# A creator account as the API returns it: profile, KYC state and timestamps.
class CreatorAccountResponse(BaseModel):
    id: UUID
    user_id: UUID
    display_name: str
    bio: str
    region_code: str
    currency: str
    stripe_connect_account_id: Optional[str]
    kyc_status: str  # "pending" | "verified" | "rejected" | "suspended"
    kyc_verified_at: Optional[datetime]
    is_active: bool
    created_at: datetime
    updated_at: datetime


# ----------------------------------------------------------------- EffectiveFloor
class EffectiveFloorCreate(BaseModel):
    per_minute_amount: Decimal = Field(..., ge=0, max_digits=20, decimal_places=8)
    currency: str = Field("USD", max_length=8)
    reason: Optional[str] = Field(None, max_length=500)


# A stored per-minute floor as the API returns it.
class EffectiveFloorResponse(BaseModel):
    id: UUID
    creator_id: UUID
    per_minute_amount: Decimal
    currency: str
    effective_from: datetime
    last_adjusted_at: Optional[datetime]
    reason: Optional[str]


# -------------------------------------------------------------------- CreatorPoolBalance
class PoolContributionRequest(BaseModel):
    cents: int = Field(..., ge=0)


# A creator's pool balance in cents: what was accrued and what was contributed.
class CreatorPoolBalanceResponse(BaseModel):
    id: UUID
    creator_id: UUID
    accrued_cents: int
    contributed_cents: int
    last_payout_at: Optional[datetime]


# -------------------------------------------------------------------- Milestone
class MilestoneCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    total_cents: int = Field(0, ge=0)
    currency: str = Field("USD", max_length=8)
    goal: Optional[str] = Field(None, max_length=1000)


# A milestone as the API returns it.
class MilestoneResponse(BaseModel):
    id: UUID
    title: str
    creator_id: UUID
    status: str  # "draft" | "funding" | "completed" | "killed"
    total_cents: int
    currency: str
    goal: Optional[str]
    kill_reason: Optional[str]
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------- MilestoneTranche
class TrancheCreate(BaseModel):
    threshold: int = Field(..., ge=0, le=100)
    amount_cents: int = Field(0, ge=0)
    release_condition: Optional[str] = Field(None, max_length=1000)


# One tranche (a part of a milestone's payment) as the API returns it.
class MilestoneTrancheResponse(BaseModel):
    id: UUID
    milestone_id: UUID
    threshold: int
    amount_cents: int
    status: str  # "locked" | "released" | "rolled_back"
    release_condition: Optional[str]
    released_at: Optional[datetime]


# ----------------------------------------------------------------- PayoutLedger
class PayoutAccrualRequest(BaseModel):
    period_start: datetime
    period_end: datetime
    view_minutes: int = Field(0, ge=0)
    earned_cents: int = Field(0, ge=0)
    stripe_fee_cents: int = Field(0, ge=0)


# One payout ledger row as the API returns it.
class PayoutLedgerResponse(BaseModel):
    id: UUID
    creator_id: UUID
    idempotency_key: str
    period_start: datetime
    period_end: datetime
    view_minutes: int
    floor_cents: int
    pool_topup_cents: int
    share_cents: int
    stripe_fee_cents: int
    net_cents: int
    stripe_transfer_id: Optional[str]
    status: str  # "accrued" | "transferred" | "failed"
    created_at: datetime


class CreatorInvitationCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    user_id: UUID
    contract_reference: str = Field(..., min_length=1, max_length=255)


class CreatorAccessChange(BaseModel):
    reason: str = Field("", max_length=500)


# An invitation (contract reference and status) as the API returns it.
class CreatorInvitationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: UUID
    contract_reference: str
    status: str


class CreatorAccessResponse(BaseModel):
    allowed: bool
    status: str


# A creator account that has no invitation yet; the admin list shows these.
class UninvitedCreatorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    display_name: str
    is_active: bool
    created_at: datetime
