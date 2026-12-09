#!/usr/bin/env bash
# Private, throwaway instances of billing-service and uploads-service for the e4 journeys
# (tests/e2e/journeys/test_billing_*.py, test_uploads_*.py). They exist because the shared host stack
# runs main's code: billing there lacks the #1226/#1230/#1231 fixes, and uploads there uses the in-memory
# stub storage. Once those PRs merge and the compose "e2e" overlay is used, this script is not needed:
# point E2E_BILLING_URL / E2E_UPLOADS_URL at the compose services instead.
#
#   scripts/e2e/private-instances.sh up|down|status
#
# NB stripe-mock answers 401 to the compose default key sk_test_default_change_me (it only accepts [A-Za-z0-9] after
# sk_test_), so the instance gets STRIPE_API_KEY=sk_test_e2e; the compose e2e overlay (#1231) needs the same.
# Needs: docker, the shared host stack running (auth-service for JWKS, content-service for TVOD prices,
# Kafka, Redis), per-service venvs (HS_VENV_ROOT, same as e2e-hoststack.sh), HS_STATE_DIR (generated env files).
# Creates containers e4-pg (postgres, :55494), e4-stripe (stripe-mock, :12411), e4-minio (:19000) and
# uvicorn processes billing 127.10.0.49:8000, uploads 127.10.0.50:8000, media-pipeline (real ffmpeg adapters) 127.10.0.51:8000. Never touches wf-e2e-* containers.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
STATE="${HS_STATE_DIR:?set HS_STATE_DIR (the shared host stack state dir)}"
VENVS="${HS_VENV_ROOT:?set HS_VENV_ROOT}"
P="${E4_PRIV_DIR:-$STATE/../e4-private}"; mkdir -p "$P/logs" "$P/pids"
PGPORT=55494; STRIPE_PORT=12411; MINIO_PORT=19000
BILLING_IP=127.10.0.49; UPLOADS_IP=127.10.0.50; MEDIA_IP=127.10.0.51
MINIO_USER=wildframe-e2e; MINIO_PASS=wildframe-e2e-secret; BUCKET=wildframe-uploads
export PGPASSWORD=postgres

hostmap() { local out="" n=1
  for s in api-gateway auth-service user-service content-service streaming-service search-service admin-service recommendation-service billing-service analytics-service notification-service media-pipeline creators-service moderation-service uploads-service; do out+="$s=127.10.0.$n,"; n=$((n+1)); done; echo "${out%,}"; }

run_svc() { # name ip env-file extra-env...
  local name="$1" ip="$2" svc="$3"; shift 3
  [ -f "$P/pids/$name.pid" ] && kill -0 "$(cat "$P/pids/$name.pid")" 2>/dev/null && return 0   # already running
  ( cd "$REPO/services/$svc" || exit 1
    set -a; . "$STATE/env/$svc.env"; [ -f "$REPO/scripts/e2e/overrides/$svc.env" ] && . "$REPO/scripts/e2e/overrides/$svc.env"; set +a
    export "$@"; export PYTHONPATH="$REPO/scripts/e2e/shim" HS_HOSTMAP="$(hostmap)"
    setsid nohup "$VENVS/$svc/.venv/bin/uvicorn" app.main:app --loop asyncio --host "$ip" --port 8000 >"$P/logs/$name.log" 2>&1 &
    echo $! > "$P/pids/$name.pid" )
}
bootstrap() { # svc dburl
  ( cd "$REPO/services/$1"; PYTHONPATH=. "$VENVS/$1/.venv/bin/python" -c "$(cat "$REPO/scripts/schema_bootstrap.py")" "$2" '[]' ) >"$P/logs/$1.schema.log" 2>&1 || { echo "schema FAIL $1"; tail -3 "$P/logs/$1.schema.log"; return 1; }
}
up() {
  docker inspect e4-pg >/dev/null 2>&1 || docker run -d --name e4-pg -p 127.0.0.1:$PGPORT:5432 -e POSTGRES_PASSWORD=postgres postgres:15 >/dev/null
  docker inspect e4-stripe >/dev/null 2>&1 || docker run -d --name e4-stripe -p 127.0.0.1:$STRIPE_PORT:12111 stripe/stripe-mock:v0.197.0 >/dev/null
  docker inspect e4-minio >/dev/null 2>&1 || docker run -d --name e4-minio -p 127.0.0.1:$MINIO_PORT:9000 -e MINIO_ROOT_USER=$MINIO_USER \
      -e MINIO_ROOT_PASSWORD=$MINIO_PASS -e MINIO_DEFAULT_BUCKETS=$BUCKET bitnamilegacy/minio:2025.7.23 >/dev/null
  for i in $(seq 1 40); do psql -h 127.0.0.1 -p $PGPORT -U postgres -c 'select 1' >/dev/null 2>&1 && break; sleep 1; done
  for d in billing_db uploads_db media_db; do psql -h 127.0.0.1 -p $PGPORT -U postgres -tc "select 1 from pg_database where datname='$d'" | grep -q 1 || psql -h 127.0.0.1 -p $PGPORT -U postgres -qc "create database $d"; done
  local B="postgresql+asyncpg://postgres:postgres@127.0.0.1:$PGPORT/billing_db" U="postgresql+asyncpg://postgres:postgres@127.0.0.1:$PGPORT/uploads_db"
  ( . "$STATE/env/billing-service.env"; DATABASE_URL=$B STRIPE_API_BASE=http://127.0.0.1:$STRIPE_PORT bootstrap billing-service "$B" ) || return 1
  ( . "$STATE/env/uploads-service.env"; bootstrap uploads-service "$U" ) || return 1
  ( . "$STATE/env/media-pipeline.env"; bootstrap media-pipeline "postgresql+asyncpg://postgres:postgres@127.0.0.1:$PGPORT/media_db" ) || return 1
  run_svc billing "$BILLING_IP" billing-service DATABASE_URL="$B" STRIPE_API_BASE="http://127.0.0.1:$STRIPE_PORT" \
      STRIPE_API_KEY=sk_test_e2e COMPLIANCE_STRIPE_API_KEY=sk_test_e2e COMPLIANCE_DATABASE_URL="$B" STRIPE_WEBHOOK_SECRET=whsec_e2e_private_instance COMPLIANCE_STRIPE_WEBHOOK_SECRET=whsec_e2e_private_instance
  run_svc uploads "$UPLOADS_IP" uploads-service DATABASE_URL="$U" STORAGE_BACKEND=s3 S3_ENDPOINT_URL="http://127.0.0.1:$MINIO_PORT" \
      S3_BUCKET=$BUCKET S3_REGION=us-east-1 S3_ACCESS_KEY_ID=$MINIO_USER S3_SECRET_ACCESS_KEY=$MINIO_PASS
  # media-pipeline with the REAL ffmpeg adapters (the shared stack runs the all-stub adapter set)
  mkdir -p "$P/work" "$P/quarantine"
  run_svc media "$MEDIA_IP" media-pipeline MEDIA_PIPELINE_ADAPTERS=ffmpeg PIPELINE_WORK_ROOT="$P/work" PIPELINE_QUARANTINE_ROOT="$P/quarantine" \
      DATABASE_URL="postgresql+asyncpg://postgres:postgres@127.0.0.1:$PGPORT/media_db"
  for i in $(seq 1 60); do
    b=$(curl -s -o /dev/null -w '%{http_code}' http://$BILLING_IP:8000/health); u=$(curl -s -o /dev/null -w '%{http_code}' http://$UPLOADS_IP:8000/health); m=$(curl -s -o /dev/null -w '%{http_code}' http://$MEDIA_IP:8000/health)
    [ "$b$u$m" = 200200200 ] && { echo "private billing=$BILLING_IP:8000 uploads=$UPLOADS_IP:8000 media=$MEDIA_IP:8000 healthy"; return 0; }; sleep 1; done
  echo "UNHEALTHY billing=$b uploads=$u media=$m (logs in $P/logs)"; return 1
}
down() { for f in "$P"/pids/*.pid; do [ -f "$f" ] && { kill -- "-$(cat "$f")" 2>/dev/null || kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; }; done
  docker rm -f -v e4-pg e4-stripe e4-minio 2>/dev/null | sed 's/^/removed /'; }
status() { docker ps --filter name=e4- --format '{{.Names}} {{.Status}}'; for p in "$BILLING_IP" "$UPLOADS_IP" "$MEDIA_IP"; do echo "$p health=$(curl -s -o /dev/null -w '%{http_code}' http://$p:8000/health)"; done; }
case "${1:-}" in up) up;; down) down;; status) status;; *) sed -n '2,12p' "$0"; exit 2;; esac
