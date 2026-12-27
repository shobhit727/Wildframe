"""Every server keeps an idle connection longer than its client does (#1278).

Otherwise the client reuses a connection the server is closing: sporadic 502.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = sorted((ROOT / "services").glob("*/Dockerfile"))
CHART = ROOT / "infrastructure" / "helm" / "wildframe"


def _keepalive(dockerfile: Path) -> int:
    command = dockerfile.read_text().split('CMD ["gunicorn"')[-1]
    found = re.search(r'"--keep-alive",\s*"(\d+)"', command)
    assert found, f"{dockerfile.parent.name}: gunicorn closes idle connections after 2 s"
    return int(found.group(1))


def test_services_outlast_every_internal_client():
    client = httpx.Limits().keepalive_expiry
    assert len(DOCKERFILES) == 15
    for dockerfile in DOCKERFILES:
        assert _keepalive(dockerfile) >= 2 * client, dockerfile.parent.name


def test_no_client_keeps_idle_connections_longer_than_the_default():
    for path in (ROOT / "services").glob("*/app/**/*.py"):
        assert "keepalive_expiry" not in path.read_text(), path


def test_gateway_outlasts_the_load_balancer():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    idle = values["ingress"]["idleTimeoutSeconds"]
    assert _keepalive(ROOT / "services" / "api-gateway" / "Dockerfile") > idle
    assert "idle_timeout.timeout_seconds={{ .Values.ingress.idleTimeoutSeconds }}" in (
        CHART / "templates" / "ingress.yaml"
    ).read_text()
