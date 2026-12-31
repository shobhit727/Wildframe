"""Collect one run into benchmarks/results/.

    python benchmarks/report.py <commit measured>

results/<commit>.json has every number; results/flame-<commit>/ the flame graphs
(SVG when below 300 KB), collapsed stacks and top lists.
"""

import json
import platform
import shutil
import sys
from pathlib import Path

import stack

HERE = Path(__file__).resolve().parent


def main(commit):
    out = {"commit": commit, "machine": {"cpus": __import__("os").cpu_count(), "python": platform.python_version(), "kernel": platform.release()}}  # fmt: skip
    for name in ("warm", "cold", "capacity", "micro", "playlist", "startup", "memory", "web", "db"):
        path = stack.STATE / f"{name}.json"
        if path.exists():
            out[name] = json.loads(path.read_text())
    target = HERE / "results"
    target.mkdir(exist_ok=True)
    (target / f"{commit}.json").write_text(json.dumps(out, indent=1) + "\n")
    flames = target / f"flame-{commit}"
    flames.mkdir(exist_ok=True)
    for path in sorted((stack.STATE / "flame").glob("*")):
        small_svg = path.suffix == ".svg" and path.stat().st_size < 300_000
        if small_svg or path.name.endswith((".folded.gz", ".top.txt")):
            shutil.copy(path, flames / path.name)
    for path in stack.STATE.glob("*.self-time.txt"):
        shutil.copy(path, target / f"web-{commit}-{path.name}")
    for path in stack.STATE.glob("*.cpuprofile.gz"):
        if path.stat().st_size < 300_000:
            shutil.copy(path, target / f"web-{commit}-{path.name}")


if __name__ == "__main__":
    main(sys.argv[1])
