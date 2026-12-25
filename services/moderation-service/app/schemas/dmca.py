"""Request bodies for copyright notices and official orders.

Free text is kept word for word (these are signed statements) minus control
characters. Responses are JSON and screens render it as text, never as HTML.
"""

import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _plain(value: str) -> str:
    value = _CONTROL_CHARS.sub("", value.replace("\r\n", "\n")).strip()
    if not value:
        raise ValueError("must contain text")
    return value


Line = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_plain)]
Text = Annotated[str, Field(min_length=1, max_length=4000), AfterValidator(_plain)]
# One address, so a message can never be given extra recipients.
Email = Annotated[str, Field(max_length=254, pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class _Body(BaseModel):
    # A sender cannot set status, creator or anything else the server decides.
    model_config = ConfigDict(extra="forbid")


class TakedownCreate(_Body):
    content_id: UUID
    claimant_name: Line
    reporter_email: Email
    claimant_address: Text
    country: Country
    work_description: Text
    reason: Text
    good_faith: Literal[True]
    accurate_and_authorised: Literal[True]
    signature: Line


class CounterNoticeCreate(_Body):
    name: Line
    address: Text
    counter_reason: Text
    removed_by_mistake: Literal[True]
    consent_to_jurisdiction: Literal[True]
    signature: Line


class NoticeDecision(_Body):
    decision: Literal["accept", "reject"]
    reason: Text


class Reason(_Body):
    reason: Text


class OrderCreate(_Body):
    reference: Line
    authority: Line
    country: Country
    content_id: UUID | None = None
    instructions: Text
    received_at: AwareDatetime
    deadline_at: AwareDatetime

    @model_validator(mode="after")
    def _deadline_follows_receipt(self) -> "OrderCreate":
        if self.deadline_at <= self.received_at:
            raise ValueError("deadline_at must be after received_at")
        return self


class OrderComplete(_Body):
    outcome: Text
    hide_title: bool = False


__all__ = [
    "CounterNoticeCreate",
    "NoticeDecision",
    "OrderComplete",
    "OrderCreate",
    "Reason",
    "TakedownCreate",
]
