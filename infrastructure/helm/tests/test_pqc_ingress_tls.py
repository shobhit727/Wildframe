"""The chart's only entry point is an ALB with post-quantum key exchange.

The AWS Load Balancer Controller defaults to ELBSecurityPolicy-2016-08: no
TLS 1.3, so no hybrid X25519MLKEM768, and TLS 1.0 accepted. Leaving the policy
out is therefore the failure to guard against, as much as naming a bad one.

The accepted names are written out here rather than read from the template, so
an edit that weakens the template's own list turns this test red.
Source, read 2026-12-23:
https://docs.aws.amazon.com/elasticloadbalancing/latest/application/describe-ssl-policies.html
"""

from __future__ import annotations

import json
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
ALB = "alb.ingress.kubernetes.io/"
HYBRID = {
    "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09",
    "ELBSecurityPolicy-TLS13-1-2-PQ-2025-09",
    "ELBSecurityPolicy-TLS13-1-3-PQ-2025-09",
}
SUBNETS = ["10.0.101.0/24", "10.0.102.0/24", "10.0.103.0/24"]


def render(env: str, *sets: str) -> subprocess.CompletedProcess[str]:
    values, namespace = VALUES[env]
    cmd = ["helm", "template", "wildframe", str(CHART), "--namespace", namespace]
    if values:
        cmd += ["-f", str(values)]
    for pair in ("ingress.enabled=true", *sets):
        cmd += ["--set", pair]
    return subprocess.run(cmd, capture_output=True, text=True)


def find(res: subprocess.CompletedProcess[str], kind: str, name: str) -> dict:
    assert res.returncode == 0, res.stderr
    docs = [
        d
        for d in yaml.safe_load_all(res.stdout)
        if d and d["kind"] == kind and d["metadata"]["name"] == name
    ]
    assert len(docs) == 1
    return docs[0]


@pytest.mark.parametrize("env", VALUES)
def test_ingress_is_an_alb_with_a_hybrid_policy_and_https_redirect(env):
    doc = find(render(env), "Ingress", "api-gateway")
    notes = doc["metadata"]["annotations"]
    assert doc["spec"]["ingressClassName"] == "alb"
    assert notes[ALB + "ssl-policy"] in HYBRID
    assert json.loads(notes[ALB + "listen-ports"]) == [{"HTTP": 80}, {"HTTPS": 443}]
    assert notes[ALB + "ssl-redirect"] == "443"
    assert notes[ALB + "target-type"] == "ip"
    assert notes[ALB + "healthcheck-path"] == "/health"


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
def test_other_tls_policies_are_refused(policy):
    res = render("production", f"ingress.alb.sslPolicy={policy}")
    assert res.returncode != 0
    assert "is not an accepted post-quantum hybrid policy" in res.stderr


def test_other_ingress_classes_are_refused():
    res = render("production", "ingress.className=nginx")
    assert res.returncode != 0
    assert "is not supported; use alb" in res.stderr


def test_an_empty_source_list_is_refused():
    res = render("production", "ingress.alb.sourceCidrs=null")
    assert res.returncode != 0
    assert "sourceCidrs is empty" in res.stderr


def test_gateway_admits_only_the_load_balancer_subnets_and_itself():
    policy = find(render("production"), "NetworkPolicy", "api-gateway-netpol")
    assert [rule["from"] for rule in policy["spec"]["ingress"]] == [
        [{"ipBlock": {"cidr": cidr}} for cidr in SUBNETS],
        [{"podSelector": {"matchLabels": {"app": "api-gateway"}}}],
    ]


def test_no_outside_source_is_admitted_while_the_ingress_is_off():
    res = render("default", "ingress.enabled=false")
    policy = find(res, "NetworkPolicy", "api-gateway-netpol")
    assert [rule["from"] for rule in policy["spec"]["ingress"]] == [
        [{"podSelector": {"matchLabels": {"app": "api-gateway"}}}]
    ]


def gateway_env(res: subprocess.CompletedProcess[str], name: str = "api-gateway") -> dict:
    spec = find(res, "Deployment", name)["spec"]["template"]["spec"]
    return {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}


def test_gateway_takes_the_client_address_from_trusted_hops_only():
    env = gateway_env(render("production"))
    assert env["TRUST_PROXY"] == "true"
    assert env["TRUSTED_PROXIES"].split(",") == SUBNETS

    behind_cdn = gateway_env(
        render("production", "ingress.alb.trustedProxyCidrs={198.51.100.0/24}")
    )
    assert behind_cdn["TRUSTED_PROXIES"].split(",") == [*SUBNETS, "198.51.100.0/24"]

    assert "TRUST_PROXY" not in gateway_env(render("production"), "user-service")
    assert "TRUST_PROXY" not in gateway_env(render("default", "ingress.enabled=false"))


def test_gateway_drains_before_it_stops():
    pod = find(render("production"), "Deployment", "api-gateway")["spec"]["template"]["spec"]
    pause = pod["containers"][0]["lifecycle"]["preStop"]["sleep"]["seconds"]
    assert 0 < pause < pod["terminationGracePeriodSeconds"]
