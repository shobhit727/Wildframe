"""Start-up time (until /health answers) and idle memory per service, 7 starts each.

    python benchmarks/startup.py [service...]     # writes <BENCH_STATE>/startup.json
"""

import json
import statistics
import sys
import time
from pathlib import Path

import stack


def rss_mb(number):
    status = Path(f"/proc/{number}/status").read_text()
    return int(status.split("VmRSS:")[1].split()[0]) / 1024


def once(service):
    stack.stop(service)
    started = time.monotonic()
    stack.start(service, wait_ready=False)
    while True:
        try:
            stack.healthy(service)
            break
        except OSError:
            if time.monotonic() - started > 60 or not stack.pid(service):
                raise
            time.sleep(0.05)
    took = time.monotonic() - started
    time.sleep(2)
    return took, rss_mb(stack.pid(service))


def main(names, runs=7):
    path = stack.STATE / "startup.json"
    out = json.loads(path.read_text()) if path.exists() else {}
    for service in names or stack.SERVICES:
        was_up = stack.pid(service)
        got = [once(service) for _ in range(runs)]
        times, memory = zip(*got, strict=True)
        out[service] = {"start_s": round(statistics.median(times), 2), "min_s": round(min(times), 2),
                        "max_s": round(max(times), 2), "idle_rss_mb": round(statistics.median(memory), 1)}  # fmt: skip
        if not was_up:
            stack.stop(service)
        path.write_text(json.dumps(out, indent=1))
        print(service, out[service], flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
