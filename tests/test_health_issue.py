"""The health-gate issue script, as main-health and the E2E workflow call it (DRY_RUN, fake ``gh``)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "main_health_issue.py"


@pytest.mark.parametrize(
    "overrides,label,name",
    [
        ({}, "main-red", "main-health"),
        (
            {"HEALTH_NAME": "E2E (real stack)", "HEALTH_LABEL": "e2e-red"},
            "e2e-red",
            "E2E (real stack)",
        ),
    ],
)
def test_red_run_opens_the_gates_own_issue(tmp_path, overrides, label, name):
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\necho "$@" >>"$0.calls"\necho "[]"\n')
    gh.chmod(0o755)
    (tmp_path / "log").write_text("see artifacts\n")
    (tmp_path / "failed").write_text("E2E catalog (advisory)\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("HEALTH_")}
    env.update(GITHUB_REPOSITORY="o/r", GITHUB_SHA="a" * 40, GH=str(gh), DRY_RUN="1", **overrides)
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "red", str(tmp_path / "log"), str(tmp_path / "failed")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "DRY_RUN POST repos/o/r/issues\n" in out
    assert f'"{label}"' in out and f"main is red: {name} gate failed" in out
    assert "E2E catalog (advisory)" in out
    # it looked for its OWN open issue, so one gate never edits or closes the other's
    assert f"issues?labels={label}&state=open" in Path(f"{gh}.calls").read_text()
