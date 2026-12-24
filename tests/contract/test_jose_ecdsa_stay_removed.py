"""python-jose and ecdsa must not come back (issue #1303).

Both have published advisories with no fixed release, so the only way to keep
them out is to keep them out of every manifest, lock file and import. PyJWT with
``cryptography`` replaces them (ADR-0008).
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BANNED = ("python-jose", "types-python-jose", "ecdsa")

MANIFEST = re.compile(r"(^|/)(pyproject\.toml|requirements[^/]*\.(txt|in|lock)|[^/]+\.ya?ml)$")
LOCK = re.compile(r"(^|/)(poetry|uv)\.lock$")
# A requirement line, a TOML dependency key, a lock entry or a quoted pip argument.
REQUIREMENT = re.compile(
    r"""(?ix) (^\s*|["']|\bname\s*=\s*["']) (python[-_]jose|types-python-jose|ecdsa)
        (?![\w-])"""
)
IMPORT = re.compile(
    r"""(?mx) ^\s*(from|import)\s+(jose|ecdsa)\b
        | (__import__|import_module|importorskip)\(\s*["'](jose|ecdsa)\b"""
)


def _tracked(pattern: re.Pattern[str]) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    return [name for name in out.splitlines() if pattern.search(name)]


def _declared(text: str) -> bool:
    return any(REQUIREMENT.search(line.split("#", 1)[0]) for line in text.splitlines())


def test_no_manifest_lock_file_or_workflow_names_them():
    files = _tracked(MANIFEST) + _tracked(LOCK)
    assert any(LOCK.search(name) for name in files), "found no lock files to check"
    offenders = [n for n in files if _declared((ROOT / n).read_text(encoding="utf-8"))]
    assert not offenders, f"{BANNED} must not be declared or locked: {offenders}"


def test_no_python_file_imports_them():
    offenders = [
        name
        for name in _tracked(re.compile(r"\.py$"))
        if name != "tests/contract/test_jose_ecdsa_stay_removed.py"
        and IMPORT.search((ROOT / name).read_text(encoding="utf-8"))
    ]
    assert not offenders, f"use PyJWT, not jose or ecdsa: {offenders}"


@pytest.mark.parametrize(
    "line",
    [
        "python-jose[cryptography]==3.5.0",
        'python-jose = {extras = ["cryptography"], version = "^3.3.0"}',
        'name = "ecdsa"',
        'run: pip install "python-jose[cryptography]"',
    ],
)
def test_the_scanner_catches_a_declaration(line: str):
    assert _declared(line)
