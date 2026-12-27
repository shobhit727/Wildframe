"""The internal mail route: who may call it, one copy per mail, honest answers."""

import smtplib
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
import wildframe_auth
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from wildframe_auth.verifier import clear_jwks_cache

from app.api import internal_routes
from app.core.database import get_db
from app.core.settings import settings
from app.main import create_app
from app.models import Base
from tests._test_jwks import JWKS, PRIVATE_PEM

LINK = "https://www.example.com/verify-email#token=abc"


def _token(**claims):
    now = datetime.now(UTC)
    payload = {
        "sub": "service:auth-service",
        "type": "service",
        "aud": "wildframe-internal",
        "iss": settings.JWT_ISSUER,
        "iat": now,
        "exp": now + timedelta(seconds=60),
        **claims,
    }
    return jwt.encode(payload, PRIVATE_PEM, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture(autouse=True)
def _jwks(monkeypatch):
    async def fetch(url):
        return JWKS

    monkeypatch.setattr(wildframe_auth.verifier, "fetch_jwks", fetch)
    clear_jwks_cache()
    yield
    clear_jwks_cache()


@pytest.fixture
def sent(monkeypatch):
    messages: list = []
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.test")
    monkeypatch.setattr(internal_routes, "send_smtp", messages.append)
    return messages


@pytest.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/mail.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def database():
        async with sessions() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_db] = database
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    await engine.dispose()


def _mail(template="verify_email", **changes):
    body = {"id": str(uuid.uuid4()), "template": template, "to": "viewer@example.com"}
    if template == "verify_email":
        body["link"] = LINK
    return body | changes


async def _post(client, body, token=None):
    headers = {"Authorization": f"Bearer {token or _token()}"}
    return await client.post("/internal/mail", json=body, headers=headers)


async def test_a_mail_is_sent_once_as_text_and_html(client, sent):
    body = _mail()

    first = await _post(client, body)
    again = await _post(client, body)

    assert (first.status_code, again.status_code) == (200, 200)
    (message,) = sent
    assert message["To"] == "viewer@example.com"
    assert message["Message-ID"].startswith(f"<{body['id']}@")
    for part in ("plain", "html"):
        assert LINK in message.get_body((part,)).get_content()


async def test_the_password_notice_has_no_link(client, sent):
    assert (await _post(client, _mail("password_changed"))).status_code == 200
    assert "http" not in sent[0].get_body(("plain",)).get_content()


# covers: notification-service | POST /internal/mail | authz
@pytest.mark.parametrize(
    "claims,expected",
    [
        ({"type": "access", "av": 0, "aud": "wildframe-api"}, 401),
        ({"aud": "wildframe-api"}, 401),
        ({"type": "access", "av": 0}, 401),
        ({"sub": "service:billing-service"}, 403),
        ({"sub": str(uuid.uuid4())}, 403),
    ],
)
async def test_only_our_own_mail_sender_may_call(client, sent, claims, expected):
    response = await _post(client, _mail(), _token(**claims))

    assert response.status_code == expected and sent == []


# covers: notification-service | POST /internal/mail | authn
async def test_no_token_no_mail(client, sent):
    assert (await client.post("/internal/mail", json=_mail())).status_code == 401
    assert sent == []


# covers: notification-service | POST /internal/mail | ratelimit
@pytest.mark.parametrize(
    "error,expected",
    [
        (smtplib.SMTPServerDisconnected("gone"), 503),
        (OSError("refused"), 503),
        (smtplib.SMTPRecipientsRefused({"viewer@example.com": (450, b"later")}), 503),
        (smtplib.SMTPRecipientsRefused({"viewer@example.com": (550, b"no such user")}), 422),
    ],
)
async def test_a_failure_says_whether_to_try_again(client, monkeypatch, sent, error, expected):
    def fail(message):
        raise error

    monkeypatch.setattr(internal_routes, "send_smtp", fail)
    body = _mail()

    assert (await _post(client, body)).status_code == expected

    monkeypatch.setattr(internal_routes, "send_smtp", sent.append)
    assert (await _post(client, body)).status_code == 200 and len(sent) == 1


# covers: notification-service | POST /internal/mail | fuzz
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"id": "not-a-uuid", "template": "verify_email", "to": "viewer@example.com"},
        _mail(template="anything"),
        _mail(to="viewer@example.com\r\nBcc: other@example.com"),
        _mail(to="x" * 10_000),
        _mail(link=["a"]),
    ],
)
async def test_junk_is_refused_and_nothing_is_sent(client, sent, body):
    assert (await _post(client, body)).status_code == 422 and sent == []


async def test_without_a_mail_server_it_is_a_retry_not_a_success(client, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "")

    assert (await _post(client, _mail())).status_code == 503
