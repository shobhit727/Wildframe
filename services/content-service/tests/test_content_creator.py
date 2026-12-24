"""A title records the creator it belongs to."""

from unittest.mock import AsyncMock
from uuid import uuid4

from app.schemas import ContentCreateRequest
from app.services import ContentService


async def test_created_title_records_its_creator():
    creator = uuid4()
    service = ContentService.__new__(ContentService)
    service.genre_repo = AsyncMock()
    service.content_repo = AsyncMock()

    await service.create_content(
        ContentCreateRequest(
            title="t", slug="t", description="d", content_type="movie", creator_id=creator
        )
    )

    assert service.content_repo.create.await_args.kwargs["creator_id"] == creator
