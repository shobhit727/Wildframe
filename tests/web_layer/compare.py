"""Run both stacks on an application and compare their journals.

    python compare.py --app synthetic|synthetic:inner|gateway:app|... [--trace]
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(stack: str, app: str, trace: bool = False, plant: str = "", only: str = "") -> dict:
    handle, out = tempfile.mkstemp(suffix=".json")
    os.close(handle)
    command = [sys.executable, str(HERE / "serve.py"), "--stack", stack, "--app", app, "--out", out]
    command += (["--trace"] if trace else []) + (["--plant", plant] if plant else [])
    command += ["--only", only] if only else []
    result = subprocess.run(command, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(f"{stack} {app} failed:\n{result.stdout[-3000:]}\n{result.stderr[-6000:]}")
    data = json.loads(Path(out).read_text())
    os.unlink(out)
    return data


def differences(old: dict, new: dict) -> dict[str, str]:
    found = {}
    for case in sorted(old.keys() | new.keys()):
        a, b = old.get(case, []), new.get(case, [])
        if a != b:
            found[case] = "\n".join(difflib.unified_diff(a, b, "old", "new", lineterm="", n=2))
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--plant", default="")
    parser.add_argument("--only", default="")
    parser.add_argument("--new-stack", default="new")
    parser.add_argument("--keep", default="", help="directory for both journals")
    args = parser.parse_args()
    old = run("old", args.app, args.trace, only=args.only)
    new = run(args.new_stack, args.app, args.trace, args.plant, args.only)
    if args.keep:
        for name, data in (("old", old), ("new", new)):
            Path(args.keep, f"{name}.json").write_text(json.dumps(data, indent=1))
    found = differences(old, new)
    for case, diff in found.items():
        print(f"=== {case}\n{diff[:int(os.environ.get('DIFF_LIMIT', 3000))]}")
    lines = sum(len(v) for v in old.values())
    print(f"{args.app} trace={args.trace}: {len(old)} cases, {lines} journal lines, "
          f"{len(found)} differ: {list(found)}")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
