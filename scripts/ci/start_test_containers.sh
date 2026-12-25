#!/usr/bin/env bash
# Start the Postgres and Redis test containers used by the backend-test CI job.
#
# Replaces the job's `services:` block. Each image is pinned by digest, so the
# registry it is pulled from does not change its content. Sources are tried in
# order, twice around, because any one registry may refuse anonymous pulls:
#   public.ecr.aws/docker/library, docker.io/library, mirror.gcr.io/library
#
# Usage: scripts/ci/start_test_containers.sh
# Environment overrides (defaults match the CI job; used for local runs):
#   WF_PG_CONTAINER (wf-ci-postgres)   WF_REDIS_CONTAINER (wf-ci-redis)
#   WF_PG_PORT (5432)                  WF_REDIS_PORT (6379)
#
# Exit codes: 0 both containers healthy; 1 a pull failed from every source or
# a container did not become healthy within 60 seconds.

set -euo pipefail

PG_DIGEST="sha256:dc4093953f104054d485ef4829eb20b7e72d7aec8851de75408333d4002f9dcd"
REDIS_DIGEST="sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
SOURCES=(public.ecr.aws/docker/library docker.io/library mirror.gcr.io/library)
ROUNDS=2
PAUSE_SECONDS=5
HEALTH_TIMEOUT_SECONDS=60

PG_NAME="${WF_PG_CONTAINER:-wf-ci-postgres}"
REDIS_NAME="${WF_REDIS_CONTAINER:-wf-ci-redis}"
PG_PORT="${WF_PG_PORT:-5432}"
REDIS_PORT="${WF_REDIS_PORT:-6379}"

log() { echo "[start_test_containers] $*" >&2; }

# pull_first <image name, e.g. postgres:15> <digest>; prints the reference that worked
pull_first() {
  local name="$1" digest="$2" src ref round
  for round in $(seq 1 "$ROUNDS"); do
    for src in "${SOURCES[@]}"; do
      ref="${src}/${name}@${digest}"
      log "pull ${ref} (round ${round}/${ROUNDS})"
      if timeout 300 docker pull "$ref" >/dev/null 2>&1; then
        echo "$ref"
        return 0
      fi
    done
    if [ "$round" -lt "$ROUNDS" ]; then
      log "all sources failed for ${name}; pausing ${PAUSE_SECONDS}s"
      sleep "$PAUSE_SECONDS"
    fi
  done
  log "ERROR: could not pull ${name} from any source"
  return 1
}

PG_REF="$(pull_first postgres:15 "$PG_DIGEST")"
REDIS_REF="$(pull_first redis:7-alpine "$REDIS_DIGEST")"

docker rm -f "$PG_NAME" "$REDIS_NAME" >/dev/null 2>&1 || true

docker run -d --name "$PG_NAME" \
  -e POSTGRES_PASSWORD=test \
  -e POSTGRES_DB=test_db \
  -p "${PG_PORT}:5432" \
  --health-cmd pg_isready \
  --health-interval 10s \
  --health-timeout 5s \
  --health-retries 5 \
  "$PG_REF" >/dev/null

docker run -d --name "$REDIS_NAME" \
  -p "${REDIS_PORT}:6379" \
  --health-cmd "redis-cli ping" \
  --health-interval 10s \
  --health-timeout 5s \
  --health-retries 5 \
  "$REDIS_REF" >/dev/null

wait_healthy() {
  local name="$1" deadline status
  deadline=$((SECONDS + HEALTH_TIMEOUT_SECONDS))
  while true; do
    status="$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo missing)"
    case "$status" in
      healthy) log "${name} is healthy"; return 0 ;;
      unhealthy|missing) break ;;
    esac
    if [ "$SECONDS" -ge "$deadline" ]; then
      break
    fi
    sleep 2
  done
  log "ERROR: ${name} not healthy within ${HEALTH_TIMEOUT_SECONDS}s (status: ${status})"
  docker logs "$name" 2>&1 | tail -n 200 || true
  return 1
}

wait_healthy "$PG_NAME"
wait_healthy "$REDIS_NAME"
log "postgres on localhost:${PG_PORT}, redis on localhost:${REDIS_PORT}"
