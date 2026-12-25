"""Gap-fill endpoint tests for Auth Service error/edge branches.

Covers the endpoint-level branches the happy-path suites skip:
- logout via access token (blacklist path, not just refresh-token body)
- refresh with a malformed/invalid refresh token
- verify-email / resend-verification error branches (404 user, already verified)
- MFA 409 already-enabled, 400 not-set-up, and disable-when-off branches
- change-password with a wrong current password (401)
"""

import pytest
from app.core.database import DatabaseManager
from app.main import create_app
from app.models import Base
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from unittest.mock import AsyncMock, patch


@pytest.fixture
async def test_app(tmp_path):
    test_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/test.db",
        connect_args={"timeout": 15},
    )
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    original_get_engine = DatabaseManager.get_engine
    DatabaseManager.get_engine = lambda: test_engine

    DatabaseManager._session_factory = async_sessionmaker(
        test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )
    original_session_factory = DatabaseManager.get_session_factory
    DatabaseManager.get_session_factory = lambda: DatabaseManager._session_factory

    app = create_app()

    yield app

    await test_engine.dispose()
    DatabaseManager.get_engine = original_get_engine
    DatabaseManager.get_session_factory = original_session_factory


@pytest.fixture
def client(test_app):
    return TestClient(test_app)


@pytest.fixture
def registered(client):
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "gapfill@example.com",
            "birth_date": "1990-01-31",
            "password": "SecurePass123!",
            "first_name": "Gap",
            "last_name": "Fill",
        },
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "gapfill@example.com", "password": "SecurePass123!"},
    )
    data = login.json()
    return {
        "access_token": data["access_token"],
        "refresh_token": data["refresh_token"],
        "headers": {"Authorization": f"Bearer {data['access_token']}"},
    }


class TestLogoutEdgeCases:
    def test_logout_with_access_token_blacklists_it(self, client, registered):
        # Logout via the Authorization header (access-token blacklist path).
        response = client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {registered['access_token']}"}
        )

        assert response.status_code == 204

        # The blacklisted access token must now be rejected.
        me = client.get("/api/v1/auth/me", headers=registered["headers"])
        assert me.status_code == 401

    def test_logout_without_token_or_body_returns_401(self, client):
        response = client.post("/api/v1/auth/logout")

        assert response.status_code == 401


class TestRefreshEdgeCases:
    def test_refresh_with_garbage_token_returns_401(self, client):
        response = client.post("/api/v1/auth/refresh", json={"refresh_token": "not.a.jwt"})

        assert response.status_code == 401

    def test_refresh_with_blacklisted_token_returns_401(self, client, registered):
        ref = registered["refresh_token"]
        client.post("/api/v1/auth/logout", json={"refresh_token": ref})

        response = client.post("/api/v1/auth/refresh", json={"refresh_token": ref})

        assert response.status_code == 401


class TestEmailVerificationEdgeCases:

    @pytest.fixture(autouse=True)
    def _no_rate_limit(self):
        """Normal flows run with throttling disabled (unit-style contract tests)."""
        with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=True)):
            yield

    def test_resend_for_unknown_email_is_indistinguishable(self, client):
        response = client.post(
            "/api/v1/auth/resend-verification", json={"email": "nobody@example.com"}
        )

        assert response.status_code == 202
        assert "verification_token" not in response.json()

    def test_resend_when_already_verified(self, client, registered):
        resend = client.post(
            "/api/v1/auth/resend-verification", json={"email": "gapfill@example.com"}
        )
        # Fresh accounts are registered but the flow below verifies them.
        token = resend.json().get("verification_token")
        assert token, "dev should return a verification token"

        verify = client.post(
            "/api/v1/auth/verify-email",
            json={"email": "gapfill@example.com", "token": token},
        )
        assert verify.status_code == 200

        again = client.post(
            "/api/v1/auth/resend-verification", json={"email": "gapfill@example.com"}
        )
        assert again.status_code == 202
        assert "verification_token" not in again.json()

    def test_verified_and_unverified_are_indistinguishable(self, client, registered):
        first = client.post(
            "/api/v1/auth/resend-verification", json={"email": "gapfill@example.com"}
        )
        assert first.status_code == 202
        assert "verification_token" in first.json()

        token = first.json()["verification_token"]
        verify = client.post(
            "/api/v1/auth/verify-email",
            json={"email": "gapfill@example.com", "token": token},
        )
        assert verify.status_code == 200

        second = client.post(
            "/api/v1/auth/resend-verification", json={"email": "gapfill@example.com"}
        )
        assert second.status_code == 202
        assert second.json()["message"] == first.json()["message"]
        assert "verification_token" not in second.json()

    def test_resend_throttled_returns_429(self, client):
        with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=False)):
            response = client.post(
                "/api/v1/auth/resend-verification", json={"email": "flood@example.com"}
            )

        assert response.status_code == 429

    def test_production_resend_unavailable_for_all_accounts(self, client, registered):
        with patch("app.api.routes.auth.settings.ENVIRONMENT", "production"):
            existing = client.post(
                "/api/v1/auth/resend-verification", json={"email": "gapfill@example.com"}
            )
            unknown = client.post(
                "/api/v1/auth/resend-verification", json={"email": "nobody@example.com"}
            )
        assert existing.status_code == unknown.status_code == 503
        assert existing.json() == unknown.json()
        assert "verification_token" not in existing.json()

    def test_verify_email_for_unknown_user_returns_400(self, client):
        response = client.post(
            "/api/v1/auth/verify-email",
            json={"email": "nobody@example.com", "token": "some.jwt.here"},
        )

        assert response.status_code == 400


class TestMfaEdgeCases:
    def test_verify_mfa_without_setup_returns_400(self, client, registered):
        response = client.post(
            "/api/v1/auth/mfa/verify", headers=registered["headers"], json={"code": "123456"}
        )

        assert response.status_code == 400

    def test_setup_mfa_when_already_enabled_returns_409(self, client, registered):
        import pyotp

        setup = client.post("/api/v1/auth/mfa/setup", headers=registered["headers"])
        secret = setup.json()["secret"]

        ok = client.post(
            "/api/v1/auth/mfa/verify",
            headers=registered["headers"],
            json={"code": pyotp.TOTP(secret).now()},
        )
        assert ok.status_code == 200

        again = client.post("/api/v1/auth/mfa/setup", headers=registered["headers"])
        assert again.status_code == 409

    def test_disable_mfa_when_not_enabled(self, client, registered):
        response = client.post(
            "/api/v1/auth/mfa/disable",
            headers=registered["headers"],
            json={"code": "123456"},
        )

        assert response.status_code == 200
        assert response.json()["message"] == "MFA is not enabled"

    def test_mfa_login_verify_rate_limited_returns_429(self, client):
        """#77/#97: TOTP brute-force on the challenge exchange is throttled."""
        with patch("app.api.routes.auth.allow", new=AsyncMock(return_value=False)):
            response = client.post(
                "/api/v1/auth/mfa/login-verify",
                json={"mfa_challenge": "any.challenge.token", "code": "123456"},
            )

        assert response.status_code == 429


class TestChangePasswordEdgeCases:
    def test_change_password_wrong_current_password_returns_401(self, client, registered):
        response = client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "WrongPass456!", "new_password": "NewSecurePass789!"},
            headers=registered["headers"],
        )

        assert response.status_code == 401

    def test_change_password_weak_new_password_returns_422(self, client, registered):
        response = client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "SecurePass123!", "new_password": "weak"},
            headers=registered["headers"],
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("new_password", "why"),
        [
            ("Aa1!" + "correct-horse-battery-staple-" * 2 + "éééééééééé", "accents"),
            ("Aa1!" + "\U0001f600" * 26, "emoji"),
        ],
    )
    def test_change_password_over_the_byte_cap_is_422_not_500(
        self, client, registered, new_password, why
    ):
        """#849: this is where the 500 in the issue report actually reproduces.

        ``/register`` wraps ``hash_password`` in a ``ValueError`` handler that
        answers 400, but ``/change-password`` has only a blanket
        ``except Exception`` -> 500. A password over bcrypt's 72-*byte* limit
        that still satisfies the 72-*character* schema limit therefore reached
        ``hash_password`` and turned a password change into a server error.

        The correct answer is 422, like every other rejected password on this
        endpoint -- it is client input, not a server fault.
        """
        assert len(new_password) <= 72
        assert len(new_password.encode("utf-8")) > 72

        response = client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "SecurePass123!", "new_password": new_password},
            headers=registered["headers"],
        )

        assert response.status_code == 422, response.text
        assert "72 bytes" in response.text

    def test_over_byte_cap_password_change_leaves_the_old_password_working(
        self, client, registered
    ):
        """A rejected password change must not half-apply."""
        over_cap = "Aa1!" + "\U0001f600" * 26

        response = client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "SecurePass123!", "new_password": over_cap},
            headers=registered["headers"],
        )
        assert response.status_code == 422

        login = client.post(
            "/api/v1/auth/login",
            json={"email": "gapfill@example.com", "password": "SecurePass123!"},
        )
        assert login.status_code == 200


# ==========================================================================
# validate_password_strength — the NIST-style rules
#
# These raises are unreachable through the request schemas (Pydantic's
# min_length / field validator run first for the length and type rules), so the
# shared helper is asserted directly.
# ==========================================================================


class TestValidatePasswordStrength:
    def test_shorter_than_twelve_characters_is_rejected(self):
        from app.schemas import validate_password_strength

        with pytest.raises(ValueError, match="at least 12 characters"):
            validate_password_strength("Sh0rt!")

    def test_single_character_class_is_rejected(self):
        from app.schemas import validate_password_strength

        with pytest.raises(ValueError, match="at least two character types"):
            validate_password_strength("alllowercaseletters")

    def test_digits_only_is_rejected(self):
        from app.schemas import validate_password_strength

        with pytest.raises(ValueError, match="at least two character types"):
            validate_password_strength("123456789012")

    def test_two_character_classes_are_enough(self):
        from app.schemas import validate_password_strength

        assert validate_password_strength("correct-horse-battery-staple") == (
            "correct-horse-battery-staple"
        )
        assert validate_password_strength("lowercaseonly123") == "lowercaseonly123"

    def test_breach_list_password_is_rejected(self):
        from app.schemas import validate_password_strength

        with pytest.raises(ValueError, match="too common"):
            validate_password_strength("Password1234")

    def test_breach_list_check_is_case_insensitive(self):
        from app.schemas import validate_password_strength

        with pytest.raises(ValueError, match="too common"):
            validate_password_strength("PASSWORD12345")

    def test_strong_passphrase_with_symbols_passes(self):
        from app.schemas import validate_password_strength

        assert validate_password_strength("Tr0ub4dor&3!xKcd") == "Tr0ub4dor&3!xKcd"

    def test_registration_schema_enforces_the_same_rules(self):
        from app.schemas import UserRegisterRequest

        with pytest.raises(ValueError):
            UserRegisterRequest(birth_date="1990-01-31", email="a@example.com", password="short")

        with pytest.raises(ValueError):
            UserRegisterRequest(
                birth_date="1990-01-31", email="a@example.com", password="Password1234"
            )

        ok = UserRegisterRequest(
            birth_date="1990-01-31", email="a@example.com", password="correct-horse-battery-staple"
        )
        assert ok.password == "correct-horse-battery-staple"

    def test_change_password_schema_enforces_the_same_rules(self):
        from app.schemas import ChangePasswordRequest

        with pytest.raises(ValueError, match="too common"):
            ChangePasswordRequest(current_password="Whatever123!", new_password="qwerty123456")

        ok = ChangePasswordRequest(
            current_password="Whatever123!", new_password="a-long-enough-passphrase"
        )
        assert ok.new_password == "a-long-enough-passphrase"
