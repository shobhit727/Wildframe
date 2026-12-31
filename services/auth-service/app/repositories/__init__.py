"""Repository layer for Auth Service."""

import logging
from datetime import UTC, datetime, timedelta
from typing import cast
from typing import Any
from uuid import UUID

from wildframe_observability.client_ip import limit_key

from app.models import (
    AuthSession,
    ConsentRecord,  # noqa: F401
    LoginAudit,
    PrivacyNotice,  # noqa: F401
    RefreshToken,
    TokenBlacklist,
    User,
)
from app.security import normalize_email
from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class BaseRepository:
    """Base repository with common CRUD operations."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def commit(self) -> None:
        """Commit transaction."""
        await self.session.commit()

    async def rollback(self) -> None:
        """Rollback transaction."""
        await self.session.rollback()

    async def flush(self) -> None:
        """Flush pending changes."""
        await self.session.flush()


class UserRepository(BaseRepository):
    """Repository for User model operations."""

    async def create(self, email: str, password_hash: str, **kwargs) -> User:
        """Create new user."""
        try:
            user = User(email=normalize_email(email), password_hash=password_hash, **kwargs)
            self.session.add(user)
            await self.flush()
            logger.info("Created user", extra={"user_id": str(user.id)})
            return user
        except Exception as e:
            await self.rollback()
            logger.error("Error creating user: %s", type(e).__name__)
            raise

    async def get_by_email(self, email: str) -> User | None:
        """Get user by email (NFC-normalized + casefolded, #161).

        #874: filtering ``is_active`` here -- rather than returning the row and
        letting the service decide -- is deliberate and load-bearing. It is what
        makes a suspended account indistinguishable from one that does not
        exist, because both produce the same generic 401. Removing the filter
        "to surface a 403" would create an account-enumeration oracle on the
        login endpoint. See the note in ``AuthService.login``.
        """
        stmt = select(User).where(User.email == normalize_email(email), User.is_active.is_(True))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id(self, user_id: UUID) -> User | None:
        """Get user by ID.

        #874: same reasoning as ``get_by_email`` -- inactive accounts are not
        resolvable, so they cannot mint new tokens via refresh.
        """
        stmt = select(User).where(User.id == user_id, User.is_active.is_(True))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update(self, user_id: UUID, **kwargs) -> User | None:
        """Update user."""
        try:
            user = await self.get_by_id(user_id)
            if not user:
                return None

            for key, value in kwargs.items():
                if hasattr(user, key):
                    setattr(user, key, value)

            await self.flush()
            logger.info(f"Updated user: {user_id}")
            return user
        except Exception as e:
            await self.rollback()
            logger.error(f"Error updating user: {e!s}")
            raise

    async def increment_login_attempts(self, user_id: UUID) -> User:
        """Atomically increment failed login attempts (#1122).

        The increment is computed SQL-side (``login_attempts + 1``) in a single
        ``UPDATE ... RETURNING``, so concurrent failed logins cannot lose
        increments and weaken lockout. The returned row is the session's
        identity-mapped ``User``, refreshed with the post-increment count.

        Raises: ValueError: if the user no longer exists (caller already
            validated the id; absence indicates a race deletion).
        """
        stmt = (
            update(User)
            .where(User.id == user_id, User.is_active.is_(True))
            .values(login_attempts=User.login_attempts + 1)
            .returning(User)
            # The default "evaluate" sync would recompute ``+ 1`` in Python on a
            # possibly stale identity-mapped instance; overwrite it with the
            # authoritative RETURNING row instead.
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        result = await self.session.execute(stmt)
        user = result.scalar_one_or_none()
        if user is None:
            raise ValueError(f"user {user_id} not found")
        return user

    async def reset_login_attempts(self, user_id: UUID) -> User:
        """Atomically reset login attempts after successful login (#1122).

        An unconditional ``UPDATE ... RETURNING`` rather than an ORM assignment:
        if this session's copy already reads 0 while a concurrent failed login
        has committed a higher count, the ORM dirty-check emits no UPDATE and the
        reset is silently lost. ``populate_existing`` refreshes the
        identity-mapped ``User`` with the authoritative row.

        Raises: ValueError: if the user no longer exists (race deletion).
        """
        stmt = (
            update(User)
            .where(User.id == user_id, User.is_active.is_(True))
            .values(login_attempts=0, locked_until=None)
            .returning(User)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        result = await self.session.execute(stmt)
        user = result.scalar_one_or_none()
        if user is None:
            raise ValueError(f"user {user_id} not found")
        return user


class RefreshTokenRepository(BaseRepository):
    """Repository for RefreshToken model operations."""

    async def create(self, user_id: UUID, token_hash: str, expires_at) -> RefreshToken:
        """Create refresh token."""
        try:
            token = RefreshToken(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
            self.session.add(token)
            await self.flush()
            logger.info(f"Created refresh token for user: {user_id}")
            return token
        except Exception as e:
            await self.rollback()
            logger.error(f"Error creating refresh token: {e!s}")
            raise

    async def get_by_token_hash(self, token_hash: str) -> RefreshToken | None:
        """Get refresh token by hash."""
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_user_id(self, user_id: UUID) -> RefreshToken | None:
        """Get latest refresh token for user."""
        stmt = (
            select(RefreshToken)
            .where(RefreshToken.user_id == user_id)
            .order_by(RefreshToken.created_at.desc(), RefreshToken.id.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def consume(self, token_hash: str) -> RefreshToken | None:
        """Atomically consume a refresh token via DELETE ... RETURNING."""
        try:
            stmt = (
                delete(RefreshToken)
                .where(RefreshToken.token_hash == token_hash)
                .returning(RefreshToken)
            )
            result = await self.session.execute(stmt)
            token = result.scalar_one_or_none()
            if token is not None:
                await self.flush()
                logger.info("Consumed refresh token")
            return token
        except Exception as e:
            await self.rollback()
            logger.error(f"Error consuming token: {e!s}")
            raise

    async def revoke(self, token_hash: str) -> bool:
        """Revoke refresh token."""
        try:
            token = await self.consume(token_hash)
            return token is not None
        except Exception as e:
            await self.rollback()
            logger.error(f"Error revoking token: {e!s}")
            raise

    async def delete_expired(self) -> int:
        """Delete expired refresh tokens."""
        from datetime import datetime

        try:
            stmt = select(RefreshToken).where(RefreshToken.expires_at < datetime.now(UTC))
            result = await self.session.execute(stmt)
            tokens = result.scalars().all()

            for token in tokens:
                await self.session.delete(token)

            await self.flush()
            logger.info(f"Deleted {len(tokens)} expired tokens")
            return len(tokens)
        except Exception as e:
            await self.rollback()
            logger.error(f"Error deleting expired tokens: {e!s}")
            raise

    async def revoke_all_for_user(self, user_id: UUID) -> int:
        """Revoke (delete) all refresh tokens for a user."""
        try:
            stmt = select(RefreshToken).where(RefreshToken.user_id == user_id)
            result = await self.session.execute(stmt)
            tokens = result.scalars().all()

            for token in tokens:
                await self.session.delete(token)

            await self.flush()
            logger.info(f"Revoked {len(tokens)} tokens for user: {user_id}")
            return len(tokens)
        except Exception as e:
            await self.rollback()
            logger.error(f"Error revoking tokens for user {user_id}: {e!s}")
            raise


class LoginAuditRepository(BaseRepository):
    """Repository for LoginAudit model operations."""

    async def create(self, user_id: UUID, status: str, ip_address: str) -> LoginAudit:
        """Create login audit record."""
        try:
            audit = LoginAudit(user_id=user_id, status=status, ip_address=ip_address)
            self.session.add(audit)
            await self.flush()
            return audit
        except Exception as e:
            await self.rollback()
            logger.error(f"Error creating audit: {e!s}")
            raise

    async def succeeded_from(self, user_id: UUID, address: str, days: int = 90) -> bool:
        """Whether the account signed in from this address (IPv6: its /64) recently."""
        cutoff = datetime.now(UTC) - timedelta(days=days)
        stmt = (
            select(LoginAudit.ip_address)
            .where(
                (LoginAudit.user_id == user_id)
                & (LoginAudit.status == "success")
                & (LoginAudit.created_at > cutoff)
            )
            .order_by(LoginAudit.created_at.desc())
            .limit(100)
        )
        seen = (await self.session.execute(stmt)).scalars()
        return limit_key(address) in {limit_key(ip) for ip in seen if ip}

    async def get_recent_failed_attempts(self, user_id: UUID, minutes: int = 5) -> int:
        """Get count of failed login attempts in last N minutes."""
        cutoff = datetime.now(UTC) - timedelta(minutes=minutes)

        stmt = select(LoginAudit).where(
            (LoginAudit.user_id == user_id)
            & (LoginAudit.status == "failed")
            & (LoginAudit.created_at > cutoff)
        )
        result = await self.session.execute(stmt)
        audits = result.scalars().all()
        return len(audits)


class TokenBlacklistRepository(BaseRepository):
    """Repository for TokenBlacklist model operations."""

    async def create(self, token_hash: str, user_id: UUID, expires_at) -> TokenBlacklist:
        """Add token to blacklist."""
        try:
            entry = TokenBlacklist(token_hash=token_hash, user_id=user_id, expires_at=expires_at)
            self.session.add(entry)
            await self.flush()
            logger.info(f"Blacklisted token for user: {user_id}")
            return entry
        except Exception as e:
            await self.rollback()
            logger.error(f"Error blacklisting token: {e!s}")
            raise

    async def create_if_absent(self, token_hash: str, user_id: UUID, expires_at) -> bool:
        """Blacklist a token with INSERT .. ON CONFLICT DO NOTHING.

        Safe under concurrent logouts of the same token (no check-then-insert
        race). Returns True when this call inserted the row.
        """
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        dialect = self.session.get_bind().dialect.name
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
        stmt = (
            insert_fn(TokenBlacklist)
            .values(
                token_hash=token_hash,
                user_id=user_id,
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(index_elements=["token_hash"])
        )
        result = await self.session.execute(stmt)
        return cast(CursorResult, result).rowcount == 1

    async def is_blacklisted(self, token_hash: str) -> bool:
        """Check if token is blacklisted."""
        stmt = select(TokenBlacklist).where(TokenBlacklist.token_hash == token_hash)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def live_entries(self) -> list[TokenBlacklist]:
        """Entries that can still cover an unexpired token."""
        from datetime import datetime, timedelta

        # Verifiers accept a token for 60 seconds past its expiry.
        stmt = select(TokenBlacklist).where(
            TokenBlacklist.expires_at > datetime.now(UTC) - timedelta(seconds=60)
        )
        return list((await self.session.execute(stmt)).scalars().all())

    async def delete_expired(self) -> int:
        """Delete expired blacklist entries."""
        from datetime import datetime

        try:
            stmt = select(TokenBlacklist).where(TokenBlacklist.expires_at < datetime.now(UTC))
            result = await self.session.execute(stmt)
            entries = result.scalars().all()

            for entry in entries:
                await self.session.delete(entry)

            await self.flush()
            logger.info(f"Deleted {len(entries)} expired blacklist entries")
            return len(entries)
        except Exception as e:
            await self.rollback()
            logger.error(f"Error deleting expired blacklist entries: {e!s}")
            raise


class AuthSessionRepository(BaseRepository):
    """Repository for AuthSession model operations."""

    # Starts an insert for the AuthSession table. Uses the PostgreSQL version of insert in
    # production and the SQLite version when that is the database in use, so the upsert code works
    # with both.
    def _insert(self, **values: Any):
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        dialect = self.session.get_bind().dialect.name
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
        return insert_fn(AuthSession).values(**values)

    # Records a new login session with its id, user, the login methods used (amr), and the device
    # name (cut to 255 characters). The row is added to the session but not committed here.
    async def start(
        self, sid: str, user_id: UUID, amr: list[str], device: str | None = None
    ) -> None:
        now = datetime.now(UTC)
        self.session.add(
            AuthSession(
                sid=sid,
                user_id=user_id,
                amr=amr,
                auth_time=now,
                device=device[:255] if device else None,
                created_at=now,
                last_seen_at=now,
            )
        )
        await self.flush()

    async def is_ended(self, sid: str) -> bool:
        stmt = select(AuthSession.ended_at).where(AuthSession.sid == sid)
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def touch(self, sid: str, user_id: UUID) -> None:
        """Note that the session was used, creating it for tokens older than the table."""
        now = datetime.now(UTC)
        stmt = self._insert(sid=sid, user_id=user_id, created_at=now, last_seen_at=now)
        await self.session.execute(
            stmt.on_conflict_do_update(index_elements=["sid"], set_={"last_seen_at": now})
        )

    async def end(self, sid: str, user_id: UUID) -> None:
        """End a session; repeating it keeps the first time."""
        now = datetime.now(UTC)
        stmt = self._insert(
            sid=sid, user_id=user_id, created_at=now, last_seen_at=now, ended_at=now
        )
        await self.session.execute(
            stmt.on_conflict_do_update(
                index_elements=["sid"],
                set_={"ended_at": func.coalesce(AuthSession.ended_at, now)},
            )
        )

    # Ends every session of a user that is still open, for example after a password change. Sessions
    # that already ended keep their original end time.
    async def end_all_for_user(self, user_id: UUID) -> None:
        await self.session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.ended_at.is_(None))
            .values(ended_at=datetime.now(UTC))
        )

    async def ended_since(self, cutoff: datetime) -> list[tuple[str, datetime]]:
        stmt = select(AuthSession.sid, AuthSession.ended_at).where(AuthSession.ended_at > cutoff)
        rows = (await self.session.execute(stmt)).all()
        return [(sid, ended) for sid, ended in rows if ended is not None]


from app.repositories.privacy_repository import ConsentRecordRepository, PrivacyNoticeRepository

__all__ = [
    "AuthSessionRepository",
    "BaseRepository",
    "ConsentRecordRepository",
    "LoginAuditRepository",
    "PrivacyNoticeRepository",
    "RefreshTokenRepository",
    "TokenBlacklistRepository",
    "UserRepository",
]
