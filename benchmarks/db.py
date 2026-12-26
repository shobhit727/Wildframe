"""Query plans of every statement the measured routes run, and index use.

    python benchmarks/db.py            # writes <BENCH_STATE>/db.json

auto_explain (ANALYZE, BUFFERS) is switched on for the benchmark databases, the
services are restarted and each route is called 3 times; then it is switched off.
"""

import json
import re
import subprocess
import time

import measure
import routes
import stack

DATABASES = "auth users content streaming billing recommendation creators search".split()


def setting(value):
    for name in DATABASES:
        db = f"{name}_db"
        if value:
            stack.psql(
                db,
                f"ALTER DATABASE {db} SET session_preload_libraries='auto_explain';"
                f"ALTER DATABASE {db} SET auto_explain.log_min_duration=0;"
                f"ALTER DATABASE {db} SET auto_explain.log_analyze=on;"
                f"ALTER DATABASE {db} SET auto_explain.log_buffers=on;",
            )
        else:
            stack.psql(db, f"ALTER DATABASE {db} RESET ALL")


def restart():
    for s in stack.CORE:
        stack.stop(s)
    for s in stack.CORE:
        stack.start(s)


def plans(since):
    """{(database, statement): slowest plan} from the server log."""

    # docker sends the server log to stderr
    log = subprocess.run(["docker", "logs", "--since", since, "speed-pg"], capture_output=True, text=True).stderr
    found = {}
    for block in re.split(r"(?m)^(?=\d{4}-\d\d-\d\d )", log):
        match = re.search(r"duration: ([\d.]+) ms  plan:\n\s*Query Text: (.*)", block, re.S)
        if not match:
            continue
        ms, rest = float(match[1]), match[2]
        lines = rest.split("\n")
        cut = next((i for i, l in enumerate(lines) if "(cost=" in l), len(lines))
        query = " ".join(" ".join(lines[:cut]).split())
        entry = found.setdefault(query, {"ms": 0, "count": 0, "plan": ""})
        entry["count"] += 1
        if ms >= entry["ms"]:
            entry.update(ms=ms, plan="\n".join(l.strip("\t") for l in lines[cut:] if l.strip()))
    return found


def main():
    setting(True)
    try:
        restart()
        since = stack.sh("date", "-u", "+%Y-%m-%dT%H:%M:%SZ").strip()
        per_route = {}
        with measure.client() as http:
            user = measure.sign_in(http, 7)
            for route in routes.ROUTES:
                start = stack.sh("date", "-u", "+%Y-%m-%dT%H:%M:%S.%NZ").strip()
                for _ in range(3):
                    measure.send(http, route, user)
                time.sleep(0.5)
                got = plans(start)
                per_route[route[0]] = {q: v["count"] for q, v in got.items()}
        found = plans(since)
    finally:
        setting(False)
        restart()
    slowest = sorted(found.items(), key=lambda kv: -kv[1]["ms"])
    indexes, scans = {}, {}
    for name in DATABASES:
        db = f"{name}_db"
        rows = stack.psql(db, "select relname, indexrelname, idx_scan, pg_relation_size(indexrelid) from pg_stat_user_indexes order by 1,2")
        indexes[db] = [r.split("\t") for r in rows.splitlines()]
        rows = stack.psql(db, "select relname, seq_scan, seq_tup_read, coalesce(idx_scan,0), n_live_tup from pg_stat_user_tables where seq_scan>0 order by seq_tup_read desc limit 8")
        scans[db] = [r.split("\t") for r in rows.splitlines()]
    out = {
        "slowest": [{"query": q, **v} for q, v in slowest[:20]],
        "statements_per_3_requests": per_route,
        "indexes(table,index,scans,bytes)": indexes,
        "seq_scans(table,seq_scan,rows_read,idx_scan,rows)": scans,
    }
    (stack.STATE / "db.json").write_text(json.dumps(out, indent=1))
    for q, v in slowest[:12]:
        print(f"{v['ms']:8.2f} ms x{v['count']}  {q[:150]}")


if __name__ == "__main__":
    main()
