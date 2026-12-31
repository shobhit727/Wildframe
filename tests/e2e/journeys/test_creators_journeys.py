"""Creator onboarding journeys, through the gateway: onboard, replay, double-submit race, self-service limits.

#859 says a replayed onboarding returns 500 instead of 409. That is about ``app/api/routes/onboarding.py``, a router
``creators-service/app/main.py`` never mounts; the mounted ``POST /creators/api/v1/creators/onboard`` checks first and
answers 409, so the journeys below pass and #859 does not reproduce on the route users can reach.

Proven able to fail (AGENTS.md 19.1): a scratch copy of creators-service with the 409 guard removed (see PR body).
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from commerce_support import creators_api, register
from wfe2e import SETTINGS, db_row, db_rows

PROFILE = {
    "display_name": "E2E Studio",
    "bio": "hand-drawn shorts",
    "region_code": "US",
    "currency": "USD",
}


@pytest.mark.journey
def test_onboard_creates_the_account_and_its_pool_balance(client):
    acct = register(client, "creator")
    client, CREATORS = creators_api(client)
    r = client.post(f"{CREATORS}/onboard", json=PROFILE, headers=acct.headers)
    assert r.status_code == 200, r.text
    created = r.json()
    assert (
        created["user_id"] == acct.user_id
        and created["kyc_status"] == "pending"
        and created["is_active"] is True
    )

    row = db_row(
        "creators",
        "select id, display_name, region_code, currency, kyc_status, kyc_verified_at, "
        "stripe_connect_account_id from creator_accounts where user_id = %s",
        (acct.user_id,),
    )
    assert row is not None and str(row["id"]) == created["id"]
    assert (row["display_name"], row["region_code"], row["currency"]) == ("E2E Studio", "US", "USD")
    assert (
        row["kyc_status"] == "PENDING"
        and row["kyc_verified_at"] is None
        and row["stripe_connect_account_id"] is None
    )

    me = client.get(f"{CREATORS}/me", headers=acct.headers)
    assert me.status_code == 200 and me.json()["id"] == created["id"]
    balance = client.get(f"{CREATORS}/me/balance", headers=acct.headers)
    assert balance.status_code == 200 and balance.json()["accrued_cents"] == 0, balance.text
    assert client.get(f"{CREATORS}/me/ledger", headers=acct.headers).json() == []


@pytest.mark.journey
def test_onboarding_replay_is_409_and_changes_nothing(client):
    acct = register(client, "replay")
    client, CREATORS = creators_api(client)
    first = client.post(f"{CREATORS}/onboard", json=PROFILE, headers=acct.headers)
    assert first.status_code == 200, first.text
    replay = client.post(
        f"{CREATORS}/onboard", json={**PROFILE, "display_name": "Hijack"}, headers=acct.headers
    )
    assert replay.status_code == 409, f"{replay.status_code}: {replay.text}"  # #859 claims 500
    rows = db_rows(
        "creators", "select display_name from creator_accounts where user_id = %s", (acct.user_id,)
    )
    assert [r["display_name"] for r in rows] == ["E2E Studio"], rows


@pytest.mark.journey
@pytest.mark.xfail(
    strict=True,
    reason="#859: onboarding checks then inserts with no unique-violation handling, so a "
    "double submit that races past the check gets 500 from the user_id unique constraint, not 409",
)
def test_double_submit_race_creates_exactly_one_account_and_never_5xx(client):
    """Fires 16 simultaneous onboardings for a fresh user, up to 12 rounds (the race window is narrow, so a single round
    hits it only about half the time; a bounded loop, not a sleep, makes the result stable). Fixed code never 5xxs.
    """
    gateway = client
    workers = 16
    bad: list[int] = []
    for _round in range(12):
        acct = register(gateway, "race")
        api, creators = creators_api(gateway)
        gate = threading.Barrier(workers)

        def submit(_):
            with httpx.Client(base_url=api.base_url, verify=SETTINGS.tls_verify, timeout=30) as c:
                c.get(
                    f"{creators}/me", headers=acct.headers
                )  # warm the connection, then fire together
                gate.wait(timeout=20)
                return c.post(f"{creators}/onboard", json=PROFILE, headers=acct.headers).status_code

        with ThreadPoolExecutor(workers) as pool:
            codes = sorted(pool.map(submit, range(workers)))
        # the data is right either way: exactly one row
        assert (
            len(
                db_rows(
                    "creators", "select 1 from creator_accounts where user_id = %s", (acct.user_id,)
                )
            )
            == 1
        )
        bad = [c for c in codes if c >= 500]
        if bad:
            break
    assert (
        not bad
    ), f"concurrent duplicate onboarding answered {bad} (want 200 once, 409 for the rest); codes={codes}"


@pytest.mark.journey
def test_creator_cannot_verify_their_own_kyc_or_read_admin_routes(client):
    acct = register(client, "selfserve")
    client, CREATORS = creators_api(client)
    assert client.post(f"{CREATORS}/onboard", json=PROFILE, headers=acct.headers).status_code == 200
    r = client.put(
        f"{CREATORS}/me",
        json={"bio": "new bio", "kyc_status": "verified", "is_active": False},
        headers=acct.headers,
    )
    assert r.status_code == 200, r.text
    assert (
        r.json()["bio"] == "new bio"
        and r.json()["kyc_status"] == "pending"
        and r.json()["is_active"] is True
    )
    row = db_row(
        "creators",
        "select bio, kyc_status, is_active from creator_accounts where user_id = %s",
        (acct.user_id,),
    )
    assert row == {"bio": "new bio", "kyc_status": "PENDING", "is_active": True}
    # admin surface: a plain user is refused, and so is a caller with no token
    denied = client.post(
        CREATORS.replace("/api/v1/creators", "/api/v1/admin/creators") + f"/{acct.user_id}/payouts",
        json={},
        headers=acct.headers,
    )
    assert denied.status_code == 403, denied.text
    assert client.post(f"{CREATORS}/onboard", json=PROFILE).status_code == 401
