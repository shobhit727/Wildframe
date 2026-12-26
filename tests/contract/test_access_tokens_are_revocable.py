"""Every service verifies access tokens through the shared, revocation-aware path."""

# covers-invariant: logout-ends-access

from pathlib import Path

import pytest

SERVICES = sorted(p for p in (Path(__file__).parents[2] / "services").iterdir() if p.is_dir())
#: auth-service signs tokens and checks its own blacklist table.
ISSUER = "auth-service"


def _sources(service):
    return "\n".join(p.read_text() for p in (service / "app").rglob("*.py"))


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.name)
def test_access_tokens_go_through_the_revocation_check(service):
    source = _sources(service)
    if service.name == ISSUER:
        assert "is_blacklisted" in source
        assert "revoke_token(" in source
        return
    assert "jwt.decode(" not in source, "decodes tokens without the shared verifier"
    assert "verify_token_with_jwks" in source or "ensure_not_revoked" in source


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.name)
def test_service_ships_the_redis_client_the_check_needs(service):
    pyproject = (service / "pyproject.toml").read_text()
    if "wildframe-auth" in pyproject:
        assert any(line.startswith("redis") for line in pyproject.splitlines()), pyproject
