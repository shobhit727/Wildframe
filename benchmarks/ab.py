"""Compare two checkouts in turns (A, B, A, B), so a change in machine load hits both.

    python benchmarks/ab.py <checkout A> <checkout B> [turns] [requests]
    BENCH_ROUTES=me,browse python benchmarks/ab.py ../main ../my-change

Infra and data must be up (stack.py infra, schemas; seed.py). Prints CPU ms per
request (all services) and p50 per route: median over the turns, and min to max.
"""

import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

import stack

HERE = Path(__file__).resolve().parent


def run(repo, *args):
    env = os.environ | {"BENCH_REPO": str(repo)}
    subprocess.run([sys.executable, *args], cwd=HERE, env=env, check=True, stdout=subprocess.DEVNULL)


def main(a, b, turns=7, requests=30):
    sides = {"A": Path(a).resolve(), "B": Path(b).resolve()}
    got = {side: [] for side in sides}
    for turn in range(int(turns)):
        for side, repo in sides.items():
            run(repo, "stack.py", "up")
            try:
                run(repo, "measure.py", "warm", "1", str(requests))
            finally:
                run(repo, "stack.py", "stop")
            got[side].append(json.loads((stack.STATE / "warm.json").read_text())["routes"])
        print("turn", turn + 1, "done", flush=True)
    out = {}
    for name in got["A"][0]:
        out[name] = {}
        for key in ("cpu_ms_services", "p50_ms", "statements", "redis_commands"):
            for side in sides:
                values = [t[name][key]["median"] for t in got[side]]
                out[name][f"{key}_{side}"] = [round(statistics.median(values), 2), min(values), max(values)]
        row = out[name]
        print(f"{name:18} cpu ms {row['cpu_ms_services_A']} -> {row['cpu_ms_services_B']}  "
              f"p50 {row['p50_ms_A'][0]} -> {row['p50_ms_B'][0]}")  # fmt: skip
    (stack.STATE / "ab.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:])
