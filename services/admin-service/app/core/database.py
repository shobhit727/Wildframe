"""Database connection management for Admin Service."""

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
        database_url = settings.DATABASE_URL
        if not database_url:
            raise RuntimeError("DATABASE_URL is not configured")
        cls.engine = create_async_engine(
            database_url,
            echo=settings.DEBUG,
            future=True,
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
    async def health_check(cls) -> bool:
        """Checks that the database answers a simple SELECT 1.

        Returns False when no engine exists yet or on any error.
        """
        if not cls.engine:
            return False
        try:
            async with cls.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            return False

    @classmethod
    async def close(cls):
        if cls.engine:
            await cls.engine.dispose()


async def get_db():
    """FastAPI dependency: gives each request its own database session, opening the connection pool
    first if needed.
    The session is closed when the request ends.
    """
    if not DatabaseManager.session_factory:
        await DatabaseManager.init()
    assert DatabaseManager.session_factory is not None
    async with DatabaseManager.session_factory() as session:
        yield session
