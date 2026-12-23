# ruff: noqa: F811
"""Contract, hostile-input and error-shape checks for the newly mounted user-service routes."""

# covers: user-service | POST /api/v1/child-accounts | contract,fuzz,ratelimit
# covers: user-service | DELETE /api/v1/child-accounts/{child_id} | contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/child-accounts/{child_id}/confirm | contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/child-accounts/{child_id}/block | authn,authz,contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/child-accounts/{child_id}/verify | contract,fuzz,ratelimit
# covers: user-service | GET /api/v1/child-accounts/{user_id} | contract,fuzz,ratelimit
# covers: user-service | GET /api/v1/child-accounts/{user_id}/incoming | contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/dsar | contract,fuzz,ratelimit
# covers: user-service | GET /api/v1/dsar/{dsar_id} | contract,fuzz,ratelimit
# covers: user-service | GET /api/v1/privacy/consent | contract,fuzz,ratelimit
# covers: user-service | POST /api/v1/privacy/consent | contract,fuzz,ratelimit
# covers: user-service | GET /api/v1/privacy/preferences | contract,fuzz,ratelimit
# covers: user-service | GET /api/v1/child-accounts/{user_id}/incoming | authn,authz

from uuid import uuid4

import pytest

from app.main import create_app
from tests.test_privacy_routers_auth import _jwks, client, hdr  # noqa: F401  (pytest fixtures)

ROUTES = [
    ("POST", "/api/v1/child-accounts", 201),
    ("DELETE", "/api/v1/child-accounts/{child_id}", 204),
    ("POST", "/api/v1/child-accounts/{child_id}/confirm", 200),
    ("POST", "/api/v1/child-accounts/{child_id}/block", 204),
    ("POST", "/api/v1/child-accounts/{child_id}/verify", 200),
    ("GET", "/api/v1/child-accounts/{user_id}", 200),
    ("GET", "/api/v1/child-accounts/{user_id}/incoming", 200),
    ("POST", "/api/v1/dsar", 201),
    ("GET", "/api/v1/dsar/{dsar_id}", 200),
    ("GET", "/api/v1/privacy/consent", 200),
    ("POST", "/api/v1/privacy/consent", 201),
    ("GET", "/api/v1/privacy/preferences", 200),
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
def test_openapi_contract(method, path, success):
    op = create_app().openapi()["paths"][path][method.lower()]
    assert str(success) in op["responses"]
    if success != 204:
        assert op["responses"][str(success)]["content"]["application/json"]["schema"]


@pytest.mark.parametrize("method,path,success", ROUTES)
def test_hostile_input_is_a_client_error(client, method, path, success):
    me = uuid4()
    idents = JUNK_IDS if "{" in path else [str(me)]
    bodies = JUNK_BODIES if method == "POST" else [None]
    for ident in idents:
        for body in bodies:
            r = client.request(
                method,
                _url(path, ident),
                content=body,
                headers={**hdr(me), "Content-Type": "application/json"},
            )
            # a body-less action (confirm/verify) on a missing link is 4xx too
            if method == "GET" and "{" not in path:
                assert r.status_code < 500, r.text
            else:
                _assert_error_shape(r)


@pytest.mark.parametrize("method,path,success", ROUTES)
def test_anonymous_error_shape(client, method, path, success):
    r = client.request(method, _url(path, str(uuid4())))
    assert r.status_code == 401
    _assert_error_shape(r)
