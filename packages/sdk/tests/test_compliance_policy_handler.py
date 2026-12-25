"""A compliance event that cannot be processed must not be acknowledged."""

import asyncio

import pytest

from wildframe_compliance.consumer import PolicyChangeHandler
from wildframe_events.event import PayloadValidationError


def test_unprocessable_event_is_raised_to_the_subscriber() -> None:
    handler = PolicyChangeHandler(settings=None)
    with pytest.raises(PayloadValidationError):
        asyncio.run(handler({}))
