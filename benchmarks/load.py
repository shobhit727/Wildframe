"""Load and flame graphs.

    python benchmarks/load.py flame [seconds]      # mix load; py-spy on the gateway + 5 busiest
    python benchmarks/load.py capacity [route...]  # raise users until p95 passes 300 ms

BENCH_TOOLS is the bin directory that has locust and py-spy (default: PATH).
"""

import csv
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import measure
import routes
import stack

TOOLS = os.environ.get("BENCH_TOOLS", "")
HERE = Path(__file__).resolve().parent
P95_LIMIT_MS = 300
FLAMES = ["api-gateway", "auth-service", "content-service", "streaming-service",
          "search-service", "user-service"]  # fmt: skip


def tool(name):
    return str(Path(TOOLS) / name) if TOOLS else name


def locust(route, users, seconds, prefix):
    args = [tool("locust"), "-f", str(HERE / "locustfile.py"), "--headless", "--host",
            stack.GATEWAY, "-u", str(users), "-r", str(users), "-t", f"{seconds}s",
            "--csv", str(prefix), "--only-summary", "--loglevel", "ERROR"]  # fmt: skip
    env = os.environ | {"BENCH_ROUTE": route}
    return subprocess.Popen(args, env=env, cwd=HERE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def results(prefix, route):
    rows = list(csv.DictReader(open(f"{prefix}_stats.csv")))
    row = next(r for r in rows if r["Name"] == ("Aggregated" if route == "mix" else route))
    return float(row["Requests/s"]), float(row["95%"]), int(row["Failure Count"])


def step(route, users, seconds=12):
    prefix = stack.STATE / f"locust-{route}"
    pids = {s: stack.pid(s) for s in stack.CORE}
    spent = resource.getrusage(resource.RUSAGE_CHILDREN)
    before = {s: measure.process_usec(p) for s, p in pids.items()}
    started = time.monotonic()
    locust(route, users, seconds, prefix).wait()
    elapsed = time.monotonic() - started
    cores = {s: (measure.process_usec(p) - before[s]) / 1e6 / elapsed for s, p in pids.items()}
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    generator = (after.ru_utime + after.ru_stime - spent.ru_utime - spent.ru_stime) / elapsed
    rps, p95, failures = results(prefix, route)
    busiest = max(cores, key=cores.get)
    return {"users": users, "rps": round(rps, 1), "p95_ms": p95, "failures": failures,
            "busiest": busiest, "busiest_cores": round(cores[busiest], 2),
            "generator_cores": round(generator, 2), "load_avg": round(os.getloadavg()[0], 1)}  # fmt: skip


def capacity(names):
    path = stack.STATE / "capacity.json"
    out = json.loads(path.read_text()) if path.exists() else {}
    for route in names or ["mix"] + [r[0] for r in routes.ROUTES]:
        steps = []
        for users in (4, 16, 48, 128, 256):
            steps.append(step(route, users))
            print(route, steps[-1], flush=True)
            if steps[-1]["p95_ms"] > P95_LIMIT_MS or steps[-1]["failures"]:
                break
        good = [s for s in steps if s["p95_ms"] <= P95_LIMIT_MS and not s["failures"]]
        best = max(good, key=lambda s: s["rps"], default=None)
        out[route] = {"max_rps_p95_under_300": best and best["rps"], "steps": steps}
        path.write_text(json.dumps(out, indent=1))


def flame(seconds=30, users=12):
    out = stack.STATE / "flame"
    out.mkdir(exist_ok=True)
    load = locust("mix", users, seconds * 2 + 45, stack.STATE / "locust-flame")
    time.sleep(12)  # past sign-in of the simulated users
    for form, suffix in (("flamegraph", "svg"), ("raw", "txt")):
        spies = [
            subprocess.Popen(
                [tool("py-spy"), "record", "-r", "100", "-d", str(seconds), "-f", form,
                 "-o", str(out / f"{s}.{suffix}"), "-p", str(stack.pid(s))],
                stdout=subprocess.DEVNULL, stderr=open(out / f"{s}.{suffix}.log", "w"),  # noqa: SIM115
            )  # fmt: skip
            for s in FLAMES
        ]
        for spy in spies:
            spy.wait()
        print(form, "recorded", flush=True)
    load.wait()
    print("mix under profiling:", results(stack.STATE / "locust-flame", "mix"))


if __name__ == "__main__":
    mode, rest = sys.argv[1], sys.argv[2:]
    if mode == "flame":
        flame(*[int(a) for a in rest])
    else:
        capacity(rest)
