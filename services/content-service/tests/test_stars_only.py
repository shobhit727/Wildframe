"""Ratings carry stars only: no text goes in, and no text or author comes out."""

from datetime import datetime
from uuid import uuid4

from app.repositories import ContentRatingRepository
from app.schemas import ContentRatingCreateRequest, ContentRatingResponse
from app.models import ContentRating


def test_text_sent_with_a_rating_is_dropped():
    request = ContentRatingCreateRequest.model_validate({"rating": 8, "review": "great"})

    assert request.model_dump() == {"rating": 8}


def test_answer_has_no_text_and_no_author():
    row = ContentRating(
        id=uuid4(),
        content_id=uuid4(),
        user_id=uuid4(),
        rating=8,
        review="older text",
        created_at=datetime(2026, 1, 1),
    )

    answer = ContentRatingResponse.model_validate(row).model_dump()

    assert set(answer) == {"id", "rating", "created_at"}


async def test_rating_again_keeps_the_stored_text(monkeypatch):
    """Older text stays in the database; a new star value must not erase it."""
    row = ContentRating(content_id=uuid4(), user_id=uuid4(), rating=4, review="older text")
    repo = ContentRatingRepository(session=None)

    async def existing(content_id, user_id):
        return row

    async def flush():
        return None

    monkeypatch.setattr(repo, "get_user_rating", existing)
    monkeypatch.setattr(repo, "flush", flush)

    await repo.create(row.content_id, row.user_id, 9)

    assert (row.rating, row.review) == (9, "older text")
