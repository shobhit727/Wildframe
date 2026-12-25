"""Integration tests for Auth Service API endpoints."""

import pytest
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import Base
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


@pytest.fixture
async def test_app(tmp_path):
    """Create test FastAPI app with test database."""
    # Use a temp-file SQLite so all pooled connections share one DB
    test_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/test.db",
        connect_args={"timeout": 15},
    )

    # Create tables
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Override database manager
    original_get_engine = DatabaseManager.get_engine
    DatabaseManager.get_engine = lambda: test_engine

    original_session_factory = DatabaseManager.get_session_factory
    DatabaseManager._session_factory = async_sessionmaker(
        test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )
    DatabaseManager.get_session_factory = lambda: DatabaseManager._session_factory

    app = create_app()

    yield app

    # Cleanup
    await test_engine.dispose()
    DatabaseManager.get_engine = original_get_engine
    DatabaseManager.get_session_factory = original_session_factory


@pytest.fixture
def client(test_app):
    """Create test client."""
    return TestClient(test_app)


class TestAuthEndpoints:
    """Test authentication endpoints."""

    def test_register_success(self, client):
        """Test successful user registration."""
        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "newuser@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "John",
                "last_name": "Doe",
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["access_token"]
        assert data["refresh_token"]
        assert data["token_type"] == "bearer"

    def test_register_duplicate_email(self, client):
        """Test registration with duplicate email."""
        # Register first user
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        # Try to register with same email
        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "DifferentPass456!",
                "first_name": "Another",
                "last_name": "User",
            },
        )

        assert response.status_code == 409

    def test_register_invalid_password(self, client):
        """Test registration with weak password."""
        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "user@example.com",
                "birth_date": "1990-01-31",
                "password": "weak",  # Too short and missing requirements
                "first_name": "John",
                "last_name": "Doe",
            },
        )

        assert response.status_code == 422

    def test_register_invalid_email(self, client):
        """Test registration with invalid email."""
        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "invalid-email",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "John",
                "last_name": "Doe",
            },
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("password", "why"),
        [
            # 70 characters but 80 UTF-8 bytes: a realistic accented passphrase.
            ("Aa1!" + "correct-horse-battery-staple-" * 2 + "éééééééééé", "accents"),
            # 30 characters but 108 bytes.
            ("Aa1!" + "\U0001f600" * 26, "emoji"),
        ],
    )
    def test_register_password_over_the_byte_cap_is_422_not_500(self, client, password, why):
        """#849: the 72-byte bcrypt cap must be enforced at the request boundary.

        ``PASSWORD_MAX_LENGTH`` is 72 *bytes*, because bcrypt truncates at 72
        bytes -- but Pydantic's ``max_length`` counts *characters*. A password
        with multi-byte characters therefore sailed through schema validation
        and then raised ``ValueError`` inside ``PasswordManager.hash_password``.
        ``AuthService.register`` hashes outside its try block, so the caller
        got a 500 for what is plainly invalid input.

        It must be a 422, and it must be rejected rather than silently
        truncated: two passwords sharing their first 72 bytes are
        interchangeable under bcrypt, so truncating would let
        ``<password><anything>`` authenticate against ``<password>``.
        """
        assert len(password) <= 72, "must stay under the character cap to isolate the byte cap"
        assert len(password.encode("utf-8")) > 72

        response = client.post(
            "/api/v1/auth/register",
            json={"email": f"{why}@example.com", "birth_date": "1990-01-31", "password": password},
        )

        assert response.status_code == 422, response.text
        # The message has to name the real limit, or the client cannot act on it.
        assert "72 bytes" in response.text

    def test_register_password_at_exactly_the_byte_cap_is_accepted(self, client):
        """The boundary itself must still work -- 72 bytes exactly is allowed."""
        password = "Aa1!" + "x" * 68  # 72 chars, 72 bytes
        assert len(password.encode("utf-8")) == 72

        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "exactcap@example.com",
                "birth_date": "1990-01-31",
                "password": password,
            },
        )

        assert response.status_code == 201, response.text

    def test_login_success(self, client):
        """Test successful login."""
        # Register user first
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        # Login
        response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "SecurePass123!",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        assert data["token_type"] == "bearer"
        assert data["expires_in"] == 900

    def test_login_invalid_email(self, client):
        """Test login with invalid email."""
        response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "nonexistent@example.com",
                "password": "AnyPassword123!",
            },
        )

        assert response.status_code == 401

    def test_login_invalid_password(self, client):
        """Test login with incorrect password."""
        # Register user
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        # Login with wrong password
        response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "WrongPassword456!",
            },
        )

        assert response.status_code == 401

    def test_get_current_user(self, client):
        """Test getting current user profile."""
        # Register and login
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        login_response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "SecurePass123!",
            },
        )

        access_token = login_response.json()["access_token"]

        # Get current user
        response = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "test@example.com"
        assert data["first_name"] == "Test"

    def test_get_current_user_no_token(self, client):
        """Test getting current user without token."""
        response = client.get("/api/v1/auth/me")

        assert response.status_code == 401

    def test_get_current_user_invalid_token(self, client):
        """Test getting current user with invalid token."""
        response = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer invalid.token.here"},
        )

        assert response.status_code == 401

    def test_refresh_token(self, client):
        """Test token refresh."""
        # Register and login
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        login_response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "SecurePass123!",
            },
        )

        refresh_token = login_response.json()["refresh_token"]

        # Refresh token
        response = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": refresh_token},
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "refresh_token" in data
        # New refresh token should be different
        assert data["refresh_token"] != refresh_token

    def test_logout(self, client):
        """Test logout."""
        # Register and login
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        login_response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "SecurePass123!",
            },
        )

        refresh_token = login_response.json()["refresh_token"]

        # Logout
        response = client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": refresh_token},
        )

        assert response.status_code == 204

    def test_change_password(self, client):
        """Test changing password."""
        # Register and login
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "test@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
                "first_name": "Test",
                "last_name": "User",
            },
        )

        login_response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "SecurePass123!",
            },
        )

        access_token = login_response.json()["access_token"]

        # Change password
        response = client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "SecurePass123!",
                "new_password": "NewSecurePass456!",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == 204

        # Verify old password doesn't work
        login_response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "SecurePass123!",
            },
        )
        assert login_response.status_code == 401

        # Verify new password works
        login_response = client.post(
            "/api/v1/auth/login",
            json={
                "email": "test@example.com",
                "password": "NewSecurePass456!",
            },
        )
        assert login_response.status_code == 200

    def test_resend_and_verify_email(self, client):
        """Email verification token flow (dev returns the token)."""
        email = "verify@example.com"
        client.post(
            "/api/v1/auth/register",
            json={"email": email, "birth_date": "1990-01-31", "password": "SecurePass123!"},
        )

        resend = client.post("/api/v1/auth/resend-verification", json={"email": email})
        assert resend.status_code == 202
        token = resend.json()["verification_token"]

        ok = client.post("/api/v1/auth/verify-email", json={"email": email, "token": token})
        assert ok.status_code == 200
        assert ok.json()["message"] == "Email verified successfully"

        bad = client.post("/api/v1/auth/verify-email", json={"email": email, "token": "not.a.jwt"})
        assert bad.status_code == 400

    def test_verify_email_rejects_wrong_email(self, client):
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "a@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
            },
        )
        res = client.post("/api/v1/auth/resend-verification", json={"email": "a@example.com"})
        token = res.json()["verification_token"]

        response = client.post(
            "/api/v1/auth/verify-email",
            json={"email": "other@example.com", "token": token},
        )
        assert response.status_code == 400

    def test_mfa_setup_verify_disable(self, client):
        import pyotp

        client.post(
            "/api/v1/auth/register",
            json={
                "email": "mfa@example.com",
                "birth_date": "1990-01-31",
                "password": "SecurePass123!",
            },
        )
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "mfa@example.com", "password": "SecurePass123!"},
        )
        access_token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {access_token}"}

        setup = client.post("/api/v1/auth/mfa/setup", headers=headers)
        assert setup.status_code == 200
        secret = setup.json()["secret"]
        assert setup.json()["totp_uri"].startswith("otpauth://totp/")

        wrong = client.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": "000000"})
        assert wrong.status_code == 400

        code = pyotp.TOTP(secret).now()
        ok = client.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": code})
        assert ok.status_code == 200

        code2 = pyotp.TOTP(secret).now()
        dis = client.post("/api/v1/auth/mfa/disable", headers=headers, json={"code": code2})
        assert dis.status_code == 200
