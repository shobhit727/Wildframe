"""Per-route cost through the gateway: latency, CPU, statements, Redis commands, calls, bytes.

    python benchmarks/measure.py warm [rounds] [requests]   # routes in turn, round-robin
    python benchmarks/measure.py cold [cycles]              # first request after a restart

Writes <BENCH_STATE>/warm.json or cold.json. Counters are read from outside the
services (/proc, cgroups, pg_stat_statements, Redis INFO, access logs), and what the
idle stack does in the same time is subtracted.
"""

import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

import httpx

import routes
import seed_ids
import stack

CGROUPS = {}
# An access-log line of uvicorn or gunicorn, health checks excepted.
ACCESS = re.compile(r'"(?:GET|POST|PATCH|PUT|DELETE) (?!/health)\S+ HTTP/1\.1"')
SERVICES = stack.CORE


def client():
    # http2 off and one kept-alive connection, like a browser that already connected.
    # gunicorn's workers close an idle connection after 2 s: give it up before they do.
    limits = httpx.Limits(keepalive_expiry=1.0)
    return httpx.Client(base_url=stack.GATEWAY, verify=False, timeout=60, limits=limits)  # noqa: S501


def sign_in(http, n):
    reply = http.post("/auth/api/v1/auth/login", json={"email": seed_ids.email(n), "password": seed_ids.PASSWORD})
    reply.raise_for_status()
    data = reply.json()
    return {
        "email": seed_ids.email(n),
        "uid": seed_ids.uid("user", n),
        "title": seed_ids.uid("title", 1001 + n * 7),
        "token": data["access_token"],
        "refresh": data["refresh_token"],
    }


def send(http, route, user):
    name, method, path, auth, kind = route
    headers = {"Accept-Encoding": "gzip, br"}
    if auth:
        headers["Authorization"] = f"Bearer {user['token']}"
    started = time.perf_counter()
    reply = http.request(method, path.format(**user), headers=headers, json=routes.body(kind, user))
    took = (time.perf_counter() - started) * 1000
    want = routes.EXPECT.get(name, 200)
    if reply.status_code != want or len(reply.content) < 3 or reply.json() in ([], {}):
        raise SystemExit(f"{name}: {reply.status_code} {reply.text[:300]}")
    if name == "refresh":
        user["refresh"] = reply.json()["refresh_token"]
    if name == "playback_start":
        user["session"] = reply.json()["id"]
    return took, reply.num_bytes_downloaded, reply.headers.get("content-encoding", "none")


def cgroup_usec(container):
    """CPU time of a container, from cgroup v1 (cpuacct) or v2 (cpu.stat)."""
    if container not in CGROUPS:
        ident = stack.sh("docker", "inspect", "-f", "{{.Id}}", container).strip()
        v1 = [p for p in Path("/sys/fs/cgroup/cpuacct").rglob("cpuacct.usage") if ident in str(p)]
        v2 = [p for p in Path("/sys/fs/cgroup").rglob("cpu.stat") if ident in str(p)]
        CGROUPS[container] = (v1 or v2)[0]
    path = CGROUPS[container]
    text = path.read_text()
    return int(text) / 1000 if path.name == "cpuacct.usage" else int(text.split()[1])


def process_usec(number):
    total = 0
    for task in Path(f"/proc/{number}/task").iterdir():
        total += int((task / "schedstat").read_text().split()[0])
    return total / 1000


def service_usec(service):
    return sum(process_usec(p) for p in stack.processes(service))


def counters():
    cpu = {s: service_usec(s) for s in SERVICES}
    for name in ("speed-pg", "speed-redis", "speed-es", "speed-kafka"):
        cpu[name] = cgroup_usec(name)
    statements = stack.psql(
        "wildframe_db",
        "select d.datname, sum(s.calls) from pg_stat_statements s join pg_database d "
        "on d.oid=s.dbid where d.datname <> 'wildframe_db' group by 1",
    )
    info = stack.sh("docker", "exec", "speed-redis", "redis-cli", "info", "commandstats")
    redis = sum(
        int(line.split("calls=")[1].split(",")[0])
        for line in info.splitlines()
        if line.startswith("cmdstat_") and not line.startswith("cmdstat_info")
    )
    calls = {}
    for s in SERVICES[1:]:
        log = (stack.STATE / "logs" / f"{s}.log").read_text(errors="replace")
        calls[s] = len(ACCESS.findall(log))
    return {
        "time": time.monotonic(),
        "cpu": cpu,
        "sql": {k: int(v) for k, v in (l.split("\t") for l in statements.splitlines())},
        "redis": redis,
        "calls": calls,
    }


def delta(before, after, idle, per):
    """(after - before - idle rate x elapsed) / per, for every counter."""
    elapsed = after["time"] - before["time"]
    out = {}
    for group in ("cpu", "sql", "calls"):
        out[group] = {
            k: max(0.0, after[group][k] - before[group].get(k, 0) - idle[group].get(k, 0) * elapsed) / per
            for k in after[group]
        }
    out["redis"] = max(0.0, after["redis"] - before["redis"] - idle["redis"] * elapsed) / per
    return out


def idle_rate(seconds=10):
    before = counters()
    time.sleep(seconds)
    after = counters()
    zero = {"cpu": {}, "sql": {}, "calls": {}, "redis": 0}
    return delta(before, after, zero, after["time"] - before["time"])


def quantile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def summarise(costs):
    cpu = {k: round(v / 1000, 3) for k, v in costs["cpu"].items()}
    ours = {k: v for k, v in cpu.items() if k in SERVICES}
    return {
        "cpu_ms": {k: v for k, v in cpu.items() if v >= 0.05},
        "cpu_ms_services": round(sum(ours.values()), 3),
        "cpu_ms_total": round(sum(cpu.values()), 3),
        "statements": round(sum(costs["sql"].values()), 2),
        "statements_by_db": {k: round(v, 2) for k, v in costs["sql"].items() if v >= 0.05},
        "redis_commands": round(costs["redis"], 2),
        "service_requests": {k: round(v, 2) for k, v in costs["calls"].items() if v >= 0.05},
    }


def median_of(rounds, key):
    values = [r[key] for r in rounds]
    return {"median": round(statistics.median(values), 3), "min": min(values), "max": max(values)}


def wanted():
    """BENCH_ROUTES=a,b limits the run; sign-in and playback start stay if needed."""
    names = os.environ.get("BENCH_ROUTES")
    if not names:
        return routes.ROUTES
    chosen = set(names.split(","))
    if "playback_update" in chosen:
        chosen.add("playback_start")
    return [r for r in routes.ROUTES if r[0] in chosen]


LOAD_LIMIT = 6.0


def one_sample(route, users, idle, count):
    """One route, `count` requests: the costs, with the machine's load around them."""
    # Playback update needs a session; bcrypt makes sign-in slow.
    n = max(10, count // 3) if route[0] == "sign_in" else count
    with client() as http:
        if route[0] == "playback_update":
            start = next(r for r in routes.ROUTES if r[0] == "playback_start")
            for user in users:
                send(http, start, user)
        # Unmeasured requests first: fill caches. Each user has its own
        # connection so that all four workers of a service are warmed.
        for user in users * (1 if route[0] == "sign_in" else 2):
            with client() as fresh:
                send(fresh, route, user)
            send(http, route, user)
        load = os.getloadavg()[0]
        before = counters()
        results = [send(http, route, users[i % len(users)]) for i in range(n)]
        time.sleep(0.3)  # let event publishing and background tasks finish
        costs = summarise(delta(before, counters(), idle, n))
    times = [r[0] for r in results]
    costs.update(
        p50_ms=round(quantile(times, 0.5), 2),
        p95_ms=round(quantile(times, 0.95), 2),
        bytes=int(statistics.median(r[1] for r in results)),
        encoding=results[0][2],
        load=round(max(load, os.getloadavg()[0]), 1),
    )
    return costs


def warm(rounds=7, count=30):
    """Routes in turn. A sample taken at a load above the limit is repeated, up to
    twice the rounds; if the machine never calms down all samples are kept and shown."""
    measured = wanted()
    idle = idle_rate()
    seen = {name: [] for name, *_ in measured}
    for turn in range(rounds * 2):
        need = [r for r in measured if sum(c["load"] <= LOAD_LIMIT for c in seen[r[0]]) < rounds]
        if turn >= rounds and not need:
            break
        with client() as http:
            users = [sign_in(http, (turn * 5 + i) % seed_ids.LOAD_USERS) for i in range(5)]
        for route in need if turn >= rounds else measured:
            seen[route[0]].append(one_sample(route, users, idle, count))
        save(seen, idle, count)  # an interrupted run keeps its rounds
        print("round", turn + 1, "done, load", round(os.getloadavg()[0], 1), flush=True)


def save(seen, idle, count):
    """Merge into warm.json, so that the routes can be measured in separate blocks."""
    path = stack.STATE / "warm.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    out = old.get("routes", {})
    for name, got in seen.items():
        calm = [c for c in got if c["load"] <= LOAD_LIMIT]
        used = calm if len(calm) >= 5 else got
        keys = ("p50_ms", "p95_ms", "cpu_ms_services", "cpu_ms_total", "statements", "redis_commands", "load")
        out[name] = {k: median_of(used, k) for k in keys}
        middle = sorted(used, key=lambda r: r["cpu_ms_total"])[len(used) // 2]
        for k in ("cpu_ms", "statements_by_db", "service_requests", "bytes", "encoding"):
            out[name][k] = middle[k]
        out[name].update(samples=len(used), discarded_for_load=len(got) - len(used))
    idle_cpu = {k: round(v / 10_000, 2) for k, v in idle["cpu"].items()}  # % of one core
    path.write_text(json.dumps({"requests": count, "load_limit": LOAD_LIMIT, "idle_cpu_percent": idle_cpu, "routes": out}, indent=1))


def cold(cycles=7):
    seen = {name: [] for name, *_ in routes.ROUTES}
    for turn in range(cycles):
        for s in SERVICES:
            stack.stop(s)
        stack.sh("docker", "exec", "speed-redis", "redis-cli", "flushall")
        for s in SERVICES:
            stack.start(s)
        with client() as http:
            user = sign_in(http, 100 + turn)  # the first sign-in is timed below with another user
            other = {"email": seed_ids.email(150 + turn)}
            for route in routes.ROUTES:
                who = user | other if route[0] == "sign_in" else user
                seen[route[0]].append(send(http, route, who)[0])
    out = {k: {"median": round(statistics.median(v), 1), "min": round(min(v), 1), "max": round(max(v), 1)} for k, v in seen.items()}
    (stack.STATE / "cold.json").write_text(json.dumps({"cycles": cycles, "first_request_ms": out}, indent=1))


if __name__ == "__main__":
    mode, numbers = sys.argv[1], [int(a) for a in sys.argv[2:]]
    {"warm": warm, "cold": cold}[mode](*numbers)
