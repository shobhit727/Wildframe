#!/usr/bin/env bash
# compose-stack.sh - bring the COMPOSE dev stack up for the E2E suite and leave it running.
# (The host-mode stack is scripts/e2e-hoststack.sh; this one is the real images, used by CI.)
#
# usage: scripts/e2e/compose-stack.sh up | logs <dir> | down | --help
#   up         certs, build, start everything (kafka-init gates the services), wait until every
#              service is ready, bootstrap schemas inside the containers. Does NOT tear down.
#   logs <dir> write one log file per service, plus config/ps JSON, into <dir>
#   down       compose down -v
# env: COMPOSE_PROJECT_NAME (default wf-e2e)   COMPOSE_E2E_WAIT_SECONDS (default 900)
#      E2E_JWT_PRIVATE_KEY_FILE (optional): write a throwaway signing key there and give it to auth-service
#      COMPOSE_PARALLEL_LIMIT (default 3; unbounded parallel builds exhaust a 4-core runner)
# exit: 0 ready | 1 a service failed/timed out | 2 usage | 3 docker missing
#
# Mirrors scripts/compose-smoke.sh (certs, metrics token, readiness rules, per-container schema
# bootstrap) but keeps the stack for pytest instead of probing it and tearing it down.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

PROJECT="${COMPOSE_PROJECT_NAME:-wf-e2e}"
WAIT="${COMPOSE_E2E_WAIT_SECONDS:-900}"
export COMPOSE_PARALLEL_LIMIT="${COMPOSE_PARALLEL_LIMIT:-3}"
# e2e overlay + profile: stripe-mock, Mailpit and MinIO; e2e-ci: what the journeys need on top.
FILES=(-f deployments/docker-compose.dev.yml -f deployments/docker-compose.e2e.yml -f deployments/docker-compose.e2e-ci.yml)
[ "${E2E_COMPOSE_LIMITS:-1}" = 1 ] && FILES+=(-f deployments/docker-compose.e2e-limits.yml)
compose() { docker compose -p "$PROJECT" "${FILES[@]}" --profile e2e "$@"; }
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

up() {
  command -v docker >/dev/null || { echo "docker not found" >&2; exit 3; }
  log "dev TLS certificates and the Prometheus bearer token file (CI-only values)"
  bash scripts/generate-dev-certs.sh >/dev/null
  mkdir -p infrastructure/prometheus
  printf '%s\n' "${METRICS_TOKEN:-wildframe-metrics-dev}" > infrastructure/prometheus/metrics_bearer_token
  chmod 600 infrastructure/prometheus/metrics_bearer_token
  if [ -n "${E2E_JWT_PRIVATE_KEY_FILE:-}" ]; then
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$E2E_JWT_PRIVATE_KEY_FILE" 2>/dev/null
    E2E_JWT_PRIVATE_KEY="$(cat "$E2E_JWT_PRIVATE_KEY_FILE")"
    export E2E_JWT_PRIVATE_KEY
  fi
  compose config --quiet
  log "build and start (COMPOSE_PARALLEL_LIMIT=$COMPOSE_PARALLEL_LIMIT)"
  compose up -d --build --remove-orphans
  log "waiting up to ${WAIT}s for every service (kafka-init must exit 0)"
  local deadline=$((SECONDS + WAIT)) rc
  while :; do
    compose config --format json >"${TMPDIR:-/tmp}/wf-e2e-config.json"
    compose ps --all --format json >"${TMPDIR:-/tmp}/wf-e2e-ps.json" || true
    rc=0; python3 scripts/e2e/compose_ready.py "${TMPDIR:-/tmp}/wf-e2e-config.json" "${TMPDIR:-/tmp}/wf-e2e-ps.json" "${E2E_READY_SERVICES:-}" || rc=$?
    [ "$rc" = 0 ] && break
    [ "$rc" = 1 ] && { log "a service is in a terminal failure state"; exit 1; }
    (( SECONDS < deadline )) || { log "timed out waiting for the stack"; exit 1; }
    sleep 10
  done
  log "bootstrapping service schemas inside the service containers (as compose-smoke.sh does)"
  local svc failed=()
  # services that own a database are the ones declaring DATABASE_URL
  for svc in $(python3 - "${TMPDIR:-/tmp}/wf-e2e-config.json" <<'PY'
import json, sys
for name, spec in sorted(json.load(open(sys.argv[1])).get("services", {}).items()):
    env = spec.get("environment") or {}
    if isinstance(env, list):
        env = {i.split("=", 1)[0]: i for i in env}
    if "DATABASE_URL" in env:
        print(name)
PY
  ); do
    if compose exec -T -w /app "$svc" python - <scripts/schema_bootstrap.py >"${TMPDIR:-/tmp}/schema-$svc.log" 2>&1; then
      log "  schema ok   $svc"
    else
      log "  schema FAIL $svc"; tail -3 "${TMPDIR:-/tmp}/schema-$svc.log"; failed+=("$svc")
    fi
  done
  # admin-service and billing-service refuse to reconcile (two models declare one table, known and
  # tracked separately; create_all has already made their tables). Same tolerance as compose-smoke.sh.
  local fatal=()
  for svc in "${failed[@]}"; do case "$svc" in admin-service|billing-service) ;; *) fatal+=("$svc");; esac; done
  (( ${#fatal[@]} == 0 )) || { log "schema bootstrap failed for: ${fatal[*]}"; exit 1; }
  log "STACK READY"
}

logs() {
  local d="${1:?usage: compose-stack.sh logs <dir>}"; mkdir -p "$d"
  compose config --format json >"$d/compose-config.json" 2>/dev/null || true
  compose ps --all --format json >"$d/compose-ps.json" 2>/dev/null || true
  local s; for s in $(compose config --services 2>/dev/null); do compose logs --no-color --timestamps "$s" >"$d/$s.log" 2>&1 || true; done
}

case "${1:-}" in
  up) up;;
  logs) shift; logs "$@";;
  down) compose down -v --remove-orphans; rm -f infrastructure/prometheus/metrics_bearer_token;;
  -h|--help) sed -n 2,/^set/p "$0" | sed '$d' | sed 's/^# \{0,1\}//';;
  *) sed -n 2,/^set/p "$0" | sed '$d' | sed 's/^# \{0,1\}//' >&2; exit 2;;
esac
