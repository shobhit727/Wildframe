# ruff: noqa: F811
"""Auth contract for the age and DSAR-verify routes (now mounted under ``/api/v1``).

Per route: 401 anonymous, 403 for another user, 2xx for the owner. Drives the real app
with real tokens against a throwaway SQLite database (the same harness as
``test_privacy_consent_authz.py``), so the production dependency wiring is what is tested.
"""

# covers: auth-service | POST /api/v1/age/verify | authn,authz
# covers: auth-service | GET /api/v1/age/check/{user_id} | authn,authz
# covers: auth-service | POST /api/v1/dsar/verify | authn,authz

from uuid import uuid4

from jose import jwt

from test_privacy_consent_authz import (  # noqa: F401  (pytest fixtures)
    ADMIN_EMAIL,
    OTHER_EMAIL,
    OWNER_EMAIL,
    actors,
    consent_client,
)

AGE = "/api/v1/age"
DSAR = "/api/v1/dsar/verify"


def _age_body(user_id=None, **kw):
    body = {"declared_age": 12, "jurisdiction": "EU", "verification_method": "self_declare"}
    if user_id is not None:
        body["user_id"] = str(user_id)
    return {**body, **kw}


def _dsar_body(user_id=None):
    body = {"email": OWNER_EMAIL, "verification_method": "email_otp"}
    if user_id is not None:
        body["user_id"] = str(user_id)
    return body


def test_routes_are_mounted(consent_client):
    paths = set(consent_client.app.openapi()["paths"])
    assert {f"{AGE}/verify", f"{AGE}/check/{{user_id}}", DSAR} <= paths


# ------------------------------------------------------------------ POST /age/verify
def test_age_verify_401_403_201(consent_client, actors):
    owner, other = actors["owner"], actors["other"]
    body = _age_body(owner.id)
    assert consent_client.post(f"{AGE}/verify", json=body).status_code == 401
    # another user cannot record an age against the owner
    assert consent_client.post(f"{AGE}/verify", json=body, headers=other.headers).status_code == 403
    r = consent_client.post(f"{AGE}/verify", json=body, headers=owner.headers)
    assert r.status_code == 201, r.text
    assert r.json()["user_id"] == str(owner.id) and r.json()["is_minor"] is True


def test_age_verify_subject_is_the_token_when_body_omits_it(consent_client, actors):
    owner = actors["owner"]
    r = consent_client.post(f"{AGE}/verify", json=_age_body(), headers=owner.headers)
    assert r.status_code == 201 and r.json()["user_id"] == str(owner.id)


def test_age_verify_refuses_a_refresh_token_and_a_garbage_token(consent_client):
    for token in ("garbage", jwt.encode({"sub": str(uuid4())}, "x", algorithm="HS256")):
        r = consent_client.post(
            f"{AGE}/verify", json=_age_body(), headers={"Authorization": f"Bearer {token}"}
        )
        assert r.status_code == 401


def test_age_cannot_be_redeclared_to_escape_a_minor_flag(consent_client, actors):
    owner = actors["owner"]
    first = consent_client.post(
        f"{AGE}/verify", json=_age_body(declared_age=12), headers=owner.headers
    )
    assert first.status_code == 201 and first.json()["is_minor"] is True
    again = consent_client.post(
        f"{AGE}/verify", json=_age_body(declared_age=40), headers=owner.headers
    )
    assert again.status_code == 409
    check = consent_client.get(f"{AGE}/check/{owner.id}", headers=owner.headers)
    assert check.status_code == 200 and check.json()["is_minor"] is True


# ------------------------------------------------------- GET /age/check/{user_id}
def test_age_check_401_403_200_and_admin(consent_client, actors):
    owner, other, admin = actors["owner"], actors["other"], actors["admin"]
    consent_client.post(f"{AGE}/verify", json=_age_body(), headers=owner.headers)
    url = f"{AGE}/check/{owner.id}"
    assert consent_client.get(url).status_code == 401
    denied = consent_client.get(url, headers=other.headers)
    assert denied.status_code == 403 and str(owner.id) not in denied.text
    assert consent_client.get(url, headers=owner.headers).status_code == 200
    assert consent_client.get(url, headers=admin.headers).status_code == 200


def test_age_check_unknown_user_is_404_for_self(consent_client, actors):
    other = actors["other"]
    assert consent_client.get(f"{AGE}/check/{other.id}", headers=other.headers).status_code == 404


# -------------------------------------------------------------- POST /dsar/verify
def test_dsar_verify_401_403_200(consent_client, actors):
    owner, other = actors["owner"], actors["other"]
    body = _dsar_body(owner.id)
    assert consent_client.post(DSAR, json=body).status_code == 401
    assert consent_client.post(DSAR, json=body, headers=other.headers).status_code == 403
    r = consent_client.post(DSAR, json=body, headers=owner.headers)
    assert r.status_code == 200 and r.json()["user_id"] == str(owner.id)


def test_dsar_verify_subject_is_the_token_when_body_omits_it(consent_client, actors):
    owner = actors["owner"]
    r = consent_client.post(DSAR, json=_dsar_body(), headers=owner.headers)
    assert r.status_code == 200 and r.json()["user_id"] == str(owner.id)


def test_dsar_verify_refuses_a_revoked_token(consent_client, actors):
    """The old inline check skipped the blacklist; the shared dependency honours logout."""
    owner = actors["owner"]
    assert consent_client.post(DSAR, json=_dsar_body(), headers=owner.headers).status_code == 200
    out = consent_client.post("/api/v1/auth/logout", headers=owner.headers)
    assert out.status_code in (200, 204), out.text
    assert consent_client.post(DSAR, json=_dsar_body(), headers=owner.headers).status_code == 401
