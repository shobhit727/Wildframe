"""Skipping intros and recaps automatically is the viewer's choice, off by default."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.repositories import UserPreferenceRepository
from app.schemas import UserPreferenceResponse, UserPreferenceUpdateRequest

from tests.test_migrations import _ok, admin_url, mc, SERVICE_DIR  # noqa: F401


async def _sql(url, statement):
    engine = create_async_engine(mc.to_asyncpg(url))
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(statement))
            return result.all() if result.returns_rows else []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_off_by_default_and_can_be_turned_on(db_session):
    repo = UserPreferenceRepository(db_session)
    user_id = uuid4()
    created = await repo.create_default(user_id)
    await repo.commit()
    assert UserPreferenceResponse.model_validate(created).auto_skip_intro_recap is False

    change = UserPreferenceUpdateRequest(auto_skip_intro_recap=True)
    updated = await repo.update(user_id, **change.model_dump(exclude_unset=True))
    assert updated.auto_skip_intro_recap is True


def test_migration_keeps_existing_rows_off_and_goes_down(admin_url):  # noqa: F811
    with mc.scratch_database(admin_url) as url:
        _ok(mc.alembic(SERVICE_DIR, url, "upgrade", "0001"), "upgrade to 0001")
        columns = (
            "id, user_id, theme, language, subtitle_language, subtitle_size, closed_captions, "
            "autoplay, autoplay_next_episode, default_video_quality, default_audio_language, "
            "content_rating, allow_explicit_content, share_viewing_activity, "
            "allow_recommendations, data_collection, email_new_content, email_recommendations, "
            "push_notifications, created_at, updated_at"
        )
        values = (
            "gen_random_uuid(), gen_random_uuid(), 'dark', 'en', 'en', 'medium', false, true, "
            "true, 'adaptive', 'en', 'PG-13', true, false, true, false, true, false, true, "
            "now(), now()"
        )
        asyncio.run(_sql(url, f"INSERT INTO user_preferences ({columns}) VALUES ({values})"))
        _ok(mc.alembic(SERVICE_DIR, url, "upgrade", "head"), "upgrade head")
        rows = asyncio.run(_sql(url, "SELECT auto_skip_intro_recap FROM user_preferences"))
        assert [tuple(row) for row in rows] == [(False,)]
        _ok(mc.alembic(SERVICE_DIR, url, "downgrade", "0001"), "downgrade")
        assert "auto_skip_intro_recap" not in str(mc.reflect(url))
        _ok(mc.alembic(SERVICE_DIR, url, "upgrade", "head"), "upgrade again")
        _ok(mc.alembic(SERVICE_DIR, url, "check"), "check")
