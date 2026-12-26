"""Sign-in throttling through the route, against a real Redis.

Set ``WILDFRAME_TEST_REDIS_URL``; CI provides one.
"""

import os
import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.routes import auth as auth_routes
from app.core import rate_limit
from app.core.database import DatabaseManager
from app.core.settings import settings
from app.main import create_app
from app.models import AuthSession, Base

URL = os.environ.get("WILDFRAME_TEST_REDIS_URL")
PASSWORD = "SecurePass123!"
OWNER, ATTACKER = "203.0.113.10", "198.51.100.20"


@pytest.fixture
def app(tmp_path, monkeypatch):
    if not URL:
        if os.environ.get("CI"):
            pytest.fail("CI must set WILDFRAME_TEST_REDIS_URL")
        pytest.skip("set WILDFRAME_TEST_REDIS_URL to a disposable Redis")
    monkeypatch.setattr(settings, "REDIS_URL", URL)
    monkeypatch.setattr(rate_limit, "_client", None)
    monkeypatch.setattr(auth_routes, "allow", rate_limit.allow)  # undo the suite's stub
    database = f"{tmp_path}/login.db"
    schema = create_engine(f"sqlite:///{database}")
    Base.metadata.create_all(schema)
    schema.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}", poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(DatabaseManager, "get_engine", classmethod(lambda cls: engine))
    monkeypatch.setattr(DatabaseManager, "get_session_factory", classmethod(lambda cls: factory))
    with patch("app.main.setup_logging"):
        application = create_app()
        application.state.database_url = f"sqlite:///{database}"
        yield application


def _call(app, path, source, email, password):
    # One event loop per TestClient, so each gets its own Redis connection.
    rate_limit._client = None
    body = {"email": email, "password": password}
    if path == "register":
        body |= {"first_name": "A", "last_name": "B"}
    client = TestClient(app, client=(source, 5000))
    return client.post(f"/api/v1/auth/{path}", json=body).status_code


def _account(app):
    email = f"{uuid.uuid4().hex}@example.com"
    assert _call(app, "register", OWNER, email, PASSWORD) == 201
    return email


def _guess(app, source, email, times):
    return [_call(app, "login", source, email, "Wrong-Password-1") for _ in range(times)]


def test_the_owner_signs_in_from_their_own_address(app):
    email = _account(app)
    assert _guess(app, ATTACKER, email, 8) == [401] * 5 + [429] * 3
    assert _call(app, "login", OWNER, email, PASSWORD) == 200
    # The guessing address stays slowed, right password or not.
    assert _call(app, "login", ATTACKER, email, PASSWORD) == 429


def test_the_answers_do_not_say_whether_an_account_exists(app):
    email = _account(app)
    unknown = f"{uuid.uuid4().hex}@example.com"
    assert _guess(app, ATTACKER, email, 8) == _guess(app, ATTACKER, unknown, 8)


def test_a_correct_sign_in_clears_the_count(app):
    email = _account(app)
    for _ in range(3):
        assert _guess(app, OWNER, email, 4) == [401] * 4
        assert _call(app, "login", OWNER, email, PASSWORD) == 200


def _past_the_ceiling(app, monkeypatch, email):
    """Guesses from many free IPv6 /64s of one /48, until the account ceiling."""
    monkeypatch.setattr(settings, "LOGIN_ACCOUNT_RATE_LIMIT_ATTEMPTS", 6)
    return [_guess(app, f"2001:db8:bad:{n}::1", email, 1)[0] for n in range(1, 13)]


def test_one_network_gets_few_tries_past_the_ceiling(app, monkeypatch):
    email = _account(app)
    assert _past_the_ceiling(app, monkeypatch, email) == [401] * 8 + [429] * 4


def test_an_owner_who_only_registered_passes_the_ceiling(app, monkeypatch):
    email = _account(app)
    _past_the_ceiling(app, monkeypatch, email)
    # Their address is known from registering, even after a few typing mistakes.
    assert _guess(app, OWNER, email, 4) == [401] * 4
    assert _call(app, "login", OWNER, email, PASSWORD) == 200


def test_an_owner_on_a_new_network_is_not_locked_out(app, monkeypatch):
    email = _account(app)
    _past_the_ceiling(app, monkeypatch, email)
    assert _guess(app, "192.0.2.99", email, 1) == [401]
    assert _call(app, "login", "192.0.2.99", email, PASSWORD) == 200


def test_past_the_ceiling_the_answers_still_hide_whether_an_account_exists(app, monkeypatch):
    email = _account(app)
    unknown = f"{uuid.uuid4().hex}@example.com"
    assert _past_the_ceiling(app, monkeypatch, email) == _past_the_ceiling(
        app, monkeypatch, unknown
    )
    assert _guess(app, "192.0.2.50", email, 4) == _guess(app, "192.0.2.50", unknown, 4)


def _sessions(app):
    """How many sessions the sign-ins have started."""
    with create_engine(app.state.database_url).connect() as db:
        return db.execute(select(func.count()).select_from(AuthSession)).scalar_one()


def test_only_a_successful_sign_in_starts_a_session(app):
    email = _account(app)
    before = _sessions(app)
    assert _guess(app, ATTACKER, email, 6) == [401] * 5 + [429]
    assert _call(app, "login", ATTACKER, email, PASSWORD) == 429
    assert _sessions(app) == before

    assert _guess(app, OWNER, email, 4) == [401] * 4
    assert _call(app, "login", OWNER, email, PASSWORD) == 200
    assert _sessions(app) == before + 1
    assert _guess(app, OWNER, email, 5) == [401] * 5  # the count was cleared
