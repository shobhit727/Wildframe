"""Lint must not get weaker without somebody changing this file on purpose."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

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
RUFF_CEILING = 4143
ESLINT_CEILING = 737
_TESTS = [
    "S101",
    "S105",
    "S106",
    "S107",
    "S108",
    "S311",
    "S603",
    "S607",
    "S608",
    "DTZ",
    "ASYNC230",
    "ASYNC240",
    "T20",
    "BLE001",
    "B904",
    "C408",
    "C416",
    "ANN",
    "ARG",
    "D",
    "FBT",
    "INP001",
    "PLC0415",
    "PLR2004",
    "SLF001",
]
# Exactly what pyproject.toml may look away from, and where.
PER_FILE_IGNORES = {
    "**/repositories/**/*.py": ["E712", "E711"],
    "{**/tests/**,**/test_*.py,**/conftest.py}": _TESTS,
    "tests/integration/**": ["S501"],
    "{scripts,.github/scripts,load-tests}/**": ["T20", "S603", "S607"],
    "load-tests/**": ["T20", "S603", "S607", "S311"],
    "services/*/app/core/database.py": ["S101"],
    "services/*/app/core/settings.py": ["S104", "S108"],
    "services/media-pipeline/app/core/{ffmpeg,stages}.py": ["S108"],
    "services/*/app/main.py": ["LOG004"],
}
# Files that switch a rule off for all their lines.
FILE_NOQA = {
    "scripts/readiness/matrix.py": "E501",
    "services/api-gateway/tests/test_regression_survivors.py": "F401 F811",
    "services/auth-service/tests/test_regression_survivors.py": "F401 F811",
    "services/billing-service/tests/test_regression_survivors.py": "F401 F811",
    "services/billing-service/tests/test_stripe_sync.py": "F811",
    "services/billing-service/tests/test_stripe_sync_load.py": "F811",
    "services/streaming-service/tests/test_integration.py": "F811",
    "services/streaming-service/tests/test_regression_survivors.py": "F401 F811",
    "services/streaming-service/tests/test_repositories.py": "F811",
    "services/streaming-service/tests/test_repositories_gaps.py": "F811",
    "services/streaming-service/tests/test_services_gaps.py": "F811",
}
ESLINT_IGNORES = {
    "node_modules/**",
    ".next/**",
    "out/**",
    "dist/**",
    "coverage/**",
    "playwright-report/**",
    "test-results/**",
    "next-env.d.ts",
}


def _ruff() -> dict:
    return tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["ruff"]


def _tracked(*patterns: str) -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *patterns],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    return [REPO / name for name in out.stdout.split("\0") if name]


def _ratchet():
    spec = importlib.util.spec_from_file_location(
        "lint_ratchet", REPO / "scripts" / "ci" / "lint_ratchet.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ruff_keeps_its_rule_groups() -> None:
    assert set(_ruff()["lint"]["select"]) >= GROUPS
    assert set(_ruff()["lint"]["ignore"]) <= MAY_IGNORE
    assert set(_ratchet().NEVER) <= NEVER


def test_ruff_has_no_other_way_to_look_away() -> None:
    ruff = _ruff()
    assert set(ruff) == {"target-version", "line-length", "extend-exclude", "lint"}
    assert ruff["extend-exclude"] == ["*/migrations/*"]
    lint = ruff["lint"]
    assert set(lint) == {"select", "ignore", "external", "flake8-bugbear", "per-file-ignores"}
    assert lint["per-file-ignores"] == PER_FILE_IGNORES


def test_no_nested_ruff_configuration() -> None:
    assert not _tracked("ruff.toml", ".ruff.toml", "*/ruff.toml", "*/.ruff.toml")
    nested = [p for p in _tracked("*/pyproject.toml") if "[tool.ruff" in p.read_text()]
    assert not nested


def test_ruff_is_not_switched_off_for_a_file() -> None:
    blanket = re.compile(r"^\s*#\s*(?:ruff|flake8)\s*:\s*noqa(.*)$", re.MULTILINE | re.IGNORECASE)
    found = {
        p.relative_to(REPO).as_posix(): " ".join(re.findall(r"\b[A-Z]+[0-9]+\b", match[1]))
        for p in _tracked("*.py")
        if (match := blanket.search(p.read_text(encoding="utf-8")))
    }
    assert found == FILE_NOQA


def test_eslint_is_not_switched_off_for_a_file() -> None:
    web = _tracked("apps/web/*.js", "apps/web/*.jsx", "apps/web/*.mjs", "apps/web/*.ts*")
    assert web
    blanket = re.compile(r"/\*\s*eslint(?!-disable-next-line|-disable-line)(-disable|\s)")
    assert not [p.name for p in web if blanket.search(p.read_text())]
    assert [p.name for p in _tracked("*eslint.config.*", "*.eslintrc*")] == ["eslint.config.mjs"]
    config = (REPO / "apps" / "web" / "eslint.config.mjs").read_text()
    ignores = config.split("ignores: [", 1)[1].split("]", 1)[0]
    assert set(re.findall(r'"([^"]+)"', ignores)) == ESLINT_IGNORES
    assert config.count("ignores:") == 1


@pytest.mark.skipif(not shutil.which("ruff"), reason="ruff not installed")
def test_a_reasoned_noqa_is_accepted_for_every_rule() -> None:
    listed = subprocess.run(
        ["ruff", "rule", "--all", "--output-format=json"],
        capture_output=True,
        text=True,
        check=True,
    )
    codes = [
        r["code"] for r in json.loads(listed.stdout) if not r["preview"] and "Stable" in r["status"]
    ]
    source = "".join(f"x = 1  # noqa: {code} - reason\n" for code in codes)
    result = subprocess.run(
        ["ruff", "check", "--output-format=json", "--stdin-filename", "services/probe.py", "-"],
        cwd=REPO,
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    refused = [f["message"] for f in json.loads(result.stdout) if "non-enabled" in f["message"]]
    assert not refused


def _run_ratchet(tmp_path: Path, monkeypatch, found: list[tuple[str, str]], *argv: str):
    module = _ratchet()
    monkeypatch.setattr(module, "REPO", tmp_path)
    monkeypatch.setattr(module, "BASELINE", tmp_path / "baseline.json")
    items = [
        {"filename": str(tmp_path / path), "code": code, "message": "m", "location": {"row": 1}}
        for path, code in found
    ]
    monkeypatch.setattr(module, "findings", lambda: items)
    return module.main(list(argv))


def test_ratchet_fails_a_new_finding_and_will_not_record_it(tmp_path, monkeypatch) -> None:
    old = [("a.py", "S101")]
    assert _run_ratchet(tmp_path, monkeypatch, old, "--update") == 0
    before = (tmp_path / "baseline.json").read_text()
    assert _run_ratchet(tmp_path, monkeypatch, old) == 0
    for new in (old * 2, [*old, ("a.py", "T201")], [("moved.py", "S101")]):
        assert _run_ratchet(tmp_path, monkeypatch, new) == 1
        assert _run_ratchet(tmp_path, monkeypatch, new, "--update") == 1
        assert (tmp_path / "baseline.json").read_text() == before


def test_ratchet_records_a_fix(tmp_path, monkeypatch) -> None:
    assert _run_ratchet(tmp_path, monkeypatch, [("a.py", "S101")] * 2, "--update") == 0
    assert _run_ratchet(tmp_path, monkeypatch, [("a.py", "S101")], "--update") == 0
    assert _run_ratchet(tmp_path, monkeypatch, [("a.py", "S101")] * 2) == 1


def test_ratchet_fails_without_its_baseline(tmp_path, monkeypatch) -> None:
    assert _run_ratchet(tmp_path, monkeypatch, []) == 1


def test_ratchet_counts_so_it_cannot_see_a_swap(tmp_path, monkeypatch) -> None:
    """A known limit: one finding removed and another of the same rule added."""
    assert _run_ratchet(tmp_path, monkeypatch, [("a.py", "S101")], "--update") == 0
    assert _run_ratchet(tmp_path, monkeypatch, [("a.py", "S101")]) == 0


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
