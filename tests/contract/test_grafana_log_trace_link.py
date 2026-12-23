"""Grafana can jump from a Loki log line to its trace and back (#1299)."""

import json
import re
from pathlib import Path

import yaml

DS = Path(__file__).resolve().parents[2] / "infrastructure/grafana/provisioning/datasources"


def _datasources() -> dict[str, dict]:
    out = {}
    for f in DS.glob("*.y*ml"):
        for d in yaml.safe_load(f.read_text())["datasources"]:
            out[d["name"]] = d
    return out


def test_loki_derived_field_points_at_the_trace_datasource():
    ds = _datasources()
    field = ds["Loki"]["jsonData"]["derivedFields"][0]
    assert field["datasourceUid"] == ds["Jaeger"]["uid"]
    assert ds["Jaeger"]["type"] == "jaeger"


def test_derived_field_regex_matches_the_documented_log_line_shape():
    """Matches the SDK's json.dumps output (`"trace_id": "<32 hex>"`); the SDK test
    test_log_inside_a_span_carries_its_trace_and_span_ids pins that the formatter emits it."""
    field = _datasources()["Loki"]["jsonData"]["derivedFields"][0]
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    line = json.dumps(
        {"level": "INFO", "message": "m", "trace_id": trace_id, "span_id": "b7ad6b7169203331"}
    )
    m = re.search(field["matcherRegex"], line)
    assert m and m.group(1) == trace_id
    assert not re.search(field["matcherRegex"], json.dumps({"trace_id": ""}))


def test_every_datasource_uid_is_unique():
    uids = [d["uid"] for d in _datasources().values()]
    assert len(uids) == len(set(uids)) == 3


def test_trace_to_logs_query_does_not_depend_on_service_names():
    """Span service.name ("Billing") differs from Loki's `service` label
    ("billing-service"), so the query selects on the trace id alone."""
    cfg = _datasources()["Jaeger"]["jsonData"]["tracesToLogsV2"]
    query = cfg["query"].replace("$$", "$")  # Grafana provisioning escape
    assert cfg["datasourceUid"] == _datasources()["Loki"]["uid"]
    assert "__span.tags" not in query
    assert query == '{service=~".+"} | json | trace_id="${__span.traceId}"'


def test_every_referenced_datasource_uid_is_provisioned():
    """A dashboard or alert pointing at an unknown uid shows "datasource not found"."""

    def refs(node):
        if isinstance(node, dict):
            if isinstance(node.get("datasourceUid"), str):
                yield node["datasourceUid"]
            ds = node.get("datasource")
            if isinstance(ds, dict) and "uid" in ds:
                yield ds["uid"]
            elif isinstance(ds, str):
                yield ds
            for value in node.values():
                yield from refs(value)
        elif isinstance(node, list):
            for value in node:
                yield from refs(value)

    provisioning = DS.parent
    docs = [json.loads(f.read_text()) for f in provisioning.rglob("*.json")]
    docs += [yaml.safe_load(f.read_text()) for f in provisioning.rglob("*.y*ml")]
    used = set(refs(docs))
    # Grafana's built-in annotation source and its expression engine.
    used -= {"-- Grafana --", "__expr__"}
    assert used
    known = {d["uid"] for d in _datasources().values()}
    assert used <= known, used - known
