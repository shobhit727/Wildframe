#!/usr/bin/env python3
"""Run every ruff rule, and fail on any finding that is not already in the baseline.

The baseline (lint_baseline.json) holds a count per file and rule. A count may
fall but never rise, so old findings can be fixed at leisure and new code cannot
add any. Line numbers are not stored: unrelated edits do not disturb it.

    python scripts/ci/lint_ratchet.py            check (what CI runs)
    python scripts/ci/lint_ratchet.py --update   record fixes (refuses new findings)

A file that is renamed starts from zero: fix its findings in the new place.
"""

from __future__ import annotations

import collections
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("lint_baseline.json")
# The only rules that are off everywhere. None of them finds a bug.
NEVER = (
    "D",  # docstring presence and layout
    "CPY",  # copyright header in every file
    "COM",  # trailing commas are the formatter's job
    "ISC001",  # conflicts with the formatter
    "EM",  # where an exception message is built
    "TRY003",  # where an exception message is built
    "E402",  # imports after setup code in the app entrypoints
    "ASYNC109",  # `timeout` parameters are part of our async APIs
)


def findings() -> list[dict]:
    command = [
        "ruff",
        "check",
        ".",
        "--no-cache",
        "--output-format=json",
        "--select=ALL",
        f"--ignore={','.join(NEVER)}",
        "--config",
        "lint.external=[]",
    ]
    result = subprocess.run(command, cwd=REPO, capture_output=True, text=True, check=False)
    if result.returncode not in (0, 1):
        raise SystemExit(f"ruff failed:\n{result.stderr}")
    return json.loads(result.stdout)


def count(found: list[dict]) -> collections.Counter[tuple[str, str]]:
    return collections.Counter(
        (Path(item["filename"]).relative_to(REPO).as_posix(), item["code"]) for item in found
    )


def main(argv: list[str]) -> int:
    found = findings()
    now = count(found)
    if not BASELINE.exists() and "--update" not in argv:
        print(f"lint ratchet: {BASELINE.name} is missing")
        return 1
    stored = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    allowed = {(path, code): n for path, codes in stored.items() for code, n in codes.items()}
    grown = {key: n for key, n in now.items() if n > allowed.get(key, 0)}

    if grown and BASELINE.exists():
        for item in found:
            key = (Path(item["filename"]).relative_to(REPO).as_posix(), item["code"])
            if key in grown:
                row = item["location"]["row"]
                print(f"{key[0]}:{row}: {key[1]} {item['message']}")
        print(f"\nNew lint findings in {len(grown)} file/rule pairs. Lines listed include the")
        print("older findings of the same rule in that file; one of them is new, fix any.")
        return 1

    if "--update" in argv:
        tree: dict[str, dict[str, int]] = {}
        for (path, code), n in sorted(now.items()):
            tree.setdefault(path, {})[code] = n
        BASELINE.write_text(json.dumps(tree, indent=1, sort_keys=True) + "\n")
    fixed = sum(allowed.values()) - sum(now.values())
    print(f"lint ratchet: {sum(now.values())} frozen findings, none new, {max(fixed, 0)} fixed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
