"""An upload says which title it is for, so the pipeline can attach the result."""

from uuid import uuid4

from tests.test_upload_state_machine import make_service, put_chunk


async def _upload(**link):
    service, repo = make_service()
    session, uploads = await service.create_session(
        creator_id=uuid4(), filename="f.mp4", mime="video/mp4", size_bytes=4, **link
    )
    put_chunk(service.storage, uploads, 0, b"data")
    await service.register_chunk(session_id=session.id, index=0)
    await service.complete_session(session.id)
    events = [e for e in repo.enqueued_events if e["topic"] == "content.uploaded"]
    return events[0]["payload"]


async def test_the_uploaded_event_names_the_title_and_episode():
    content_id, episode_id = uuid4(), uuid4()
    payload = await _upload(content_id=content_id, episode_id=episode_id)
    assert payload["content_id"] == str(content_id)
    assert payload["episode_id"] == str(episode_id)


async def test_an_upload_may_be_made_before_its_title_exists():
    payload = await _upload()
    assert payload["content_id"] is None and payload["episode_id"] is None
