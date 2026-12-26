"""Production settings refuse to start when unknown countries are allowed.

Local development and tests set ALLOW_UNKNOWN_COUNTRY. A deployment that did
would serve visitors the country gate knows nothing about.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

GATEWAY = Path(__file__).resolve().parents[2] / "services/api-gateway"


def _load_settings(environment: str) -> subprocess.CompletedProcess:
    sdk = GATEWAY.parents[1] / "packages/sdk/wildframe_compliance"
    return subprocess.run(
        [sys.executable, "-c", "from app.core.settings import settings"],
        cwd=GATEWAY,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": os.pathsep.join((str(GATEWAY), str(sdk))),
            "ENVIRONMENT": environment,
            "REDIS_URL": "redis://redis.internal:6379",
            "ALLOW_UNKNOWN_COUNTRY": "true",
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_a_deployment_refuses_to_start(environment):
    result = _load_settings(environment)
    assert result.returncode != 0
    assert "ALLOW_UNKNOWN_COUNTRY is for local development and tests" in result.stderr


def test_local_development_may_allow_it():
    result = _load_settings("development")
    assert result.returncode == 0, result.stderr


def test_no_deployment_values_set_it():
    for path in (GATEWAY.parents[1] / "infrastructure").rglob("*.y*ml"):
        assert "ALLOW_UNKNOWN_COUNTRY" not in path.read_text(), path
