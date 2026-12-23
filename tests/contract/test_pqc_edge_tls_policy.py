"""TLS endpoints defined in Terraform and Caddy keep post-quantum key exchange.

Hybrid X25519MLKEM768 stops recorded traffic being decrypted later by a quantum
computer. It exists only in TLS 1.3. `terraform validate` accepts any string as
a policy name, so nothing else in CI notices a wrong one.

* CloudFront: every policy offers the hybrid to TLS 1.3 viewers. What can
  regress is the floor, so only the policies without TLS 1.0/1.1 are accepted.
* Load balancer listeners: only the policies with PQ in the name offer it, and
  the default when ``ssl_policy`` is left out does not.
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
