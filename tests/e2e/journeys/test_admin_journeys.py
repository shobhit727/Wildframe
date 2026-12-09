"""Admin journeys: login -> step-up -> moderation action, the missing-step-up refusal, step-up replay.

Known defects pinned as ONE strict xfail each (they flip red when fixed, and the marker is then deleted):
* #1106 - a missing step-up answers 401 on main; the fix answers 403 (401 makes the web client log the admin out);
* #1066 - a single-use step-up token is accepted again inside the 60 s verification leeway after its replay entry expires;
* #1105 - ``POST /content/flag`` validates ``status`` and discards it; and admin "removed" never reaches content-service.
"""

from __future__ import annotations

import time

import jwt
import pytest

from commerce_support import (
    AUTH,
    admin_account,
    admin_api,
    bearer,
    create_content,
    jwt_private_key,
    register,
    step_up_token,
)
from wfe2e import db_row, wait_until

ADMIN = "/admin/api/v1/admin"
pytestmark = pytest.mark.journey


def _moderate(client, admin, target_id, status, reauth=None):
    headers = dict(admin.headers)
    if reauth:
        headers["X-Admin-Reauth"] = reauth
    api, prefix = admin_api(client)
    return api.post(
        f"{prefix}/users/moderate",
        json={"user_id": target_id, "status": status, "reason": "e2e"},
        headers=headers,
    )


def _can_login(client, user) -> int:
    return client.post(
        f"{AUTH}/login", json={"email": user.email, "password": user.password}
    ).status_code


def test_step_up_then_suspend_blocks_the_users_login(client):
    admin, target = admin_account(client), register(client, "victim")
    assert _can_login(client, target) == 200
    reauth = step_up_token(client, admin)
    r = _moderate(client, admin, target.user_id, "suspended", reauth)
    assert (
        r.status_code == 200
        and r.json()["status"] == "suspended"
        and r.json()["moderated_by"] == admin.user_id
    ), r.text
    row = db_row(
        "admin",
        "select status, moderated_by from user_moderations where user_id = %s order by id desc",
        (target.user_id,),
    )
    assert row["status"] == "suspended" and row["moderated_by"] == admin.user_id
    # user.moderated -> auth-service consumer deactivates the account
    wait_until(
        lambda: _can_login(client, target) == 401,
        timeout=None,
        desc="user.moderated -> auth-service blocks login",
        logs=("admin-service", "auth-service"),
    )
    listed = client.get(f"{ADMIN}/users/moderated", headers=admin.headers)
    assert target.user_id in [u["user_id"] for u in listed.json()]


def test_moderation_without_step_up_is_refused_and_changes_nothing(client):
    admin, target = admin_account(client), register(client, "bystander")
    r = _moderate(client, admin, target.user_id, "banned")
    assert r.status_code in (401, 403), r.text
    wrong = _moderate(
        client, admin, target.user_id, "banned", reauth=admin.token
    )  # an access token is not a step-up token
    assert wrong.status_code in (401, 403), wrong.text
    assert (
        db_row("admin", "select 1 as x from user_moderations where user_id = %s", (target.user_id,))
        is None
    )
    assert _can_login(client, target) == 200
    # a plain user cannot even reach the action, with or without a step-up
    assert _moderate(client, register(client, "plain"), target.user_id, "banned").status_code == 403
    # and only an admin can obtain a step-up token
    assert (
        client.post(
            f"{AUTH}/step-up", json={"password": target.password}, headers=target.headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{AUTH}/step-up", json={"password": "wrong-password"}, headers=admin.headers
        ).status_code
        == 401
    )


@pytest.mark.xfail(
    strict=True,
    reason="PR #1106 (fixes #1052) is not on main: a missing X-Admin-Reauth answers 401, which "
    "the web client treats as an expired session and logs the admin out; it must be 403",
)
def test_moderation_without_step_up_answers_403(client):
    admin, target = admin_account(client), register(client, "bystander403")
    r = _moderate(client, admin, target.user_id, "banned")
    assert r.status_code == 403, f"{r.status_code}: {r.text}"


def test_a_step_up_token_is_single_use(client):
    admin, t1, t2 = admin_account(client), register(client, "once1"), register(client, "once2")
    reauth = step_up_token(client, admin)
    assert _moderate(client, admin, t1.user_id, "active", reauth).status_code == 200
    again = _moderate(client, admin, t2.user_id, "active", reauth)
    assert again.status_code in (
        401,
        403,
    ), f"a consumed step-up token was accepted again: {again.status_code}"
    assert (
        db_row("admin", "select 1 as x from user_moderations where user_id = %s", (t2.user_id,))
        is None
    )


@pytest.mark.xfail(
    strict=True,
    reason="#1066: the step-up replay cache entry expires at the token's exp but the verifier "
    "accepts the token for 60 s more, so the 'single-use' token works a second time in that window",
)
def test_step_up_token_cannot_be_replayed_inside_the_verification_leeway(client):
    """Mints a step-up token that expires in 3 s (same claims and kid as a real one, signed with auth-service's key from
    E2E_JWT_PRIVATE_KEY_FILE): the only way to reach the window without a 5 minute wait."""
    admin, t1, t2 = admin_account(client), register(client, "leeway1"), register(client, "leeway2")
    real = step_up_token(client, admin)
    claims = jwt.decode(real, options={"verify_signature": False})
    header = jwt.get_unverified_header(real)
    now = int(time.time())
    claims.update(iat=now, exp=now + 3, jti=f"stepup_e2e_{now}_{t1.user_id[:8]}")
    short = jwt.encode(claims, jwt_private_key(), algorithm="RS256", headers={"kid": header["kid"]})
    assert (
        _moderate(client, admin, t1.user_id, "active", short).status_code == 200
    ), "the minted token must work once"
    wait_until(
        lambda: time.time() > claims["exp"] + 1,
        timeout=10,
        desc="token past exp, replay-cache entry gone",
        interval=0.5,
    )
    replay = _moderate(client, admin, t2.user_id, "active", short)
    assert replay.status_code in (
        401,
        403,
    ), f"replay accepted {int(time.time()) - claims['exp']} s after exp: {replay.status_code}"


def test_flagging_content_records_a_flag_and_lists_it(client):
    admin = admin_account(client)
    title = create_content(client, admin)
    r = client.post(
        f"{ADMIN}/content/flag",
        json={
            "content_id": title["id"],
            "content_type": "movie",
            "reason": "e2e",
            "status": "flagged",
        },
        headers=admin.headers,
    )
    assert r.status_code == 200 and r.json()["status"] == "flagged", r.text
    row = db_row(
        "admin",
        "select status, reason from content_moderations where content_id = %s",
        (title["id"],),
    )
    assert row == {"status": "flagged", "reason": "e2e"}
    assert title["id"] in [
        c["content_id"]
        for c in client.get(f"{ADMIN}/content/flagged", headers=admin.headers).json()
    ]
    # a second identical report does not inflate the queue
    client.post(
        f"{ADMIN}/content/flag",
        json={
            "content_id": title["id"],
            "content_type": "movie",
            "reason": "e2e",
            "status": "flagged",
        },
        headers=admin.headers,
    )
    assert (
        sum(
            1
            for c in client.get(f"{ADMIN}/content/flagged", headers=admin.headers).json()
            if c["content_id"] == title["id"]
        )
        == 1
    )


@pytest.mark.xfail(
    strict=True,
    reason="#1051 / PR #1105: POST /content/flag validates `status` then hard-codes 'flagged', so "
    "a request for 'removed' answers 200 with status 'flagged'",
)
def test_flag_honours_the_requested_status(client):
    admin = admin_account(client)
    title = create_content(client, admin)
    r = client.post(
        f"{ADMIN}/content/flag",
        json={
            "content_id": title["id"],
            "content_type": "movie",
            "reason": "e2e",
            "status": "removed",
        },
        headers={**admin.headers, "X-Admin-Reauth": step_up_token(client, admin)},
    )
    assert r.status_code == 200 and r.json()["status"] == "removed", r.text


@pytest.mark.xfail(
    strict=True,
    reason="admin 'removed' only writes an admin_db row: admin-service never tells content-service, "
    "so the title stays published and publicly readable after the admin removed it",
)
def test_removing_flagged_content_takes_it_off_the_catalogue(client):
    admin, viewer = admin_account(client), register(client, "viewer")
    title = create_content(client, admin)
    assert (
        client.post(
            f"/content/api/v1/content/{title['id']}/publish",
            json={"status": "published"},
            headers=admin.headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"{ADMIN}/content/flag",
            json={
                "content_id": title["id"],
                "content_type": "movie",
                "reason": "e2e",
                "status": "flagged",
            },
            headers=admin.headers,
        ).status_code
        == 200
    )
    # json={} avoids the body-less POST 502 of #1232; the route takes only query parameters
    r = client.post(
        f"{ADMIN}/content/resolve",
        params={"content_id": title["id"], "status": "removed"},
        json={},
        headers={**admin.headers, "X-Admin-Reauth": step_up_token(client, admin)},
    )
    assert r.status_code == 200 and r.json()["status"] == "removed", r.text
    seen = client.get(f"/content/api/v1/content/{title['id']}", headers=viewer.headers)
    assert seen.status_code == 404 or seen.json().get("status") != "published", seen.text[:200]
