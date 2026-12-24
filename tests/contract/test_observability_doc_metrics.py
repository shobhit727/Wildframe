"""docs/OBSERVABILITY.md must only query metrics that exist."""

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DOC = (REPO / "docs/OBSERVABILITY.md").read_text()
METRICS = (REPO / "packages/sdk/wildframe_observability/metrics.py").read_text()


def test_every_metric_in_the_runbook_is_defined():
    names = set(re.findall(r"\b(http_[a-z_]+?)(?:_bucket)?\b(?=[{\[ )])", DOC))
    assert names
    for n in names:
        assert f'"{n}"' in METRICS, n


def test_runbook_queries_use_production_service_names():
    """Helm sets SERVICE_NAME to the values key, so "Api Gateway" matches nothing there."""
    helm = yaml.safe_load((REPO / "infrastructure/helm/wildframe/values.yaml").read_text())
    names = set(re.findall(r'\bservice="([^"]+)"', DOC))
    assert names
    assert names <= set(helm["services"]), names - set(helm["services"])


def test_runbook_gateway_paths_carry_the_route_prefix():
    """The gateway logs the public path, e.g. /auth/api/v1/..., not the upstream one."""
    paths = re.findall(r'\{service="api-gateway"\}[^\n]*\bpath="([^"]+)"', DOC)
    assert paths
    for path in paths:
        assert re.match(r"/[a-z-]+/api/v1/", path), path
