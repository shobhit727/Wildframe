"""Moderation journeys: the flag -> queue -> decision flow and the DMCA surface, through the gateway.

What EXISTS is asserted (authz, validation, the empty queue shape). What cannot work today is ONE strict xfail each,
with the evidence in its reason: a user cannot flag any title (moderation-service cannot resolve the content owner),
and the DMCA router is not mounted (#1026).
"""

from __future__ import annotations

import pytest

from commerce_support import admin_account, create_content, register

MOD = "/moderation/api/v1/moderation"
pytestmark = pytest.mark.journey


def _published_title(client, admin):
    title = create_content(client, admin)
    r = client.post(
        f"/content/api/v1/content/{title['id']}/publish",
        json={"status": "published"},
        headers=admin.headers,
    )
    assert r.status_code == 200, r.text
    return title


def test_queue_and_decisions_are_admin_only_and_flags_are_validated(client):
    admin, user = admin_account(client), register(client, "reporter")
    assert client.get(f"{MOD}/queue", headers=user.headers).status_code == 403
    assert client.get(f"{MOD}/queue").status_code == 401
    q = client.get(f"{MOD}/queue", headers=admin.headers)
    assert (
        q.status_code == 200
        and set(q.json()) == {"items", "total"}
        and q.json()["total"] == len(q.json()["items"])
    )
    assert (
        client.post(
            f"{MOD}/decisions",
            json={"flag_id": "00000000-0000-0000-0000-000000000000", "decision": "reject"},
            headers=user.headers,
        ).status_code
        == 403
    )
    assert client.get(f"{MOD}/strikes/{user.user_id}", headers=user.headers).status_code == 403
    bad = client.post(
        f"{MOD}/flags",
        json={"content_id": "00000000-0000-0000-0000-000000000000", "flag_reason": "because"},
        headers=user.headers,
    )
    assert bad.status_code == 422, bad.text  # reason must be spam|inappropriate|copyright|other


@pytest.mark.xfail(
    strict=True,
    reason="moderation-service cannot resolve any title: compose gives it no CONTENT_SERVICE_URL so it "
    "calls http://content-service:8003 (503 'could not resolve content'); with the URL fixed it answers 404 "
    "because content-service has no way to set creator_id. So no flag, queue item or decision can exist",
)
def test_user_flags_a_title_admin_sees_it_in_the_queue_and_decides(client):
    admin, user = admin_account(client), register(client, "flagger")
    title = _published_title(client, admin)
    r = client.post(
        f"{MOD}/flags",
        json={"content_id": title["id"], "flag_reason": "spam"},
        headers=user.headers,
    )
    assert r.status_code == 201, f"{r.status_code}: {r.text}"
    flag_id = r.json()["id"]
    queue = client.get(f"{MOD}/queue", headers=admin.headers).json()
    assert flag_id in [i["id"] for i in queue["items"]]
    d = client.post(
        f"{MOD}/decisions", json={"flag_id": flag_id, "decision": "approve"}, headers=admin.headers
    )
    assert d.status_code == 201, d.text
    assert flag_id not in [
        i["id"] for i in client.get(f"{MOD}/queue", headers=admin.headers).json()["items"]
    ]


@pytest.mark.xfail(
    strict=True,
    reason="#1026: moderation-service/app/main.py mounts only moderation_router; "
    "api/routes/dmca.py (takedown, counter-notice) is never included, so the DMCA endpoints answer 404",
)
def test_dmca_takedown_endpoint_is_mounted(client):
    admin = admin_account(client)
    r = client.post("/moderation/dmca/takedown", json={}, headers=admin.headers)
    assert r.status_code != 404, "DMCA takedown route is not mounted"
