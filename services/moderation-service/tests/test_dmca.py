"""Request bodies for notices, counter-notices and orders (``app/schemas/dmca.py``).

Behaviour end to end is in ``test_copyright_notices.py``.
"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.dmca import CounterNoticeCreate, TakedownCreate

NOTICE = {
    "content_id": str(uuid4()),
    "claimant_name": "Rita Holder",
    "reporter_email": "rita@example.com",
    "claimant_address": "1 Film Street",
    "country": "US",
    "work_description": "My film",
    "reason": "A copy of my film",
    "good_faith": True,
    "accurate_and_authorised": True,
    "signature": "Rita Holder",
}
COUNTER = {
    "name": "Carl",
    "address": "2 Studio Road",
    "counter_reason": "I made it",
    "removed_by_mistake": True,
    "consent_to_jurisdiction": True,
    "signature": "Carl",
}


@pytest.mark.parametrize(
    ("schema", "body"), [(TakedownCreate, NOTICE), (CounterNoticeCreate, COUNTER)]
)
def test_every_field_is_required(schema, body):
    schema(**body)
    for missing in body:
        with pytest.raises(ValidationError):
            schema(**{k: v for k, v in body.items() if k != missing})


@pytest.mark.parametrize(
    "change",
    [
        {"content_id": "c-1"},
        {"reporter_email": "not-an-email"},
        {"reporter_email": "a@b.co\nBcc: c@d.co"},
        {"country": "usa"},
        {"signature": "x" * 201},
        {"good_faith": False},
        {"status": "accepted"},
    ],
)
def test_bad_notice_values_are_refused(change):
    with pytest.raises(ValidationError):
        TakedownCreate(**NOTICE | change)


def test_control_characters_are_removed_and_text_is_otherwise_kept():
    body = TakedownCreate(**NOTICE | {"reason": "a\r\nb\x00 <i>c</i>"})
    assert body.reason == "a\nb <i>c</i>"
