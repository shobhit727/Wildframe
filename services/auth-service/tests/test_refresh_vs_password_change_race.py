"""A refresh that overlaps a password change must not leave a usable refresh token.

``change_password`` commits the new hash and ``auth_version + 1`` and then revokes
the user's refresh tokens with a select-then-delete. A concurrent ``refresh_token``
that had already consumed its token inserts a replacement after that select, so the
replacement survived the password change and could be refreshed into valid access
tokens. Refresh tokens now carry the ``av`` claim and are refused when it differs from
the user's current ``auth_version``.

Needs a real PostgreSQL (SQLite serialises writers): set ``TEST_DATABASE_URL`` (CI's
backend-test job does). The SQLite tests cover the token claim and the refusal.
"""

import asyncio
import os
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.settings import settings
from app.models import Base, RefreshToken, User
from app.repositories import (
    LoginAuditRepository,
    RefreshTokenRepository,
    TokenBlacklistRepository,
    UserRepository,
)
from app.security import PasswordManager, TokenManager
from app.services import AuthService

OLD_PW = "Sup3r-Secret-pw!x"
NEW_PW = "N3w-Secret-pw!yy"
RUNS = 30


@pytest.fixture(autouse=True)
def _fast_bcrypt(monkeypatch):
    """Cost 4 keeps the 30-run race fast; the hash cost is irrelevant to what is tested."""
    monkeypatch.setattr(settings, "PASSWORD_BCRYPT_ROUNDS", 4)


def _service(session) -> AuthService:
    return AuthService(
        user_repo=UserRepository(session),
        token_repo=RefreshTokenRepository(session),
        audit_repo=LoginAuditRepository(session),
        password_manager=PasswordManager(),
        token_manager=TokenManager(),
        blacklist_repo=TokenBlacklistRepository(session),
    )


async def _make_user_with_refresh_token(sm) -> tuple[uuid.UUID, str]:
    async with sm() as session:
        user = User(
            email=f"{uuid.uuid4().hex}@example.com",
            password_hash=PasswordManager().hash_password(OLD_PW),
        )
        session.add(user)
        await session.flush()
        token, token_hash, expires_at = TokenManager().create_refresh_token_for_user(user)
        await RefreshTokenRepository(session).create(user.id, token_hash, expires_at)
        await session.commit()
        return user.id, token


async def _rows(sm, user_id) -> list[str]:
    async with sm() as session:
        return list(
            (
                await session.execute(
                    select(RefreshToken.token_hash).where(RefreshToken.user_id == user_id)
                )
            )
            .scalars()
            .all()
        )


async def _refresh(sm, token):
    async with sm() as session:
        return await _service(session).refresh_token(token)


# ----------------------------------------------------------------- SQLite (always)


@pytest_asyncio.fixture
async def sqlite_sm(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/refresh.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


def test_refresh_token_carries_the_auth_version_claim():
    manager = TokenManager()
    token = TokenManager.create_refresh_token(uuid.uuid4(), 7)
    assert manager.refresh_token_auth_version(token) == 7
    assert manager.refresh_token_auth_version(TokenManager.create_refresh_token(uuid.uuid4())) == 0
    assert manager.refresh_token_auth_version("not.a.jwt") is None
    # An access token is not a refresh token.
    assert (
        manager.refresh_token_auth_version(
            TokenManager.create_access_token(uuid.uuid4(), "a@b.co", 7)
        )
        is None
    )


async def test_refresh_token_from_before_a_password_change_is_refused_even_if_stored(sqlite_sm):
    """Acceptance: a pre-change token is rejected after the change, row present or not."""
    user_id, old_token = await _make_user_with_refresh_token(sqlite_sm)
    async with sqlite_sm() as session:
        await _service(session).change_password(user_id, OLD_PW, NEW_PW)
    # Put the pre-change token's row back, as the race would have left it.
    async with sqlite_sm() as session:
        await RefreshTokenRepository(session).create(
            user_id,
            TokenManager.hash_refresh_token(old_token),
            TokenManager().create_refresh_token_for_user(User(id=user_id, auth_version=1))[2],
        )
        await session.commit()
    assert len(await _rows(sqlite_sm, user_id)) == 1

    with pytest.raises(HTTPException) as exc:
        await _refresh(sqlite_sm, old_token)
    assert exc.value.status_code == 401
    assert await _rows(sqlite_sm, user_id) == []  # consumed, not left behind


async def test_refresh_after_password_change_works_with_a_post_change_token(sqlite_sm):
    user_id, _ = await _make_user_with_refresh_token(sqlite_sm)
    async with sqlite_sm() as session:
        await _service(session).change_password(user_id, OLD_PW, NEW_PW)
    async with sqlite_sm() as session:
        user = await UserRepository(session).get_by_id(user_id)
        token, token_hash, expires_at = TokenManager().create_refresh_token_for_user(user)
        await RefreshTokenRepository(session).create(user_id, token_hash, expires_at)
        await session.commit()
    result = await _refresh(sqlite_sm, token)
    assert result.access_token and result.refresh_token != token
    # ...and the rotated token works too (av carried forward).
    assert (await _refresh(sqlite_sm, result.refresh_token)).access_token


# ------------------------------------------------------------ PostgreSQL (real race)


def _database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail(
            "TEST_DATABASE_URL is not set. These tests need a disposable PostgreSQL, e.g. "
            "TEST_DATABASE_URL=postgresql+asyncpg://postgres:test@localhost:5432/test_db"
        )
    return make_url(url).set(drivername="postgresql+asyncpg")


@pytest_asyncio.fixture
async def pg_sm():
    schema = f"wf_auth_refresh_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(_database_url())
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        _database_url(), pool_size=6, connect_args={"server_settings": {"search_path": schema}}
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


async def test_forced_interleaving_refresh_runs_between_revoke_select_and_delete(
    pg_sm, monkeypatch
):
    """Deterministic: change_password commits, its revoke-all SELECTs, a refresh with the
    old token runs to completion, then the revoke deletes what it selected (the old row)."""
    user_id, token = await _make_user_with_refresh_token(pg_sm)
    selected, refreshed_done = asyncio.Event(), asyncio.Event()
    real_delete = AsyncSession.delete
    first = True

    async def delete_after_refresh(self, instance):
        nonlocal first
        if first:  # revoke_all_for_user: the SELECT is done, the deletes have not run
            first = False
            selected.set()
            await refreshed_done.wait()
        return await real_delete(self, instance)

    monkeypatch.setattr(AsyncSession, "delete", delete_after_refresh)

    async def refresh():
        await selected.wait()
        try:
            return await _refresh(pg_sm, token)
        except HTTPException as exc:
            return exc
        finally:
            refreshed_done.set()

    async def change():
        async with pg_sm() as session:
            await _service(session).change_password(user_id, OLD_PW, NEW_PW)

    refreshed, _ = await asyncio.wait_for(asyncio.gather(refresh(), change()), timeout=60)
    monkeypatch.undo()

    if isinstance(refreshed, HTTPException):
        return  # refresh lost the race outright: nothing was minted
    # The token the racing refresh minted must be refused...
    with pytest.raises(HTTPException) as exc:
        await _refresh(pg_sm, refreshed.refresh_token)
    assert exc.value.status_code == 401
    # ...and so is the access token it minted (stale "av", rejected at the boundary).
    async with pg_sm() as session:
        user = await UserRepository(session).get_by_id(user_id)
    assert TokenManager.verify_token(refreshed.access_token)["av"] != user.auth_version


async def test_refresh_racing_change_password_never_leaves_a_usable_token(pg_sm):
    """The harness scenario, 30 natural runs: every token that exists afterwards is refused."""
    leaked = 0
    for _ in range(RUNS):
        user_id, token = await _make_user_with_refresh_token(pg_sm)

        async def refresh(token=token):
            try:
                return await _refresh(pg_sm, token)
            except HTTPException:
                return None

        async def change(user_id=user_id):
            async with pg_sm() as session:
                return await _service(session).change_password(user_id, OLD_PW, NEW_PW)

        refreshed, changed = await asyncio.gather(refresh(), change())
        assert changed is True
        if refreshed is not None:
            try:
                await _refresh(pg_sm, refreshed.refresh_token)
                leaked += 1
            except HTTPException as exc:
                assert exc.status_code == 401
    assert (
        leaked == 0
    ), f"{leaked}/{RUNS} runs left a usable refresh token after the password change"
