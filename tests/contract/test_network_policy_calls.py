"""Every service-to-service URL in the code is reachable under the chart's policy."""

import ast
import os
import re
import shutil
import subprocess
import sys
from ipaddress import ip_address, ip_network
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


# What each library that can leave the pod needs: an internet port, or a data
# store. A service importing anything not listed here fails until it is.
OUTSIDE = {
    "aiokafka": "kafka",
    "wildframe_events": "kafka",
    "redis": "redis",
    "sqlalchemy": "postgres",
    "elasticsearch": "elasticsearch",
    "stripe": 443,
    "boto3": 443,
    "smtplib": 587,
}
# No outside connection of their own (httpx calls are the URLs checked above;
# clamd and socket are used locally).
LOCAL = set(
    "app bcrypt clamd cryptography fastapi httpx jwt prometheus_client pydantic pydantic_settings "
    "pyotp pythonjsonlogger socket starlette uvicorn wildframe_auth wildframe_compliance "
    "wildframe_observability".split()
)
NETWORK_STDLIB = {"ftplib", "http.client", "smtplib", "socket", "urllib.request"}
STORE_PORTS = {"kafka": 9092, "redis": 6379, "postgres": 5432, "elasticsearch": 9200}
HOSTED = re.compile(r"""["']https://([a-z0-9.-]+\.(?:com|io|net|org))[/"']""")
OWN_HOSTS = ("wildframe.com", "example.com")


def _imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module


def _needs(service):
    """(destinations needing a rule, unclassified imports) from the service's code."""
    needs, unknown = set(), set()
    for path in (REPO / "services" / service / "app").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for name in _imports(source):
            top = name if name in NETWORK_STDLIB else name.split(".")[0]
            if top in OUTSIDE:
                needs.add(OUTSIDE[top])
            elif top not in LOCAL and (
                top in NETWORK_STDLIB or top.split(".")[0] not in sys.stdlib_module_names
            ):
                unknown.add(top)
        if any(not host.endswith(OWN_HOSTS) for host in HOSTED.findall(source)):
            needs.add(443)
    return needs, unknown


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_every_network_library_is_classified(service):
    assert _needs(service)[1] == set()


@pytest.mark.parametrize(
    "service,need",
    [(s, n) for s in sorted(SERVICES) for n in sorted(_needs(s)[0], key=str)],
)
def test_policy_allows_the_outside_call(policies, service, need):
    egress = policies[service]["egress"]
    if isinstance(need, int):
        assert any(_is_internet(rule) and need in _ports(rule) for rule in egress)
    else:
        assert any(
            STORE_PORTS[need] in _ports(rule)
            and any(p.get("podSelector", {}).get("matchLabels") == {"app": need} for p in rule["to"])
            for rule in egress
        )


def _ports(rule):
    return {p["port"] for p in rule.get("ports", [])}


def _is_internet(rule):
    return any(p.get("ipBlock", {}).get("cidr") == "0.0.0.0/0" for p in rule.get("to", []))


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_internet_only_where_the_code_needs_it(policies, service):
    rules = policies[service]["egress"]

    # A rule with no destination would allow everywhere.
    assert all(rule.get("to") for rule in rules)
    opened = set().union(*(_ports(r) for r in rules if _is_internet(r)))
    assert opened == {n for n in _needs(service)[0] if isinstance(n, int)}


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_internet_rules_exclude_private_and_metadata_addresses(policies, service):
    for rule in filter(_is_internet, policies[service]["egress"]):
        excluded = [ip_network(c) for c in rule["to"][0]["ipBlock"]["except"]]
        for address in ("10.0.0.1", "172.16.0.1", "192.168.0.1", "169.254.169.254"):
            assert any(ip_address(address) in net for net in excluded), address


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_prometheus_can_scrape(policies, service):
    port = VALUES["services"][service]["containerPort"]

    assert any(
        port in _ports(rule)
        and any(
            p.get("namespaceSelector", {}).get("matchLabels")
            == {"kubernetes.io/metadata.name": "monitoring"}
            for p in rule["from"]
        )
        for rule in policies[service]["ingress"]
    )
