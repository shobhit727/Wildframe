"""The ``playback.segment.v1`` contract."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from wildframe_events.playback import PlaybackSegment, pseudonym

KEY = "k" * 32
START = datetime(2027, 3, 1, 23, 55, tzinfo=UTC)


def segment(**overrides) -> PlaybackSegment:
    values = {
        "segment_id": uuid.uuid4(),
        "session_id": uuid.uuid4(),
        "seq": 0,
        "content_id": uuid.uuid4(),
        "profile_hash": pseudonym(KEY, "profile", uuid.uuid4()),
        "account_hash": pseudonym(KEY, "account", uuid.uuid4()),
        "country": "IN",
        "device_class": "tv",
        "plan_kind": "subscription",
        "session_started_at": START,
        "started_at": START,
        "ended_at": START + timedelta(minutes=5),
        "watched_seconds": 300,
        "covered_ranges": ((0, 300),),
        "runtime_seconds": 6000,
        "is_final": False,
    }
    values.update(overrides)
    return PlaybackSegment(**values)


def test_payload_survives_json():
    original = segment(
        episode_id=uuid.uuid4(), season_number=1, episode_number=2, studio_id=uuid.uuid4()
    )
    payload = json.loads(json.dumps(original.to_payload()))
    assert payload["schema"] == "playback.segment.v1"
    assert payload["idempotency_key"] == f"segment:{original.segment_id}"
    assert PlaybackSegment.from_payload(payload) == original


def test_later_optional_fields_are_ignored():
    original = segment()
    payload = original.to_payload() | {"something_new": 1}
    assert PlaybackSegment.from_payload(payload) == original


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "playback.segment.v2"},
        {"watched_seconds": 901},
        {"watched_seconds": -1},
        {"watched_seconds": "10"},
        {"covered_ranges": [[0, 10], [10, 20]]},
        {"covered_ranges": [[0, 6001]]},
        {"covered_ranges": [[5, 5]]},
        {"profile_hash": "abc"},
        {"country": "in"},
        {"device_class": "watch"},
        {"plan_kind": "gift"},
        {"internal_reason": "curious"},
        {"ended_at": "2027-03-02T00:00:01+00:00"},
        {"ended_at": "2027-03-01T23:54:00+00:00"},
        {"started_at": "2027-03-01T23:55:00"},
        {"episode_id": str(uuid.uuid4())},
        {"seq": True},
        {"is_final": "yes"},
    ],
)
def test_invalid_values_are_refused(change):
    with pytest.raises(ValueError):
        PlaybackSegment.from_payload(segment().to_payload() | change)


def test_missing_field_is_refused():
    payload = segment().to_payload()
    del payload["account_hash"]
    with pytest.raises(ValueError, match="account_hash"):
        PlaybackSegment.from_payload(payload)


def test_a_segment_may_end_exactly_at_midnight():
    assert segment(ended_at=datetime(2027, 3, 2, tzinfo=UTC)).to_payload()


def test_to_payload_refuses_what_it_could_not_read_back():
    with pytest.raises(ValueError):
        segment(watched_seconds=10_000).to_payload()


def test_pseudonyms_are_stable_and_separate_by_kind():
    ident = uuid.uuid4()
    assert pseudonym(KEY, "profile", ident) == pseudonym(KEY.encode(), "profile", ident)
    assert pseudonym(KEY, "profile", ident) != pseudonym(KEY, "account", ident)
    assert pseudonym(KEY, "profile", ident) != pseudonym("x" * 32, "profile", ident)
    with pytest.raises(ValueError):
        pseudonym("short", "profile", ident)
    with pytest.raises(ValueError):
        pseudonym(KEY, "device", ident)
