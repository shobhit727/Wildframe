"""Account mail end to end: sign-up to a confirmed address, through a real mailbox.

Needs the E2E stand-ins (Mailpit), see deployments/docker-compose.e2e.yml.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx
import pytest

from conftest import (
    AUTH_SERVICE,
    GATEWAY_URL,
    REGISTER_PASSWORD,
    auth_headers,
    ip_keyed,
    register_user,
)

MAILPIT_URL = os.environ.get("WILDFRAME_MAILPIT_URL", "http://localhost:8025")


@pytest.fixture(scope="module", autouse=True)
def require_mailbox() -> None:
    try:
        httpx.get(f"{MAILPIT_URL}/api/v1/info", timeout=3.0).raise_for_status()
    except httpx.HTTPError as exc:
        pytest.skip(f"No mailbox at {MAILPIT_URL} ({exc!r}); start the e2e profile.")


def mails_to(address: str, subject_part: str, timeout: float = 60.0) -> list[dict[str, Any]]:
    """The mails for ``address`` whose subject contains ``subject_part``."""
    deadline = time.monotonic() + timeout
    while True:
        found = httpx.get(f"{MAILPIT_URL}/api/v1/search", params={"query": f"to:{address}"})
        mails = [
            httpx.get(f"{MAILPIT_URL}/api/v1/message/{m['ID']}").json()
            for m in found.json()["messages"]
            if subject_part in m["Subject"].lower()
        ]
        if mails or time.monotonic() > deadline:
            return mails
        time.sleep(1)


def test_sign_up_confirm_and_password_notice(client: httpx.Client) -> None:
    user = register_user(client)
    headers = auth_headers(user["access_token"])

    [mail] = mails_to(user["email"], "confirm")
    link = re.search(r"\S+/verify-email#token=([\w-]+)", mail["Text"])
    assert link, mail["Text"]
    assert link.group(0) in mail["HTML"]

    confirm = {"token": link.group(1)}
    first = ip_keyed(client, "post", f"{AUTH_SERVICE}/verify-email", json=confirm)
    assert first.status_code == 200, first.text
    assert client.get(f"{AUTH_SERVICE}/me", headers=headers).json()["email_verified"] is True
    again = ip_keyed(client, "post", f"{AUTH_SERVICE}/verify-email", json=confirm)
    assert again.status_code == 400, again.text

    changed = client.post(
        f"{AUTH_SERVICE}/change-password",
        headers=headers,
        json={"current_password": REGISTER_PASSWORD, "new_password": "AnotherPass456!"},
    )
    assert changed.status_code == 204, changed.text
    assert len(mails_to(user["email"], "password")) == 1


def test_gateway_forwards_no_internal_mail_route(client: httpx.Client) -> None:
    response = ip_keyed(
        client,
        "post",
        f"{GATEWAY_URL}/notifications/internal/mail",
        json={"id": "0" * 32, "template": "password_changed", "to": "a@wildframe-test.example"},
    )
    assert response.status_code == 404, response.text
