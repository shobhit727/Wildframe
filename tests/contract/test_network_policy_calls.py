"""Every service-to-service URL in the code is reachable under the chart's policy."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "infrastructure" / "helm" / "wildframe"
VALUES = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
SERVICES = set(VALUES["services"])
URL = re.compile(r"""(?:\b([A-Z_]+_URL)\b[^"'\n]*)?["']http://([a-z-]+):(\d+)""")


def _calls():
    """(caller, target, port) for each URL a service would use in the cluster."""
    calls = set()
    for caller in SERVICES:
        env = VALUES["services"][caller].get("env", {})
        for source in (REPO / "services" / caller / "app").rglob("*.py"):
            for name, host, port in URL.findall(source.read_text(encoding="utf-8")):
                if name in env:
                    host, port = re.match(r"http://([a-z-]+):(\d+)", env[name]).groups()
                if host in SERVICES and host != caller:
                    calls.add((caller, host, int(port)))
    return sorted(calls)


@pytest.fixture(scope="module")
def policies():
    helm = shutil.which("helm")
    if helm is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required to check the network policy")
        pytest.skip("helm is not installed")
    rendered = subprocess.run(
        [helm, "template", "wildframe", str(CHART)], capture_output=True, text=True, check=True
    ).stdout
    return {
        doc["spec"]["podSelector"]["matchLabels"]["app"]: doc["spec"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc["kind"] == "NetworkPolicy" and doc["spec"]["podSelector"]
    }


def _allows(rules, side, app, port):
    return any(
        any(p.get("podSelector", {}).get("matchLabels", {}).get("app") == app for p in r[side])
        and any(p["port"] == port for p in r["ports"])
        for r in rules
        if side in r
    )


def test_calls_are_found_in_the_code():
    found = {(caller, target) for caller, target, _ in _calls()}

    assert ("streaming-service", "content-service") in found
    assert ("admin-service", "content-service") in found


@pytest.mark.parametrize("caller,target,port", _calls())
def test_policy_allows_the_call(policies, caller, target, port):
    pod_port = VALUES["services"][target]["containerPort"]

    assert port == VALUES["service"]["port"], f"{target} is served on {VALUES['service']['port']}"
    assert _allows(policies[caller]["egress"], "to", target, pod_port), "egress closed"
    assert _allows(policies[target]["ingress"], "from", caller, pod_port), "ingress closed"
