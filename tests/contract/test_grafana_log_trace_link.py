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


def test_derived_field_regex_matches_a_real_log_line():
    from wildframe_observability.logging import JSONFormatter
    import logging

    from opentelemetry.sdk.trace import TracerProvider

    field = _datasources()["Loki"]["jsonData"]["derivedFields"][0]
    with TracerProvider().get_tracer("t").start_as_current_span("op") as span:
        line = JSONFormatter(service_name="svc").format(
            logging.LogRecord("t", logging.INFO, "f", 1, "m", None, None)
        )
    m = re.search(field["matcherRegex"], line)
    assert m and m.group(1) == format(span.get_span_context().trace_id, "032x")
    json.loads(line)


def test_every_datasource_uid_is_unique():
    uids = [d["uid"] for d in _datasources().values()]
    assert len(uids) == len(set(uids)) == 3
