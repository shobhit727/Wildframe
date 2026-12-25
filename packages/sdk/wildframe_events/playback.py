"""``playback.segment.v1``: what one playback session watched, piece by piece.

Topic ``playback.segments``. Producer: streaming-service, through its outbox.
Consumer: analytics-service. The record is built from what the server saw, never
from a total the player claims.

One **segment** covers at most one stretch of a session. The producer closes a
segment every five minutes, at the end of the session, and at 00:00 UTC, so a
segment never spans two UTC days.

Envelope: ``DomainEvent(topic=Topic.PLAYBACK_SEGMENTS, key=str(session_id),
producer="streaming-service", payload=segment.to_payload())``. The key keeps one
session's segments in order. Consumers must still accept any order and repeats:
``segment_id`` is the idempotency key, and a redelivery of it carries the same
values.

Payload fields (all times are RFC 3339 with an offset; media positions are whole
seconds of the title, speed not applied):

=====================  ========================================================
``schema``             Always ``"playback.segment.v1"``.
``idempotency_key``    ``segment:{segment_id}``.
``segment_id``         UUID, new for each segment.
``session_id``         UUID of the playback session.
``seq``                0, 1, 2 ... within the session.
``content_id``         UUID of the title (the series, for an episode).
``episode_id``         UUID of the episode, or null.
``season_number``      Set together with ``episode_number`` for an episode, so
``episode_number``     that "the next episode" can be found. Null otherwise.
``studio_id``          UUID of the owning studio, or null if none is recorded.
``profile_hash``       ``pseudonym(key, "profile", profile_id)``. A viewer is a
                       viewing profile.
``account_hash``       ``pseudonym(key, "account", user_id)``. Used only to find
                       a deleted account's rows.
``country``            Two capital letters: the country decided by the country
                       check at session start. No address is sent.
``device_class``       One of ``DEVICE_CLASSES``.
``plan_kind``          One of ``PLAN_KINDS``, as it was at session start.
``internal_reason``    Null for a real viewer, else one of ``INTERNAL_REASONS``.
``session_started_at`` When the session began.
``started_at``         When this segment began.
``ended_at``           When it ended; not before ``started_at``, same UTC day
                       (midnight that closes the day is allowed).
``watched_seconds``    Media seconds watched in this segment only (not a running
                       total), after the producer's server-time allowance.
                       Repeats count. 0 to ``MAX_SEGMENT_WATCHED_SECONDS``.
``covered_ranges``     ``[[start, end], ...]``, half open, sorted, not touching:
                       the parts of the title seen in this segment. A seek adds
                       nothing.
``runtime_seconds``    Length of the title or episode.
``credits_start_seconds``  Where the closing credits begin, or null.
``is_final``           True on the session's last segment.
=====================  ========================================================

Compatibility: v1 is frozen. A later producer may add optional fields, which a
v1 reader ignores; anything that removes, renames or changes the meaning of a
field is ``playback.segment.v2``.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass, fields
from datetime import UTC, datetime, time, timedelta
from typing import Any, Mapping, Optional, Tuple
from uuid import UUID

SEGMENT_SCHEMA = "playback.segment.v1"

DEVICE_CLASSES = ("tv", "phone", "tablet", "computer", "other")
PLAN_KINDS = ("subscription", "purchase", "free", "none")
INTERNAL_REASONS = (
    "staff",
    "studio_member",
    "preview",
    "screener",
    "test",
    "unreleased",
)
MAX_SEGMENT_WATCHED_SECONDS = 900
MAX_RUNTIME_SECONDS = 24 * 60 * 60

_HASH = re.compile(r"^[0-9a-f]{64}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")


def pseudonym(key: str | bytes, kind: str, identifier: UUID) -> str:
    """Keyed hash that stands for a profile or an account in playback records.

    ``key`` is a secret shared by the producer and whoever deletes an account's
    records. ``kind`` keeps the two kinds of id apart.
    """
    if kind not in ("profile", "account"):
        raise ValueError(f"unknown pseudonym kind: {kind}")
    secret = key.encode() if isinstance(key, str) else key
    if len(secret) < 32:
        raise ValueError("the pseudonym key must be at least 32 bytes")
    return hmac.new(secret, f"{kind}:{identifier}".encode(), hashlib.sha256).hexdigest()


def _uuid(data: Mapping[str, Any], name: str) -> UUID:
    value = data[name]
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a UUID string")
    return UUID(value)


def _int(data: Mapping[str, Any], name: str, low: int, high: int) -> int:
    value = data[name]
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")
    return value


def _instant(data: Mapping[str, Any], name: str) -> datetime:
    value = data[name]
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an RFC 3339 string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"{name} must carry an offset")
    return parsed.astimezone(UTC)


def _ranges(value: Any, runtime: int) -> Tuple[Tuple[int, int], ...]:
    if not isinstance(value, (list, tuple)) or len(value) > 500:
        raise ValueError("covered_ranges must be a list of at most 500 pairs")
    out: list[Tuple[int, int]] = []
    previous_end = -1
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("each covered range is [start, end]")
        start, end = pair
        if type(start) is not int or type(end) is not int:
            raise ValueError("range bounds must be integers")
        if not (previous_end < start < end <= runtime):
            raise ValueError("ranges must be sorted, apart and inside the runtime")
        out.append((start, end))
        previous_end = end
    return tuple(out)


@dataclass(frozen=True, kw_only=True)
class PlaybackSegment:
    """One ``playback.segment.v1`` record. See the module text for each field."""

    segment_id: UUID
    session_id: UUID
    seq: int
    content_id: UUID
    episode_id: Optional[UUID] = None
    season_number: Optional[int] = None
    episode_number: Optional[int] = None
    studio_id: Optional[UUID] = None
    profile_hash: str
    account_hash: str
    country: str
    device_class: str
    plan_kind: str
    internal_reason: Optional[str] = None
    session_started_at: datetime
    started_at: datetime
    ended_at: datetime
    watched_seconds: int
    covered_ranges: Tuple[Tuple[int, int], ...]
    runtime_seconds: int
    credits_start_seconds: Optional[int] = None
    is_final: bool

    def to_payload(self) -> dict[str, Any]:
        """The JSON payload; raises ValueError if the values are not valid."""
        payload: dict[str, Any] = {
            "schema": SEGMENT_SCHEMA,
            "idempotency_key": f"segment:{self.segment_id}",
        }
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, UUID):
                value = str(value)
            elif isinstance(value, datetime):
                value = value.isoformat()
            elif item.name == "covered_ranges":
                value = [list(pair) for pair in value]
            payload[item.name] = value
        PlaybackSegment.from_payload(payload)
        return payload

    @classmethod
    def from_payload(cls, data: Mapping[str, Any]) -> "PlaybackSegment":
        """Parse and check a payload; raises ValueError on anything invalid."""
        try:
            return cls._parse(data)
        except KeyError as exc:
            raise ValueError(f"missing field {exc.args[0]}") from None
        except TypeError as exc:
            raise ValueError(f"malformed payload: {exc}") from None

    @classmethod
    def _parse(cls, data: Mapping[str, Any]) -> "PlaybackSegment":
        if data["schema"] != SEGMENT_SCHEMA:
            raise ValueError(f"unsupported schema {data['schema']!r}")
        for name, allowed in (
            ("device_class", DEVICE_CLASSES),
            ("plan_kind", PLAN_KINDS),
        ):
            if data[name] not in allowed:
                raise ValueError(f"{name} must be one of {allowed}")
        reason = data.get("internal_reason")
        if reason is not None and reason not in INTERNAL_REASONS:
            raise ValueError(f"internal_reason must be one of {INTERNAL_REASONS}")
        for name in ("profile_hash", "account_hash"):
            if not isinstance(data[name], str) or not _HASH.match(data[name]):
                raise ValueError(f"{name} must be 64 lowercase hex characters")
        if not isinstance(data["country"], str) or not _COUNTRY.match(data["country"]):
            raise ValueError("country must be two capital letters")
        if type(data["is_final"]) is not bool:
            raise ValueError("is_final must be a boolean")

        episode = data.get("episode_id") is not None
        numbered = ("season_number", "episode_number")
        if any((data.get(n) is not None) != episode for n in numbered):
            raise ValueError("season and episode numbers go with episode_id")

        runtime = _int(data, "runtime_seconds", 1, MAX_RUNTIME_SECONDS)
        credits = data.get("credits_start_seconds")
        if credits is not None:
            credits = _int(data, "credits_start_seconds", 1, runtime)
        session_started_at = _instant(data, "session_started_at")
        started_at = _instant(data, "started_at")
        ended_at = _instant(data, "ended_at")
        next_midnight = datetime.combine(started_at.date() + timedelta(days=1), time(), UTC)
        if not session_started_at <= started_at <= ended_at <= next_midnight:
            raise ValueError("times must be in order and inside one UTC day")

        return cls(
            segment_id=_uuid(data, "segment_id"),
            session_id=_uuid(data, "session_id"),
            seq=_int(data, "seq", 0, 1_000_000),
            content_id=_uuid(data, "content_id"),
            episode_id=_uuid(data, "episode_id") if episode else None,
            season_number=(_int(data, "season_number", 0, 10_000) if episode else None),
            episode_number=(_int(data, "episode_number", 0, 100_000) if episode else None),
            studio_id=(_uuid(data, "studio_id") if data.get("studio_id") is not None else None),
            profile_hash=data["profile_hash"],
            account_hash=data["account_hash"],
            country=data["country"],
            device_class=data["device_class"],
            plan_kind=data["plan_kind"],
            internal_reason=reason,
            session_started_at=session_started_at,
            started_at=started_at,
            ended_at=ended_at,
            watched_seconds=_int(data, "watched_seconds", 0, MAX_SEGMENT_WATCHED_SECONDS),
            covered_ranges=_ranges(data["covered_ranges"], runtime),
            runtime_seconds=runtime,
            credits_start_seconds=credits,
            is_final=data["is_final"],
        )
