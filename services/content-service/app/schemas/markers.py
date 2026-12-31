"""Skip marker requests and answers."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

MarkerKind = Literal["recap", "intro", "credits"]
# The column is a PostgreSQL integer: about 596 hours in milliseconds.
MAX_MS = 2_147_483_647


class Marker(BaseModel):
    """One range in milliseconds. ``end_ms`` null means "to the end" (credits only)."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    kind: MarkerKind
    start_ms: int = Field(ge=0, le=MAX_MS)
    end_ms: int | None = Field(None, ge=0, le=MAX_MS)

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.end_ms is None:
            if self.kind != "credits":
                raise ValueError(f"{self.kind} needs an end")
        elif self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be after start_ms")
        return self


class MarkersRequest(BaseModel):
    """All markers of one version. An empty list clears them."""

    model_config = ConfigDict(extra="forbid")

    markers: list[Marker] = Field(max_length=3)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len({m.kind for m in self.markers}) != len(self.markers):
            raise ValueError("At most one marker of each kind")
        ordered = sorted(self.markers, key=lambda m: m.start_ms)
        for first, second in zip(ordered, ordered[1:], strict=False):
            if first.end_ms is None or second.start_ms < first.end_ms:
                raise ValueError(f"{first.kind} and {second.kind} overlap")
        return self


class MarkersResponse(BaseModel):
    """The editor's view: the markers and who set them last."""

    upload_id: UUID
    markers: list[Marker]
    updated_by: UUID | None
    updated_at: datetime | None
