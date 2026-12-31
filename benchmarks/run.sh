#!/usr/bin/env bash
# The whole measurement, about 45 minutes: benchmarks/run.sh  (from the repository root)
# Needs Docker, the service venvs (BENCH_VENVS), a directory with py-spy and locust
# (BENCH_TOOLS), and node_modules for the website. Results land in BENCH_STATE.
set -euo pipefail
cd "$(dirname "$0")/.."
export BENCH_VENVS="${BENCH_VENVS:-$PWD/services}" BENCH_STATE="${BENCH_STATE:-/tmp/wf-bench}"
# BENCH_PROD_DEPS: gunicorn==23.0.0, as the Dockerfiles install it, if the venvs lack it.
py="$BENCH_VENVS/auth-service/.venv/bin/python"
b() { "$py" "benchmarks/$1.py" "${@:2}"; }

b stack infra
b stack check
b stack schemas
b seed
b stack up
b seed index
b measure warm 7 30
b measure cold 7
b load capacity
b stack stop
BENCH_PROFILE=1 b stack up
BENCH_PROFILE=1 b load flame 30
b stack stop
b stack up
b db
b micro
"$BENCH_VENVS/streaming-service/.venv/bin/python" benchmarks/playlist.py
b startup
b memory 5

# Website: production build against the bench gateway.
(cd apps/web && NEXT_PUBLIC_API_URL=https://localhost:8743 NEXT_TELEMETRY_DISABLED=1 npx next build)
(cd apps/web && AUTH_SERVICE_URL=http://127.20.0.2:8000 NEXT_PUBLIC_API_URL=https://localhost:8743 \
  setsid npx next start -H 127.0.0.1 -p 3744 >"$BENCH_STATE/web.log" 2>&1 & echo $! >"$BENCH_STATE/web.pid")
sleep 8
node benchmarks/web.mjs "$BENCH_STATE" 7
kill -- "-$(cat "$BENCH_STATE/web.pid")"

b report "$(git log -1 --format=%h origin/main)"
echo "done; 'python benchmarks/stack.py down' removes the containers"
