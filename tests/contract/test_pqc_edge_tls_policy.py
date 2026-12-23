"""TLS endpoints defined in Terraform and Caddy keep post-quantum key exchange.

Hybrid X25519MLKEM768 stops recorded traffic being decrypted later by a quantum
computer. It exists only in TLS 1.3. `terraform validate` accepts any string as
a policy name, so nothing else in CI notices a wrong one.

* CloudFront: every policy offers the hybrid to TLS 1.3 viewers. What can
  regress is the floor, so only the policies without TLS 1.0/1.1 are accepted.
* Load balancer listeners: only the policies with PQ in the name offer it, and
  the default when ``ssl_policy`` is left out does not.
* The API load balancer: the AWS Load Balancer Controller creates it, so its
  policy is the default of ``alb_ssl_policy``, handed over in IngressClassParams
  (which override Ingress annotations).
* Caddy (development): offers it unless a ``curves`` line leaves it out.

Sources, read 2026-12-23:
https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/secure-connections-supported-viewer-protocols-ciphers.html
https://docs.aws.amazon.com/elasticloadbalancing/latest/application/describe-ssl-policies.html
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import hcl2
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TERRAFORM = ROOT / "infrastructure" / "terraform"
CADDYFILE = ROOT / "infrastructure" / "caddy" / "Caddyfile"

CLOUDFRONT = {"TLSv1.2_2021", "TLSv1.2_2025", "TLSv1.3_2025"}
LOAD_BALANCER = {
    "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09",
    "ELBSecurityPolicy-TLS13-1-2-PQ-2025-09",
    "ELBSecurityPolicy-TLS13-1-3-PQ-2025-09",
}


def _q(value):
    """python-hcl2 8 keeps the quotes around strings and labels; 7 does not."""
    return value.strip('"') if isinstance(value, str) else value


def _resources(source: str, *types: str):
    for block in hcl2.load(io.StringIO(source)).get("resource", []):
        for kind, named in block.items():
            if _q(kind) in types:
                for name, body in named.items():
                    if not name.startswith("__"):
                        yield f"{_q(kind)}.{_q(name)}", body


def policy_errors(source: str) -> list[str]:
    errors = []
    for name, body in _resources(source, "aws_cloudfront_distribution"):
        for cert in body.get("viewer_certificate", [{}]):
            policy = _q(cert.get("minimum_protocol_version"))
            if policy not in CLOUDFRONT:
                errors.append(f"{name}: {policy}")
    for name, body in _resources(source, "aws_lb_listener", "aws_alb_listener"):
        if _q(body.get("protocol")) in ("HTTPS", "TLS"):
            policy = _q(body.get("ssl_policy"))
            if policy not in LOAD_BALANCER:
                errors.append(f"{name}: {policy}")
    return errors


def caddy_errors(source: str) -> list[str]:
    return [
        line.strip()
        for line in source.splitlines()
        if re.match(r"\s*curves\s", line) and "x25519mlkem768" not in line
    ]


def test_terraform_tls_policies():
    sources = {f: f.read_text() for f in sorted(TERRAFORM.rglob("*.tf"))}
    # The distribution must be found, or an empty result would prove nothing.
    assert any(True for s in sources.values() for _ in _resources(s, "aws_cloudfront_distribution"))
    assert {f.name: e for f, s in sources.items() if (e := policy_errors(s))} == {}


def _variable(name: str) -> dict:
    for block in hcl2.load(io.StringIO((TERRAFORM / "variables.tf").read_text()))["variable"]:
        for key, body in block.items():
            if _q(key) == name:
                return body
    raise AssertionError(f"variable {name} not found")


def _controller_source() -> str:
    source = (TERRAFORM / "alb.tf").read_text()
    return source.split('resource "helm_release" "alb_controller"')[1].split("\n}\n")[0]


def test_alb_policy_variable_is_hybrid_and_accepts_nothing_else():
    assert _q(_variable("alb_ssl_policy")["default"]) in LOAD_BALANCER
    source = (TERRAFORM / "variables.tf").read_text()
    block = source.split('variable "alb_ssl_policy"')[1].split("\n}\n")[0]
    accepted = block.split("contains([")[1].split("]")[0]
    assert set(re.findall(r'"([^"]+)"', accepted)) == LOAD_BALANCER


def test_controller_enforces_the_security_settings():
    source = _controller_source()
    settings = dict(re.findall(r"^\s+(\w+)\s+= (.+)$", source, re.M))
    assert settings["sslPolicy"] == "var.alb_ssl_policy"
    assert settings["sslRedirectPort"] == '"443"'
    assert settings["wafv2AclArn"] == "aws_wafv2_web_acl.api.arn"
    attributes = dict(re.findall(r'\{ key = "([^"]+)", value = (.+) \}', source))
    assert attributes["access_logs.s3.enabled"] == '"true"'
    assert attributes["connection_logs.s3.enabled"] == '"true"'
    assert attributes["deletion_protection.enabled"] == 'tostring(var.environment != "development")'
    assert attributes["routing.http.xff_header_processing.mode"] == '"append"'


def test_gateway_keeps_connections_open_longer_than_the_load_balancer():
    """Otherwise the ALB reuses a connection gunicorn is closing and returns 502."""
    idle = re.search(r'idle_timeout\.timeout_seconds", value = "(\d+)"', _controller_source())
    dockerfile = (ROOT / "services" / "api-gateway" / "Dockerfile").read_text()
    keep_alive = re.search(r'"--keep-alive", "(\d+)"', dockerfile)
    assert idle and keep_alive
    assert int(keep_alive[1]) > int(idle[1])


def test_chart_and_terraform_agree_on_hosts_and_subnets():
    helm = ROOT / "infrastructure" / "helm"
    chart = yaml.safe_load((helm / "wildframe" / "values.yaml").read_text())
    subnets = [_q(c) for c in _variable("public_subnet_cidrs")["default"]]
    assert chart["ingress"]["alb"]["sourceCidrs"] == subnets
    domain = _q(_variable("domain_name")["default"])
    for env, label in (("production", "app"), ("staging", "staging")):
        values = yaml.safe_load((helm / f"values-{env}.yaml").read_text())
        assert values["ingress"]["host"] == f"{label}.{domain}"


def test_dev_caddy_keeps_hybrid_key_exchange():
    source = CADDYFILE.read_text()
    assert "tls " in source
    assert caddy_errors(source) == []


def _cloudfront(policy: str) -> str:
    return (
        'resource "aws_cloudfront_distribution" "x" {\n  viewer_certificate {\n'
        f'    minimum_protocol_version = "{policy}"\n  }}\n}}\n'
    )


def _listener(extra: str) -> str:
    return f'resource "aws_lb_listener" "x" {{\n  protocol = "HTTPS"\n  {extra}\n}}\n'


@pytest.mark.parametrize(
    ("source", "bad"),
    [
        (_cloudfront("TLSv1"), True),
        (_cloudfront("TLSv1.1_2016"), True),
        (_cloudfront("TLSv1.2_2021"), False),
        (_listener(""), True),
        (_listener('ssl_policy = "ELBSecurityPolicy-TLS13-1-2-Res-2021-06"'), True),
        (_listener('ssl_policy = "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09"'), False),
    ],
)
def test_the_terraform_check_itself(source, bad):
    assert bool(policy_errors(source)) is bad


def test_the_caddy_check_itself():
    assert caddy_errors("tls a b {\n\tcurves x25519 secp256r1\n}") == ["curves x25519 secp256r1"]
    assert caddy_errors("tls a b {\n\tcurves x25519mlkem768 x25519\n}") == []
