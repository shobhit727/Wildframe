"""Production readiness matrix gate (Delusional Phase 2).

A change may not raise the number of empty cells; the goal is 0.

The matrix is build output and is not committed (docs/READINESS_MATRIX.md). The
ratchet generates it twice: for the working tree, and for the merge base with
``origin/main`` (the previous commit when HEAD is already on main), each with that
revision's own generator. So a change is judged only on what it did, not on what
main gained since it forked. Both sides get the same bug history, the fix commits
of the base, so a branch does not have to register its own fix commits.
"""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = "scripts/readiness/matrix.py"


def _load(root: Path):
    """The generator found under ``root``, introspecting ``root``."""
    spec = importlib.util.spec_from_file_location("readiness_matrix", root / SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["readiness_matrix"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    # Ignore any locally generated (or, on older bases, committed) matrix.
    module.JSON_PATH = root / "docs" / ".no-committed-matrix.json"
    return module


def _generate(root: Path, history: list[dict]) -> dict:
    module = _load(root)
    module.fix_commits = lambda *_: history
    return module.generate(frozen=False)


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


def test_matrix_renders() -> None:
    matrix = _load(REPO)
    data = matrix.generate(frozen=True)
    assert f"Empty cells: **{data['empty_total']}**" in matrix.render_md(data)


def test_empty_cells_never_increase_vs_main(tmp_path_factory: pytest.TempPathFactory) -> None:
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
    if git("cat-file", "-e", f"{rev}:{SCRIPT}").returncode != 0:
        pytest.skip("bootstrap: the base commit has no generator yet")

    base_tree = tmp_path_factory.mktemp("base")
    archive = subprocess.run(["git", "archive", rev], cwd=REPO, capture_output=True, check=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(base_tree, filter="data")

    history = _load(REPO).fix_commits(rev)
    worse = _worse(_generate(REPO, history), _generate(base_tree, history))
    assert not worse, f"empty cells increased vs the base commit (goal is 0, never up): {worse}"


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", *ident, *args], cwd=repo, check=True, capture_output=True)


_FAKE_MATRIX = """
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
JSON_PATH = REPO / "docs" / "production_readiness.json"
def fix_commits(rev="HEAD"):
    return []
def generate(frozen):
    empty = int((REPO / "empty.txt").read_text())
    return {"summary": {"tests": {"filled": 10 - empty, "total": 10}}}
"""


def _commit(repo: Path, empty: int) -> None:
    (repo / "scripts" / "readiness").mkdir(parents=True, exist_ok=True)
    (repo / "scripts" / "readiness" / "matrix.py").write_text(_FAKE_MATRIX)
    (repo / "empty.txt").write_text(str(empty))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"empty={empty}")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose main has 3 empty cells, with the ratchet pointed at it."""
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


def test_ratchet_ignores_improvements_made_on_main_since_the_branch(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _branch_behind_improved_main(repo, pr_empty=3)
    test_empty_cells_never_increase_vs_main(tmp_path_factory)


def test_ratchet_fails_a_branch_that_adds_an_empty_cell(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _branch_behind_improved_main(repo, pr_empty=4)
    with pytest.raises(AssertionError, match="empty 3 -> 4"):
        test_empty_cells_never_increase_vs_main(tmp_path_factory)


def test_ratchet_on_main_compares_with_the_previous_commit(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    _commit(repo, 4)
    _publish_main(repo)
    with pytest.raises(AssertionError, match="empty 3 -> 4"):
        test_empty_cells_never_increase_vs_main(tmp_path_factory)


def test_generated_matrix_files_are_not_tracked() -> None:
    """Committing them made every merge conflict with every other open PR."""
    tracked = subprocess.run(
        ["git", "ls-files", "docs/PRODUCTION_READINESS.md", "docs/production_readiness.json"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert tracked == ""
