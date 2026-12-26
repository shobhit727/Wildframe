"""Lint must not get weaker without somebody changing this file on purpose."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"

GROUPS = {"E", "F", "B", "ASYNC", "DTZ", "LOG", "C4", "S", "BLE", "G201", "PERF"}
GROUPS |= {"RUF006", "RUF100", "PT", "T20"}
# Codes `ruff check` may ignore everywhere. All but E402 and ASYNC109 stay
# counted by the ratchet.
MAY_IGNORE = {"E402", "ASYNC109", "S101", "B007", "B017", "B905", "PERF102", "PERF401"}
MAY_IGNORE |= {"PERF403", "PT001", "PT003", "PT006", "PT011", "PT012", "PT017", "PT018"}
MAY_IGNORE |= {"PT019", "PT022"}
NEVER = {"D", "CPY", "COM", "ISC001", "EM", "TRY003", "E402", "ASYNC109"}
# Ceilings on the frozen findings. Lower them when findings are fixed.
RUFF_CEILING = 4167
ESLINT_CEILING = 737


def _ruff_table(name: str) -> str:
    text = (REPO / "pyproject.toml").read_text()
    return text.split(f"[{name}]\n", 1)[1].split("\n[", 1)[0]


def _codes(key: str) -> set[str]:
    block = ("\n" + _ruff_table("tool.ruff.lint")).split(f"\n{key} = [", 1)[1].split("\n]", 1)[0]
    lines = [line.split("#", 1)[0] for line in block.splitlines()]
    return set(re.findall(r'"([A-Z]+\d*)"', "\n".join(lines)))


def _ratchet():
    spec = importlib.util.spec_from_file_location(
        "lint_ratchet", REPO / "scripts" / "ci" / "lint_ratchet.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ruff_keeps_its_rule_groups() -> None:
    assert _codes("select") >= GROUPS
    assert _codes("ignore") <= MAY_IGNORE
    assert set(_ratchet().NEVER) <= NEVER


def test_one_ruff_version_everywhere() -> None:
    versions = []
    for workflow in WORKFLOWS.glob("*.yml"):
        text = workflow.read_text()
        versions += re.findall(r"ruff==([\d.]+)", text)
        assert not re.search(r"pip install[^\n]*[\"' ]ruff(?![=\w-])", text), workflow.name
    assert len(versions) >= 2
    assert len(set(versions)) == 1, versions


def test_every_gate_runs_the_ratchet() -> None:
    ci = (WORKFLOWS / "ci-cd.yml").read_text()
    assert "python scripts/ci/lint_ratchet.py\n" in ci
    fast = (REPO / "scripts" / "ci" / "run_fast_checks.sh").read_text()
    assert "scripts/ci/lint_ratchet.py" in fast
    assert "xargs -0 shellcheck\n" in ci
    assert "\n          actionlint\n" in ci


def test_frozen_findings_do_not_grow() -> None:
    ruff = json.loads((REPO / "scripts" / "ci" / "lint_baseline.json").read_text())
    assert sum(n for codes in ruff.values() for n in codes.values()) <= RUFF_CEILING
    eslint = json.loads((REPO / "apps" / "web" / "eslint-suppressions.json").read_text())
    assert sum(r["count"] for rules in eslint.values() for r in rules.values()) <= ESLINT_CEILING


def test_eslint_stays_strict() -> None:
    web = REPO / "apps" / "web"
    scripts = json.loads((web / "package.json").read_text())["scripts"]
    assert "--max-warnings 0" in scripts["lint"]
    config = (web / "eslint.config.mjs").read_text()
    for needed in (
        "strictTypeChecked",
        "jsxA11y.flatConfigs.recommended.rules",
        '"react-hooks/exhaustive-deps": "error"',
        '"@typescript-eslint/no-floating-promises": "error"',
        '"@typescript-eslint/no-misused-promises": "error"',
        '"@typescript-eslint/no-unused-vars": "error"',
        '"no-console": ["error", { allow: ["error", "warn"] }]',
    ):
        assert needed in config, needed
    assert '"off"' not in config
