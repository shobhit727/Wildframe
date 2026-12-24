"""Production readiness matrix gate (Delusional Phase 2).

Fails when docs/PRODUCTION_READINESS.md / docs/production_readiness.json are stale
(regenerate: ``python scripts/readiness/matrix.py``) and when the number of empty
cells goes up. The goal is 0 empty cells; the count must never rise.

Ratchet baseline: the committed json is the ceiling (a change that adds a route or
removes a test without regenerating is stale AND raises the count). The baseline is
also read from the merge base with ``origin/main``, or from the previous commit when
HEAD is already on main (``READINESS_BASE_JSON`` overrides both), so a change cannot
lift its own ceiling by regenerating a worse matrix, and is not blamed for cells that
main filled after it forked.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "readiness_matrix", REPO / "scripts/readiness/matrix.py"
)
matrix = importlib.util.module_from_spec(_spec)
sys.modules["readiness_matrix"] = matrix
_spec.loader.exec_module(matrix)  # type: ignore[union-attr]


@pytest.fixture(scope="module")
def regenerated() -> dict:
    return matrix.generate(frozen=True)


def _worse(new: dict, base: dict) -> list[str]:
    out = []
    for col, v in new["summary"].items():
        old = base["summary"].get(col)
        if old is None:
            old = {
                "filled": v["total"],
                "total": v["total"],
            }  # a new column must start with 0 empties
        if v["total"] - v["filled"] > old["total"] - old["filled"]:
            out.append(f"{col}: empty {old['total'] - old['filled']} -> {v['total'] - v['filled']}")
    return out


def test_matrix_files_are_fresh(regenerated: dict) -> None:
    js = json.dumps(regenerated, indent=1, ensure_ascii=False) + "\n"
    assert (
        matrix.JSON_PATH.read_text() == js
    ), "docs/production_readiness.json is stale: run python scripts/readiness/matrix.py"
    assert matrix.MD_PATH.read_text() == matrix.render_md(
        regenerated
    ), "docs/PRODUCTION_READINESS.md is stale: run python scripts/readiness/matrix.py"


def test_empty_cells_never_increase_vs_committed(regenerated: dict) -> None:
    worse = _worse(regenerated, json.loads(matrix.JSON_PATH.read_text()))
    assert not worse, f"empty cells increased vs committed matrix (goal 0, never up): {worse}"


def test_empty_cells_never_increase_vs_main(regenerated: dict) -> None:
    base = os.environ.get("READINESS_BASE_JSON")
    if base:
        text = Path(base).read_text()
    else:

        def git(*a: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True)

        def unavailable(why: str) -> None:
            if os.environ.get("CI"):
                pytest.fail(f"{why}: set fetch-depth: 0 on checkout (ratchet baseline missing)")
            pytest.skip(f"{why} locally; ratchet vs main not checked")

        if git("rev-parse", "--verify", "-q", "origin/main").returncode != 0:
            unavailable("origin/main not fetched")
        # Judge a change against where it forked, not against what main gained since.
        rev = git("merge-base", "HEAD", "origin/main").stdout.strip()
        if rev and rev == git("rev-parse", "HEAD").stdout.strip():
            # HEAD is already on main (push): compare with the commit before it.
            rev = git("rev-parse", "--verify", "-q", "HEAD^1").stdout.strip()
        if not rev:
            unavailable("no baseline commit in this history")
        proc = git("show", f"{rev}:docs/production_readiness.json")
        if proc.returncode != 0:
            pytest.skip("bootstrap: the base commit has no matrix yet")
        text = proc.stdout
    worse = _worse(regenerated, json.loads(text))
    assert not worse, f"empty cells increased vs the base commit (goal is 0, never up): {worse}"


def _cells(empty: int) -> dict:
    return {"summary": {"tests": {"filled": 10 - empty, "total": 10}}}


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", *ident, *args], cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, empty: int) -> None:
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "production_readiness.json").write_text(json.dumps(_cells(empty)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"empty={empty}")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose main has 3 empty cells, with the ratchet pointed at it."""
    monkeypatch.delenv("READINESS_BASE_JSON", raising=False)
    monkeypatch.setitem(globals(), "REPO", tmp_path)
    _git(tmp_path, "init", "-q")
    _commit(tmp_path, 3)
    return tmp_path


def _publish_main(repo: Path) -> None:
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def _branch_behind_improved_main(repo: Path, pr_empty: int) -> None:
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, pr_empty)
    _git(repo, "checkout", "-q", "-b", "newer-main", "HEAD~1")
    _commit(repo, 1)
    _publish_main(repo)
    _git(repo, "checkout", "-q", "pr")


def test_ratchet_ignores_improvements_made_on_main_since_the_branch(repo: Path) -> None:
    _branch_behind_improved_main(repo, pr_empty=3)
    test_empty_cells_never_increase_vs_main(_cells(3))


def test_ratchet_fails_a_branch_that_adds_an_empty_cell(repo: Path) -> None:
    _branch_behind_improved_main(repo, pr_empty=4)
    with pytest.raises(AssertionError, match="empty 3 -> 4"):
        test_empty_cells_never_increase_vs_main(_cells(4))


def test_ratchet_on_main_compares_with_the_previous_commit(repo: Path) -> None:
    _commit(repo, 4)
    _publish_main(repo)
    with pytest.raises(AssertionError, match="empty 3 -> 4"):
        test_empty_cells_never_increase_vs_main(_cells(4))
