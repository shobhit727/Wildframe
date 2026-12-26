"""Memory per service with its 4 workers: idle, then after some minutes of mixed load.

    python benchmarks/memory.py [minutes]     # writes <BENCH_STATE>/memory.json

PSS counts shared pages once across the processes (what the container is charged,
page cache aside); private is the part no other process shares.
"""

import json
import sys
import time
from pathlib import Path

import load
import stack

LIMIT_MB = {"media-pipeline": 2048}  # chart: resources.limits.memory, else 512Mi


def memory(service):
    pss = private = 0
    for number in stack.processes(service):
        rows = Path(f"/proc/{number}/smaps_rollup").read_text().splitlines()[1:]
        kb = {r.split(":")[0]: int(r.split()[1]) for r in rows}
        pss += kb["Pss"]
        private += kb["Private_Clean"] + kb["Private_Dirty"]
    return {"pss_mb": round(pss / 1024), "private_mb": round(private / 1024)}


def main(minutes=5):
    others = [s for s in stack.SERVICES if not stack.pid(s)]
    for s in others:
        stack.start(s)
    time.sleep(30)
    out = {s: {"limit_mb": LIMIT_MB.get(s, 512), "idle": memory(s), "loaded": s in stack.CORE} for s in stack.SERVICES}
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end:
        load.prepare(64)
        load.locust("mix", 16, min(240, int(end - time.monotonic()) + 1), stack.STATE / "locust-memory").wait()
    for s in stack.SERVICES:
        out[s]["after_load"] = memory(s)
        print(s, out[s], flush=True)
    (stack.STATE / "memory.json").write_text(json.dumps({"minutes": minutes, "services": out}, indent=1))
    for s in others:
        stack.stop(s)


if __name__ == "__main__":
    main(*[int(a) for a in sys.argv[1:]])
