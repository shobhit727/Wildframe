"""The erasure engine names its topics itself; they must match the registry."""

from wildframe_compliance.erasure import DELETION_TOPIC, ERASED_TOPIC
from wildframe_events import Topic


def test_engine_topics_match_the_registry():
    assert (DELETION_TOPIC, ERASED_TOPIC) == (
        Topic.USER_DELETION_REQUESTED,
        Topic.USER_DATA_ERASED,
    )
