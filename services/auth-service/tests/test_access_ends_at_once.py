"""A password change or a suspension ends access at once, in every service."""

import pytest
from wildframe_auth import TokenRevokedError, ensure_not_revoked

from app.core import event_consumer
from test_logout_ends_session import (  # noqa: F401 - fixtures
    _bearer,
    _claims,
    _login,
    _register,
    client,
    store,
)


async def _assert_revoked_everywhere(token):
    """What every other service checks: the shared list, no database."""
    with pytest.raises(TokenRevokedError):
        await ensure_not_revoked(token, _claims(token))


async def _change_password(client, token):
    return await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "SecurePassword123!", "new_password": "AnotherPassword456!"},
        headers=_bearer(token),
    )


async def test_a_password_change_reaches_the_shared_list_at_once(client, store):
    await _register(client)
    first = await _login(client)
    second = await _login(client)

    assert (await _change_password(client, first["access_token"])).status_code == 204

    for tokens in (first, second):
        await _assert_revoked_everywhere(tokens["access_token"])


async def test_a_password_change_succeeds_when_the_list_cannot_be_written(client, monkeypatch):
    async def down(*args, **kwargs):
        raise OSError("redis is down")

    from wildframe_auth import revocation

    await _register(client)
    tokens = await _login(client)
    monkeypatch.setattr(revocation, "_client", lambda: type("Down", (), {"set": down})())

    assert (await _change_password(client, tokens["access_token"])).status_code == 204


@pytest.mark.parametrize("status", ["suspended", "banned"])
async def test_a_suspension_reaches_the_shared_list_at_once(
    client, store, test_session_factory, status
):
    await _register(client)
    tokens = await _login(client)
    user_id = _claims(tokens["access_token"])["sub"]

    await event_consumer._apply_moderation(test_session_factory, user_id, status)

    await _assert_revoked_everywhere(tokens["access_token"])
