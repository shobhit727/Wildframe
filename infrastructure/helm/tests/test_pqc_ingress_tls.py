"""The chart cannot render a load balancer without post-quantum key exchange.

The AWS Load Balancer Controller defaults to ELBSecurityPolicy-2016-08: no
TLS 1.3, so no hybrid X25519MLKEM768, and TLS 1.0 accepted. Leaving the policy
out is therefore the failure to guard against, as much as naming a bad one.

The accepted names are written out here rather than read from the template, so
an edit that weakens the template's own list turns this test red.
Source, read 2026-12-23:
https://docs.aws.amazon.com/elasticloadbalancing/latest/application/describe-ssl-policies.html
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

HELM = Path(__file__).resolve().parents[1]
CHART = HELM / "wildframe"
VALUES = {
    "default": (None, "wildframe"),
    "staging": (HELM / "values-staging.yaml", "wildframe-staging"),
    "production": (HELM / "values-production.yaml", "wildframe-production"),
}
POLICY = "alb.ingress.kubernetes.io/ssl-policy"
HYBRID = {
    "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09",
    "ELBSecurityPolicy-TLS13-1-2-PQ-2025-09",
    "ELBSecurityPolicy-TLS13-1-3-PQ-2025-09",
}
CERT = "arn:aws:acm:us-east-1:111122223333:certificate/example"


def render(env: str, **sets: str) -> subprocess.CompletedProcess[str]:
    values, namespace = VALUES[env]
    cmd = ["helm", "template", "wildframe", str(CHART), "--namespace", namespace]
    if values:
        cmd += ["-f", str(values)]
    for key, value in {"ingress.enabled": "true", **sets}.items():
        cmd += [
            "--set" if value in ("true", "false") else "--set-string",
            f"{key}={value}",
        ]
    return subprocess.run(cmd, capture_output=True, text=True)


def ingress(res: subprocess.CompletedProcess[str]) -> dict:
    assert res.returncode == 0, res.stderr
    docs = [d for d in yaml.safe_load_all(res.stdout) if d and d["kind"] == "Ingress"]
    assert len(docs) == 1
    return docs[0]


def alb(env: str, **sets: str) -> subprocess.CompletedProcess[str]:
    base = {"ingress.className": "alb", "ingress.alb.certificateArn": CERT}
    return render(env, **{**base, **sets})


@pytest.mark.parametrize("env", VALUES)
def test_alb_listener_is_https_only_with_a_hybrid_policy(env):
    notes = ingress(alb(env))["metadata"]["annotations"]
    assert notes[POLICY] in HYBRID
    assert notes["alb.ingress.kubernetes.io/listen-ports"] == '[{"HTTPS":443}]'
    assert notes["alb.ingress.kubernetes.io/certificate-arn"] == CERT


@pytest.mark.parametrize(
    "policy",
    [
        "",
        "ELBSecurityPolicy-2016-08",
        "ELBSecurityPolicy-TLS13-1-2-Res-2021-06",
        "ELBSecurityPolicy-TLS13-1-3-2021-06",
        # Hybrid, but these also accept TLS 1.0 or key exchange without
        # forward secrecy.
        "ELBSecurityPolicy-TLS13-1-0-PQ-2025-09",
        "ELBSecurityPolicy-TLS13-1-2-Ext2-PQ-2025-09",
    ],
)
def test_alb_refuses_other_policies(policy):
    res = alb("production", **{"ingress.alb.sslPolicy": policy})
    assert res.returncode != 0
    assert "is not an accepted post-quantum hybrid policy" in res.stderr


def test_alb_refuses_to_render_without_a_certificate():
    res = alb("production", **{"ingress.alb.certificateArn": ""})
    assert res.returncode != 0
    assert "requires ingress.alb.certificateArn" in res.stderr


def test_other_controllers_get_the_tls_secret_and_no_alb_annotations():
    doc = ingress(render("production", **{"ingress.tls.secretName": "edge-tls"}))
    assert doc["spec"]["tls"] == [
        {"hosts": [doc["spec"]["rules"][0]["host"]], "secretName": "edge-tls"}
    ]
    assert "annotations" not in doc["metadata"]
