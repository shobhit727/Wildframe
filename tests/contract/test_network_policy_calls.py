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
URL = re.compile(r"""(?:\b([A-Z_]+_URL)\b[^"'\n]*)?["']http://([a-z-]+)(?::(\d+))?""")


def _calls():
    """(caller, target, port) for each URL a service would use in the cluster."""
    calls = set()
    for caller in SERVICES:
        env = VALUES["services"][caller].get("env", {})
        for source in (REPO / "services" / caller / "app").rglob("*.py"):
            for name, host, port in URL.findall(source.read_text(encoding="utf-8")):
                if name in env:
                    # An https address outside the cluster (the website) is no service.
                    host, port = re.match(r"https?://([a-z.-]+)(?::(\d+))?", env[name]).groups()
                if host in SERVICES and host != caller:
                    calls.add((caller, host, int(port or 80)))
    return sorted(calls)


def _render(*args):
    helm = shutil.which("helm")
    if helm is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required to check the network policy")
        pytest.skip("helm is not installed")
    rendered = subprocess.run(
        [helm, "template", "wildframe", str(CHART), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {
        doc["spec"]["podSelector"]["matchLabels"]["app"]: doc["spec"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc["kind"] == "NetworkPolicy" and doc["spec"]["podSelector"]
    }


@pytest.fixture(scope="module")
def policies():
    return _render()


@pytest.fixture(scope="module")
def production():
    """Production values, with every data store managed outside the cluster."""
    return _render(
        "-f",
        str(CHART.parent / "values-production.yaml"),
        "--namespace",
        "wildframe-production",
        "--set",
        "external.kafka.enabled=true,external.kafka.cidrs={10.0.0.0/16}",
        "--set",
        "external.elasticsearch.enabled=true,external.elasticsearch.cidrs={10.0.0.0/16}",
    )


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
    # SDK packages that connect for the service: the token revocation list and
    # trace export.
    "wildframe_auth": "redis",
    "wildframe_observability": "otlp",
}
# No outside connection of their own (httpx calls are the URLs checked above;
# clamd and socket are used locally).
LOCAL = set(
    "app bcrypt clamd cryptography fastapi httpx jwt opentelemetry prometheus_client pydantic "
    "pydantic_settings pytest pyotp pythonjsonlogger socket starlette uvicorn "
    "wildframe_compliance".split()
)
NETWORK_STDLIB = {"ftplib", "http.client", "smtplib", "socket", "urllib.request"}
STORE_PORTS = {"kafka": 9092, "redis": 6379, "postgres": 5432, "elasticsearch": 9200, "otlp": 4317}
AWS_AGENT = "169.254.170.23/32"
HOSTED = re.compile(r"""["']https://([a-z0-9.-]+\.[a-z]{2,})[/:"']""")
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


INTERNAL = re.compile(r"http://([a-z-]+?)(?:\.wildframe[a-z-]*)?(?::(\d+))?(?:/|$)")


def _values_urls(path):
    """(caller, variable, target, port) for each internal URL set in a values file."""
    services = yaml.safe_load(path.read_text(encoding="utf-8")).get("services", {})
    for caller, spec in services.items():
        for name, value in (spec.get("env") or {}).items():
            for host, port in INTERNAL.findall(str(value)):
                if host in SERVICES:
                    yield caller, name, host, int(port or 80)


VALUES_URLS = sorted(
    {url for path in CHART.parent.rglob("values*.yaml") for url in _values_urls(path)}
)


def test_values_set_internal_urls():
    assert ("moderation-service", "CREATORS_SERVICE_URL", "creators-service", 8000) in VALUES_URLS


@pytest.mark.parametrize("caller,name,target,port", VALUES_URLS)
def test_values_url_has_a_service_port_and_both_rules(policies, caller, name, target, port):
    pod_port = VALUES["services"][target]["containerPort"]

    assert port == VALUES["service"]["port"], f"{name}: nothing listens on {target}:{port}"
    assert _allows(policies[caller]["egress"], "to", target, pod_port), "egress closed"
    assert _allows(policies[target]["ingress"], "from", caller, pod_port), "ingress closed"


@pytest.mark.parametrize(
    "service,need",
    [(s, n) for s in sorted(SERVICES) for n in sorted(_needs(s)[0], key=str) if isinstance(n, int)],
)
def test_policy_allows_the_third_party_call(policies, service, need):
    assert any(_is_internet(r) and need in _ports(r) for r in policies[service]["egress"])


def _stores(service):
    needs = {n for n in _needs(service)[0] if isinstance(n, str)}
    if not VALUES["services"][service].get("db"):
        needs.discard("postgres")
    return needs


def _opened(spec, match):
    """Data stores a policy opens through destinations accepted by ``match``."""
    return {
        store
        for store, port in STORE_PORTS.items()
        for rule in spec["egress"]
        if port in _ports(rule) and any(match(store, to) for to in rule.get("to", []))
    }


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_in_cluster_stores_are_exactly_those_needed(policies, service):
    opened = _opened(
        policies[service],
        lambda store, to: to.get("podSelector", {}).get("matchLabels") == {"app": store},
    )

    # Trace export is only opened when tracing is on; see the production test.
    assert opened == _stores(service) - {"otlp"}


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_production_stores_are_exactly_those_needed(production, service):
    def reaches(store, to):
        if store == "otlp":
            return to.get("podSelector", {}).get("matchLabels") == {"app": "jaeger"}
        return to.get("ipBlock", {}).get("cidr") == "10.0.0.0/16"

    assert _opened(production[service], reaches) == _stores(service)


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_only_aws_clients_reach_the_credential_agent(production, service):
    reaches = any(
        to.get("ipBlock", {}).get("cidr") == AWS_AGENT
        for rule in production[service]["egress"]
        for to in rule["to"]
    )
    source = "".join(
        p.read_text(encoding="utf-8") for p in (REPO / "services" / service / "app").rglob("*.py")
    )

    assert reaches == ("import boto3" in source)


def test_shared_packages_import_nothing_unclassified():
    unknown = set()
    for path in (REPO / "packages" / "sdk").rglob("*.py"):
        if "tests" in path.parts:
            continue
        for name in _imports(path.read_text(encoding="utf-8")):
            top = name if name in NETWORK_STDLIB else name.split(".")[0]
            if top in OUTSIDE or top in LOCAL:
                continue
            if top in NETWORK_STDLIB or top.split(".")[0] not in sys.stdlib_module_names:
                unknown.add(top)

    assert unknown == set()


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


def _expected_calls():
    calls = {(caller, target) for caller, target, _ in _calls()}
    calls |= {(caller, target) for caller, _, target, _ in VALUES_URLS}
    return {(caller, target) for caller, target in calls if caller != "api-gateway"}


def _opened_calls(rendered, direction, side):
    """(caller, target) pairs one side of the policies opens, the gateway aside."""
    pairs = set()
    for service in SERVICES:
        for rule in rendered[service][direction]:
            for peer in rule.get(side, []):
                other = peer.get("podSelector", {}).get("matchLabels", {}).get("app")
                if other in SERVICES:
                    pair = (service, other) if direction == "egress" else (other, service)
                    pairs.add(pair)
    return {(caller, target) for caller, target in pairs if caller != "api-gateway"}


@pytest.mark.parametrize("direction,side", [("egress", "to"), ("ingress", "from")])
def test_no_service_rule_goes_unused(policies, production, direction, side):
    for rendered in (policies, production):
        assert _opened_calls(rendered, direction, side) == _expected_calls()


# Rewrites the URL of a request already made, for trace spans.
FORMATS_A_URL = {"packages/sdk/wildframe_observability/httpx_tracing.py"}


def _strings_and_calls(source):
    """Code strings (docstrings aside) and the names of functions called."""
    tree = ast.parse(source)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            yield "fstring", "".join(
                str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                yield "string", node.value
        elif isinstance(node, ast.Call):
            yield "call", getattr(node.func, "attr", getattr(node.func, "id", ""))


def _hidden_calls(path, caller, targets):
    """Ways a source file could reach a service that the URL scan cannot see."""
    for kind, text in _strings_and_calls(path.read_text(encoding="utf-8")):
        if kind == "call":
            if text in ("open_connection", "create_connection"):
                yield f"raw connection: {text}"
        elif kind == "fstring" and "://{}" in text:
            yield f"URL with a computed host: {text}"
        elif not any(c.isspace() for c in text):
            for service in SERVICES - targets - {caller}:
                if re.search(rf"(?<![\w-]){service}(?![\w-])", text):
                    yield f"names {service} outside a URL the scan reads: {text}"


@pytest.mark.parametrize("service", sorted(SERVICES - {"api-gateway"}))
def test_no_call_is_built_out_of_sight(service):
    targets = {target for caller, target in _expected_calls() if caller == service}
    found = [
        problem
        for path in (REPO / "services" / service / "app").rglob("*.py")
        for problem in _hidden_calls(path, service, targets)
    ]

    assert found == []


def test_shared_packages_call_no_service():
    """The URL scan reads services only; the SDK must be handed its URLs.

    Service names on their own are identifiers there (event producers), so only
    URLs and raw connections count.
    """
    found = [
        problem
        for path in (REPO / "packages" / "sdk").rglob("*.py")
        if "tests" not in path.parts and path.relative_to(REPO).as_posix() not in FORMATS_A_URL
        for problem in _hidden_calls(path, "", set())
        if not problem.startswith("names ")
    ]
    found += [
        f"{path.name}: {host}"
        for path in (REPO / "packages" / "sdk").rglob("*.py")
        if "tests" not in path.parts
        for _, host, _ in URL.findall(path.read_text(encoding="utf-8"))
        if host in SERVICES
    ]

    assert found == []


@pytest.mark.parametrize(
    "hidden",
    [
        'url = f"http://{host}:8000/x"',
        'url = "http://%s:8000" % "billing-service"',
        "asyncio.open_connection(host, 80)",
    ],
)
def test_the_scan_notices_hidden_calls(tmp_path, hidden):
    source = tmp_path / "x.py"
    source.write_text(hidden, encoding="utf-8")

    assert list(_hidden_calls(source, "content-service", set()))


# --------------------------------------------------- enforced data-store rules

PRODUCTION = [
    "-f",
    str(CHART.parent / "values-production.yaml"),
    "--namespace",
    "wildframe-production",
]
STAGING = ["-f", str(CHART.parent / "values-staging.yaml"), "--namespace", "wildframe-staging"]


@pytest.mark.parametrize("values", [PRODUCTION, STAGING], ids=["production", "staging"])
def test_enforced_environments_reach_their_stores_by_range(values):
    rendered = _render(*values)

    for service in SERVICES:
        spec = rendered[service]
        opened = _opened(spec, lambda store, to: to.get("ipBlock", {}).get("cidr") == "10.0.0.0/16")
        assert {"redis"} | ({"postgres"} & _stores(service)) <= opened, service


@pytest.mark.parametrize(
    "setting",
    [
        "external.postgres.enabled=false",
        "external.redis.enabled=false",
        "external.redis.cidrs=null",
        "infra.kafkaBootstrap=b-1.kafka.example.com:9092",
        "external.elasticsearch.enabled=true",
    ],
)
def test_render_fails_when_a_store_would_be_cut_off(setting):
    with pytest.raises(subprocess.CalledProcessError) as failure:
        _render(*STAGING, "--set", setting)

    assert "networkPolicy.enforced" in failure.value.stderr or "requires" in failure.value.stderr


def test_load_balancer_subnets_reach_only_the_gateway(production):
    for service in SERVICES:
        ranges = [p for r in production[service]["ingress"] for p in r["from"] if "ipBlock" in p]
        assert bool(ranges) == (service == "api-gateway"), service
