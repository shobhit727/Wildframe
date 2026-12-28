"""Every server keeps an idle connection longer than its client does (#1278).

Otherwise the client reuses a connection the server is closing: sporadic 502.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = sorted((ROOT / "services").glob("*/Dockerfile"))
CHART = ROOT / "infrastructure" / "helm" / "wildframe"
# httpx.Limits().keepalive_expiry, which this job does not install.
HTTPX_KEEPALIVE_SECONDS = 5


def _keepalive(dockerfile: Path) -> int:
    command = dockerfile.read_text().split('CMD ["gunicorn"')[-1]
    found = re.search(r'"--keep-alive",\s*"(\d+)"', command) or re.search(
        r'ENV GUNICORN_CMD_ARGS="--keep-alive (\d+)"', dockerfile.read_text()
    )
    assert found, f"{dockerfile.parent.name}: gunicorn closes idle connections after 2 s"
    return int(found.group(1))


def test_services_outlast_every_internal_client():
    assert len(DOCKERFILES) == 15
    for dockerfile in DOCKERFILES:
        assert _keepalive(dockerfile) >= 2 * HTTPX_KEEPALIVE_SECONDS, dockerfile.parent.name


def test_no_client_keeps_idle_connections_longer_than_the_default():
    for path in (ROOT / "services").glob("*/app/**/*.py"):
        assert "keepalive_expiry" not in path.read_text(), path


def test_gateway_outlasts_whatever_stands_in_front():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    idle = values["ingress"]["idleTimeoutSeconds"]
    assert _keepalive(ROOT / "services" / "api-gateway" / "Dockerfile") > idle
    # A command-line flag would beat the chart's value.
    command = (ROOT / "services" / "api-gateway" / "Dockerfile").read_text().split("CMD [")[-1]
    assert "--keep-alive" not in command
    assert (
        '"--keep-alive {{ add $.Values.ingress.idleTimeoutSeconds 15 }}"'
        in (CHART / "templates" / "deployment.yaml").read_text()
    )
