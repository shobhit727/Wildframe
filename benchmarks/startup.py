"""Start-up time until all workers are ready, 7 starts each (3 when one takes over 30 s).

    python benchmarks/startup.py [service...]     # writes <BENCH_STATE>/startup.json
"""

import json
import statistics
import sys
import time

import stack


def once(service):
    log = stack.STATE / "logs" / f"{service}.log"
    stack.stop(service)
    log.write_text("")
    started = time.monotonic()
    first = None
    stack.start(service, wait_ready=False)
    while True:
        try:
            if first is None:
                stack.healthy(service)
                first = time.monotonic() - started
            stack.ready(service)
            break
        except OSError:
            if time.monotonic() - started > 420 or not stack.pid(service):
                raise
            time.sleep(0.05)
    return first, time.monotonic() - started


def main(names, runs=7):
    path = stack.STATE / "startup.json"
    out = json.loads(path.read_text()) if path.exists() else {}
    for service in names or stack.SERVICES:
        was_up = stack.pid(service)
        got = [once(service)]
        while len(got) < (3 if got[0][1] > 30 else runs):
            got.append(once(service))
        firsts, alls = zip(*got, strict=True)
        out[service] = {"first_health_s": round(statistics.median(firsts), 2), "all_workers_s": round(statistics.median(alls), 2),
                        "min_s": round(min(alls), 2), "max_s": round(max(alls), 2), "starts": len(got)}  # fmt: skip
        if not was_up:
            stack.stop(service)
        path.write_text(json.dumps(out, indent=1))
        print(service, out[service], flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
