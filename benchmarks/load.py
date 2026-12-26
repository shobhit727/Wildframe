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


def prepare(count):
    """Sign the load users in once, so a short step does not measure password hashing."""
    with measure.client() as http:
        start = next(r for r in routes.ROUTES if r[0] == "playback_start")
        people = []
        for n in range(count):
            user = measure.sign_in(http, n)
            measure.send(http, start, user)
            people.append(user)
    (stack.STATE / "users.json").write_text(json.dumps(people))
    return time.monotonic()


def sessions():
    """PostgreSQL sessions ever opened, per database."""
    rows = stack.psql("wildframe_db", "select datname, sessions from pg_stat_database where datname like '%\\_db'")
    return {k: int(v) for k, v in (r.split("\t") for r in rows.splitlines())}


def locust(route, users, seconds, prefix):
    args = [tool("locust"), "-f", str(HERE / "locustfile.py"), "--headless", "--host",
            stack.GATEWAY, "-u", str(users), "-r", str(users), "-t", f"{seconds}s",
            "--csv", str(prefix), "--only-summary", "--loglevel", "ERROR"]  # fmt: skip
    env = os.environ | {"BENCH_ROUTE": route, "BENCH_USERS": str(stack.STATE / "users.json")}
    return subprocess.Popen(args, env=env, cwd=HERE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def results(prefix, route):
    rows = list(csv.DictReader(open(f"{prefix}_stats.csv")))
    row = next(r for r in rows if r["Name"] == ("Aggregated" if route == "mix" else route))
    return float(row["Requests/s"]), float(row["95%"]), int(row["Failure Count"])


def step(route, users, seconds=12):
    prefix = stack.STATE / f"locust-{route}"

    spent = resource.getrusage(resource.RUSAGE_CHILDREN)
    before = {s: measure.service_usec(s) for s in stack.CORE}
    opened = sessions()
    started = time.monotonic()
    locust(route, users, seconds, prefix).wait()
    elapsed = time.monotonic() - started
    cores = {s: (measure.service_usec(s) - before[s]) / 1e6 / elapsed for s in stack.CORE}
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    generator = (after.ru_utime + after.ru_stime - spent.ru_utime - spent.ru_stime) / elapsed
    rps, p95, failures = results(prefix, route)
    busiest = max(cores, key=cores.get)
    new = {k: v - opened[k] for k, v in sessions().items() if v - opened[k] > 2}
    return {"new_db_sessions": new, "users": users, "rps": round(rps, 1), "p95_ms": p95, "failures": failures,
            "busiest": busiest, "busiest_cores": round(cores[busiest], 2),
            "generator_cores": round(generator, 2), "load_avg": round(os.getloadavg()[0], 1)}  # fmt: skip


def capacity(names):
    path = stack.STATE / "capacity.json"
    out = json.loads(path.read_text()) if path.exists() else {}
    signed_in = 0
    default = ["mix", "browse", "title", "search", "genres", "me", "sign_in", "refresh",
               "playback_start", "playback_update", "billing", "recommendations",
               "studio_account"]  # fmt: skip
    for route in names or default:
        steps = []
        for users in (4, 16, 48, 128, 256):
            # Access tokens last 15 minutes; refresh tokens work once.
            if route == "refresh" or time.monotonic() - signed_in > 420:
                signed_in = prepare(min(users, 64) if route == "refresh" else 64)
            steps.append(step(route, users))
            print(route, steps[-1], flush=True)
            if steps[-1]["p95_ms"] > P95_LIMIT_MS or steps[-1]["failures"]:
                break
        good = [s for s in steps if s["p95_ms"] <= P95_LIMIT_MS and not s["failures"]]
        best = max(good, key=lambda s: s["rps"], default=None)
        out[route] = {"max_rps_p95_under_300": best and best["rps"], "steps": steps}
        path.write_text(json.dumps(out, indent=1))


def flame(seconds=30, users=12):
    if not stack.PROFILE:
        raise SystemExit("start the stack and this with BENCH_PROFILE=1")
    out = stack.STATE / "flame"
    out.mkdir(exist_ok=True)
    prepare(max(64, users))
    load = locust("mix", users, seconds + 30, stack.STATE / "locust-flame")
    time.sleep(12)  # past sign-in of the simulated users
    spies = [
        subprocess.Popen(
            [tool("py-spy"), "record", "-r", "100", "-d", str(seconds), "-f", "raw",
             "-o", str(out / f"{s}.txt"), "-p", str(stack.pid(s))],
            stdout=subprocess.DEVNULL, stderr=open(out / f"{s}.log", "w"),  # noqa: SIM115
        )  # fmt: skip
        for s in FLAMES
    ]
    for spy in spies:
        spy.wait()
    subprocess.run([sys.executable, str(HERE / "flame.py"), str(out)], check=True)
    load.wait()
    print("mix under profiling:", results(stack.STATE / "locust-flame", "mix"))


if __name__ == "__main__":
    mode, rest = sys.argv[1], sys.argv[2:]
    if mode == "flame":
        flame(*[int(a) for a in rest])
    else:
        capacity(rest)
