# ruff: noqa: F811
"""Contract, hostile-input and error-shape checks for the age and DSAR-verify routes."""

# covers: auth-service | POST /api/v1/age/verify | contract,fuzz,ratelimit
# covers: auth-service | GET /api/v1/age/check/{user_id} | contract,fuzz,ratelimit
# covers: auth-service | POST /api/v1/dsar/verify | contract,fuzz,ratelimit

from uuid import uuid4

import pytest

from test_privacy_consent_authz import actors, consent_client  # noqa: F401  (pytest fixtures)

ROUTES = [
    ("POST", "/api/v1/age/verify", 201),
    ("GET", "/api/v1/age/check/{user_id}", 200),
    ("POST", "/api/v1/dsar/verify", 200),
]

JUNK_IDS = ["not-a-uuid", "0", "-1", "%00", "'; DROP TABLE users;--", "a" * 2000]
JUNK_BODIES = [
    b"",
    b"{",
    b"null",
    b"[]",
    b'"x"',
    b"\xff\xfe",
    b'{"child_user_id": 1, "user_id": [], "request_type": {}, "consent_type": null}',
    b'{"user_id": "not-a-uuid", "declared_age": "old", "granted": "maybe", "email": 5}',
]


def _url(path, ident):
    return path.replace("{child_id}", ident).replace("{user_id}", ident).replace("{dsar_id}", ident)


def _assert_error_shape(response):
    """Client errors are structured JSON (``detail``, or ``error`` + ``message``), no stack trace."""
    assert 400 <= response.status_code < 500, (response.status_code, response.text[:200])
    body = response.json()
    assert "detail" in body or {"error", "message"} <= set(body)
    assert "Traceback" not in response.text


@pytest.mark.parametrize("method,path,success", ROUTES)
def test_openapi_contract(consent_client, method, path, success):
    op = consent_client.app.openapi()["paths"][path][method.lower()]
    assert str(success) in op["responses"]
    assert op["responses"][str(success)]["content"]["application/json"]["schema"]


@pytest.mark.parametrize("method,path,success", ROUTES)
def test_hostile_input_is_a_client_error(consent_client, actors, method, path, success):
    owner = actors["owner"]
    idents = JUNK_IDS if "{" in path else [""]
    bodies = JUNK_BODIES if method == "POST" else [None]
    for ident in idents:
        for body in bodies:
            r = consent_client.request(
                method,
                _url(path, ident),
                content=body,
                headers={**owner.headers, "Content-Type": "application/json"},
            )
            _assert_error_shape(r)


@pytest.mark.parametrize("method,path,success", ROUTES)
def test_anonymous_error_shape(consent_client, method, path, success):
    r = consent_client.request(method, _url(path, str(uuid4())))
    assert r.status_code == 401
    _assert_error_shape(r)
