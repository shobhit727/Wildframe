"""The gateway reaches the privacy routers that user-service and auth-service now mount.

The gateway has no per-route table: the first path segment picks the service and the rest is
forwarded verbatim, so /users/api/v1/... and /auth/api/v1/... reach the new routes with no
extra routing. This pins that, so a future per-path allowlist cannot silently drop them.
"""

import pytest

from app.middleware import ServiceRegistry

USER = "http://user-service:8000"
AUTH = "http://auth-service:8000"


@pytest.mark.parametrize(
    ("path", "url", "upstream"),
    [
        ("/users/api/v1/child-accounts", USER, "/api/v1/child-accounts"),
        ("/users/api/v1/child-accounts/abc", USER, "/api/v1/child-accounts/abc"),
        ("/users/api/v1/child-accounts/abc/verify", USER, "/api/v1/child-accounts/abc/verify"),
        ("/users/api/v1/dsar", USER, "/api/v1/dsar"),
        ("/users/api/v1/dsar/abc", USER, "/api/v1/dsar/abc"),
        ("/users/api/v1/privacy/consent", USER, "/api/v1/privacy/consent"),
        ("/users/api/v1/privacy/preferences", USER, "/api/v1/privacy/preferences"),
        ("/auth/api/v1/age/verify", AUTH, "/api/v1/age/verify"),
        ("/auth/api/v1/age/check/abc", AUTH, "/api/v1/age/check/abc"),
        ("/auth/api/v1/dsar/verify", AUTH, "/api/v1/dsar/verify"),
    ],
)
def test_privacy_paths_route_to_the_owning_service(path, url, upstream):
    assert ServiceRegistry.route_request(path) == (url, upstream)
