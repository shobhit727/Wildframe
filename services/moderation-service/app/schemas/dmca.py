"""Request bodies for copyright notices and official orders.

Free text is stored as plain text: tags and control characters are removed, so
no admin screen or e-mail can be handed markup.
"""

import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_TAGS = re.compile(r"<[a-zA-Z!/?][^<>]*>?")


def _plain(value: str) -> str:
    value = _CONTROL_CHARS.sub("", value.replace("\r\n", "\n"))
    while True:
        cleaned = _TAGS.sub("", value)
        if cleaned == value:
            break
        value = cleaned
    value = value.strip()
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
