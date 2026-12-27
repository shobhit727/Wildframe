"""Account mail: written with its cause, sent by a worker, no secret at rest."""

# ruff: noqa: F811 - pytest fixtures are imported by name

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update


from app.api.routes.auth import verify_email
from app.core import mail
from app.core.settings import settings
from app.models import AccountMail, User
from app.schemas import VerifyEmailRequest
from test_logout_ends_session import (  # noqa: F401, F811 - fixtures
    _bearer,
    _login,
    _register,
    client,
    store,
)

EMAIL = "viewer@example.com"


class Outbox:
    def __init__(self, failure=None):
        self.sent = []
        self.failure = failure

    async def __call__(self, message):
        if self.failure:
            raise self.failure
        self.sent.append(message)


async def _rows(sessions):
    async with sessions() as db:
        return list(
            (await db.execute(select(AccountMail).order_by(AccountMail.created_at))).scalars()
        )


async def _make_due(sessions):
    async with sessions() as db:
        await db.execute(update(AccountMail).values(next_attempt_at=datetime.now(UTC)))
        await db.commit()


def _token(message):
    return message["link"].split("#token=")[1]


async def _verify(client, token):
    return await client.post("/api/v1/auth/verify-email", json={"token": token})


async def _verified(client):
    tokens = await _login(client)
    response = await client.get("/api/v1/auth/me", headers=_bearer(tokens["access_token"]))
    return response.json()["email_verified"]


async def test_registering_mails_a_link_that_verifies_the_address_once(
    client, store, test_session_factory
):
    await _register(client)
    outbox = Outbox()

    await mail.run_once(test_session_factory, outbox)

    (message,) = outbox.sent
    assert message["to"] == EMAIL and message["template"] == "verify_email"
    assert message["link"].startswith(f"{settings.PUBLIC_WEB_URL}/verify-email#token=")
    assert not await _verified(client)
    assert (await _verify(client, _token(message))).status_code == 200
    assert await _verified(client)
    assert (await _verify(client, _token(message))).status_code == 400


async def test_the_database_holds_no_secret_from_the_link(client, store, test_session_factory):
    await _register(client)
    outbox = Outbox()
    await mail.run_once(test_session_factory, outbox)

    (row,) = await _rows(test_session_factory)

    token = _token(outbox.sent[0])
    stored = [str(getattr(row, c.name)) for c in AccountMail.__table__.columns]
    assert not any(token in value for value in stored)
    assert row.token_hash == mail.token_hash(token) and row.status == "sent"


async def test_a_mail_outlives_an_outage_and_carries_the_same_link(
    client, store, test_session_factory
):
    await _register(client)
    await mail.run_once(test_session_factory, Outbox(failure=ConnectionError()))
    (row,) = await _rows(test_session_factory)
    assert (row.status, row.attempts) == ("pending", 1)
    first_hash = row.token_hash

    outbox = Outbox()
    await mail.run_once(test_session_factory, outbox)
    assert outbox.sent == []  # it waits before the next try
    await _make_due(test_session_factory)
    await mail.run_once(test_session_factory, outbox)

    assert mail.token_hash(_token(outbox.sent[0])) == first_hash


async def test_a_refused_address_is_listed_as_dead(client, store, test_session_factory):
    await _register(client)

    await mail.run_once(test_session_factory, Outbox(failure=mail.Undeliverable()))

    (row,) = await _rows(test_session_factory)
    assert row.status == "dead"
    assert mail.DEAD._value.get() == 1


async def test_a_mail_is_given_up_after_enough_tries_and_a_day(client, store, test_session_factory):
    await _register(client)
    async with test_session_factory() as db:
        await db.execute(
            update(AccountMail).values(
                attempts=settings.MAIL_MAX_ATTEMPTS,
                created_at=datetime.now(UTC) - timedelta(hours=25),
            )
        )
        await db.commit()

    await mail.run_once(test_session_factory, Outbox(failure=ConnectionError()))

    assert (await _rows(test_session_factory))[0].status == "dead"


async def test_an_expired_link_does_not_verify(client, store, test_session_factory):
    await _register(client)
    outbox = Outbox()
    await mail.run_once(test_session_factory, outbox)
    async with test_session_factory() as db:
        await db.execute(update(AccountMail).values(expires_at=datetime.now(UTC)))
        await db.commit()

    assert (await _verify(client, _token(outbox.sent[0]))).status_code == 400


@pytest.mark.parametrize("environment", ["development", "production"])
async def test_send_again_answers_alike_and_mails_only_an_unverified_account(
    client, store, test_session_factory, monkeypatch, environment
):
    await _register(client)
    outbox = Outbox()
    await mail.run_once(test_session_factory, outbox)
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)

    answers = []
    for address in (EMAIL, f"{uuid.uuid4().hex}@example.com"):
        response = await client.post("/api/v1/auth/resend-verification", json={"email": address})
        answers.append((response.status_code, response.json()))
    await mail.run_once(test_session_factory, outbox)

    assert answers[0] == answers[1] and answers[0][0] == 202
    assert "token" not in str(answers[0][1])
    assert [m["to"] for m in outbox.sent] == [EMAIL, EMAIL]
    assert len(await _rows(test_session_factory)) == 2  # the unknown address is forgotten


async def test_a_password_change_is_mailed(client, store, test_session_factory):
    await _register(client)
    tokens = await _login(client)
    response = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "SecurePassword123!", "new_password": "AnotherPassword456!"},
        headers=_bearer(tokens["access_token"]),
    )
    assert response.status_code == 204
    outbox = Outbox()

    await mail.run_once(test_session_factory, outbox)

    changed = [m for m in outbox.sent if m["template"] == "password_changed"]
    assert [m["to"] for m in changed] == [EMAIL] and "link" not in changed[0]


async def _mailed_link(client, test_session_factory, email=EMAIL):
    response = await client.post(
        "/api/v1/auth/register", json={"email": email, "password": "SecurePassword123!"}
    )
    outbox = Outbox()
    await mail.run_once(test_session_factory, outbox)
    return response.json()["access_token"], _token(outbox.sent[0])


@pytest.mark.parametrize(
    "change", [{"is_active": False}, {"email": "moved@example.com"}], ids=["disabled", "moved"]
)
async def test_a_link_is_void_for_a_disabled_account_or_another_address(
    client, store, test_session_factory, change
):
    _, token = await _mailed_link(client, test_session_factory)
    async with test_session_factory() as db:
        await db.execute(update(User).values(**change))
        await db.commit()

    assert (await _verify(client, token)).status_code == 400


async def test_only_the_secret_from_the_mail_verifies(client, store, test_session_factory):
    access, token = await _mailed_link(client, test_session_factory, "Mixed.Case@Example.COM")

    for wrong in (access, token[:-1] + ("A" if token[-1] != "A" else "B"), "x" * 40):
        assert (await _verify(client, wrong)).status_code in (400, 422)
    assert (await _verify(client, token)).status_code == 200


async def test_of_two_uses_at_once_one_wins(client, store, test_session_factory):
    _, token = await _mailed_link(client, test_session_factory)

    async def use():
        async with test_session_factory() as db:
            try:
                await verify_email(VerifyEmailRequest(token=token), db)
            except HTTPException as exc:
                return exc.status_code
        return 200

    assert sorted(await asyncio.gather(use(), use())) == [200, 400]
