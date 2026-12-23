"""Two age declarations at once, on real PostgreSQL (the unique index decides)."""

# regression: #1259

import asyncio
import os
from contextlib import ExitStack
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api.routes import age
from app.models.age_verification import AgeVerification


@pytest.fixture(scope="module")
def postgres_url():
    """TEST_DATABASE_URL, else a throwaway container: row locks need a real PostgreSQL."""
    with ExitStack() as stack:
        url = os.environ.get("TEST_DATABASE_URL")
        if not url:
            from testcontainers.postgres import PostgresContainer

            url = stack.enter_context(PostgresContainer("postgres:15")).get_connection_url()
        yield make_url(url).set(drivername="postgresql+asyncpg")


@pytest_asyncio.fixture
async def api(postgres_url):
    engine = create_async_engine(postgres_url)
    async with engine.begin() as conn:
        await conn.run_sync(AgeVerification.__table__.drop, checkfirst=True)
        await conn.run_sync(AgeVerification.__table__.create)

    class SlowSession(AsyncSession):
        """Both requests pass the existence check before either writes."""

        async def execute(self, *args, **kwargs):
            result = await super().execute(*args, **kwargs)
            await asyncio.sleep(0.2)
            return result

    async def session():
        async with SlowSession(engine, expire_on_commit=False) as db:
            yield db

    app = FastAPI()
    app.include_router(age.router)
    app.dependency_overrides[age.get_db] = session
    user_id = uuid4()
    app.dependency_overrides[age.get_current_user_id] = lambda: user_id
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await engine.dispose()


async def test_double_submit_is_201_then_409(api):
    body = {"declared_age": 15, "jurisdiction": "EU", "verification_method": "self_declare"}
    results = await asyncio.gather(*(api.post("/age/verify", json=body) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [201, 409]
