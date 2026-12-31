"""Small check that the user-registered event consumer can be imported."""


def test_user_final2():
    from app.core.event_consumer import run_user_registered_consumer

    assert run_user_registered_consumer is not None
