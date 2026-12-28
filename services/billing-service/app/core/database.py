"""Database connection management for the Billing Service.

Provides the DatabaseManager singleton and the get_db() async generator
used as a FastAPI dependency for injecting AsyncSession instances.
"""

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.settings import settings


class DatabaseManager:
    """Manages database connections and session lifecycle."""

    engine: AsyncEngine | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None

    @classmethod
    async def init(cls) -> None:
        """Initialize the async engine and session factory."""
        if cls.engine is not None and cls.session_factory is not None:
            return
        database_url = settings.DATABASE_URL
        if not database_url:
            raise RuntimeError("DATABASE_URL is not configured")
        cls.engine = create_async_engine(
            database_url,
            hide_parameters=True,  # errors must not log personal data
            echo=False,
            future=True,
            isolation_level="READ COMMITTED",  # Explicit isolation level for financial transactions (#428)
            pool_size=5,
            max_overflow=5,
            pool_timeout=30,
            pool_recycle=3600,
            pool_pre_ping=True,
            connect_args={
                "command_timeout": 30,
                "server_settings": {
                    "statement_timeout": "10000",  # 10s cap (#429)
                    "lock_timeout": "5000",  # bounded lock waits (#430)
                    "idle_in_transaction_session_timeout": "30000",
                },
            },
        )
        cls.session_factory = async_sessionmaker(
            cls.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    @classmethod
    async def close(cls) -> None:
        """Dispose of the engine and clear cached state for the next startup."""
        if cls.engine:
            try:
                await cls.engine.dispose()
            finally:
                cls.engine = None
                cls.session_factory = None
        else:
            cls.session_factory = None

    @classmethod
    async def health_check(cls) -> bool:
        """Check database connectivity by executing SELECT 1."""
        try:
            if cls.engine is None:
                await cls.init()
            assert cls.engine is not None
            async with cls.engine.begin() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            return False

    @classmethod
    async def get_session(cls) -> AsyncGenerator[AsyncSession, None]:
        """Yield an AsyncSession (for use outside of FastAPI DI)."""
        if cls.session_factory is None:
            await cls.init()
        assert cls.session_factory is not None
        async with cls.session_factory() as session:
            yield session


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields an AsyncSession per request."""
    if DatabaseManager.session_factory is None:
        await DatabaseManager.init()
    assert DatabaseManager.session_factory is not None
    async with DatabaseManager.session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# Alias for backward compatibility with existing route imports.
get_db_session = get_db
