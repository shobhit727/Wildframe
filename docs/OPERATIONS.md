# Operations & Deployment Guide

Complete guide for deploying and operating Wildframe in production environments.

## Table of Contents
1. [Pre-Deployment Checklist](#pre-deployment-checklist)
2. [Database Migrations](#database-migrations)
3. [Backend Deployment](#backend-deployment)
4. [Frontend Deployment](#frontend-deployment)
5. [Infrastructure Setup](#infrastructure-setup)
6. [Monitoring & Alerting](#monitoring--alerting)
7. [Daily Operations](#daily-operations)
8. [Incident Response](#incident-response)
9. [Rollback Procedures](#rollback-procedures)
10. [Troubleshooting](#troubleshooting)

---

## Pre-Deployment Checklist

### Code Quality

```bash
# Run all tests
for svc in services/*/; do
  (cd "$svc" && pytest tests --asyncio-mode=auto) || exit 1
done

# Type checking
mypy services/*/app --config-file pyproject.toml

# Linting
ruff check services/
black --check services/

# Frontend
cd apps/web
npm run build
npm run type-check
npm run lint
```

### Security Checks

```bash
# Check for vulnerabilities
safety check  # Python
npm audit     # JavaScript

# SAST scanning
bandit -r services/
```

### Documentation
- [ ] API documentation updated
- [ ] Changelog updated
- [ ] Architecture changes documented
- [ ] Runbooks created/updated
- [ ] Database changes documented

---

## Database Migrations

Every database-backed service uses Alembic (`services/<svc>/alembic.ini`,
`services/<svc>/migrations/`), applied in the cluster by the Helm migration Job
(`alembic upgrade head`). Full procedure, including adopting an existing
database with `alembic stamp`, rollback and troubleshooting:
[docs/runbooks/database-migrations.md](runbooks/database-migrations.md).

```bash
cd services/<svc>
export DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/<db>

alembic current                       # version the database is at
alembic upgrade head                  # apply pending revisions
alembic downgrade -1                  # roll back the last revision
alembic check                         # fail if models and migrations differ
alembic stamp 0001                    # adopt a database built by create_all
```

Authoring a revision: see `docs/DEVELOPMENT.md` ("Database migrations").

### Backup Strategy

```bash
# Full backup before major deployment
pg_dump -U postgres postgres_db > backup_$(date +%Y%m%d_%H%M%S).sql

# Automated backups
# AWS RDS automated backups (7-35 days retention)
```

---

## Backend Deployment

### Docker Build

The build context is the repository root and `.dockerignore` is tracked, which
holds the context to roughly **17 MB** rather than **2.7 GB**. Keep the context
argument as `.` so the ignore rules apply.

```bash
# Build image
docker build \
  -t wildframe-backend:v1.0.0 \
  -f services/auth-service/Dockerfile \
  .

# Tag for registry
docker tag wildframe-backend:v1.0.0 \
  123456789.dkr.ecr.us-east-1.amazonaws.com/wildframe-backend:v1.0.0

# Push to ECR
aws ecr get-login-password --region us-east-1 | \
  docker login --username AWS --password-stdin 123456789.dkr.ecr.us-east-1.amazonaws.com

docker push \
  123456789.dkr.ecr.us-east-1.amazonaws.com/wildframe-backend:v1.0.0
```

### Kubernetes Deployment

```bash
# Update image in deployment
kubectl set image deployment/api-gateway \
  api-gateway=123456789.dkr.ecr.us-east-1.amazonaws.com/wildframe-backend:v1.0.0 \
  -n wildframe-production

# Check rollout status
kubectl rollout status deployment/api-gateway -n wildframe-production

# Monitor pods
kubectl get pods -n wildframe-production -w

# View logs
kubectl logs -f deployment/api-gateway -n wildframe-production

# Describe deployment
kubectl describe deployment api-gateway -n wildframe-production
```

### Helm Deployment (Alternative)

```bash
# Create/update Helm values
# The chart ships production values at infrastructure/helm/values-production.yaml
# (key `replicaCount`, external RDS/ElastiCache under `infra.*`); copy and edit
# it rather than writing a new file. Do not put database URLs or passwords in
# values files: they come from the `wildframe-runtime` Secret.

# Deploy with Helm
helm upgrade --install wildframe-prod \
  infrastructure/helm/wildframe \
  -f infrastructure/helm/values-production.yaml \
  -n wildframe-production

# Check deployment
helm status wildframe-prod -n wildframe-production

# Rollback if needed (full procedure: docs/runbooks/rollback.md)
helm rollback wildframe-prod -n wildframe-production --wait
```

---

## Frontend Deployment

### Build Optimization

```bash
# Create optimized build
cd apps/web
npm run build

# Verify build size
du -sh .next/
```

### Vercel Deployment

```bash
# Set up Vercel project
vercel link

# Add environment variables
vercel env add NEXT_PUBLIC_API_URL=https://api.wildframe.com

# Deploy
vercel deploy --prod

# Check deployment
vercel env list
vercel logs
```

### S3 + CloudFront Deployment

```bash
# Build
npm run build

# Deploy to S3
aws s3 sync out/ s3://wildframe-web \
  --delete \
  --cache-control "public, max-age=3600"

# Invalidate CloudFront
aws cloudfront create-invalidation \
  --distribution-id E123ABC \
  --paths "/*"
```

---

## Infrastructure Setup

### AWS Resources

```bash
# Initialize Terraform
cd infrastructure/terraform
terraform init

# Plan changes
terraform plan -var-file=prod.tfvars

# Apply changes
terraform apply -var-file=prod.tfvars

# Get outputs
terraform output
```

### Kubernetes Cluster

```bash
# Create cluster
eksctl create cluster \
  --name wildframe-prod \
  --version 1.28 \
  --region us-east-1 \
  --nodes 3 \
  --node-type t3.xlarge

# Configure kubectl
aws eks update-kubeconfig \
  --region us-east-1 \
  --name wildframe-prod
```

### Database Setup

```bash
# Create RDS instance
aws rds create-db-instance \
  --db-instance-identifier wildframe-prod \
  --db-instance-class db.t3.medium \
  --engine postgres \
  --allocated-storage 100

# Create read replica
aws rds create-db-instance-read-replica \
  --db-instance-identifier wildframe-prod-replica \
  --source-db-instance-identifier wildframe-prod

# Setup backup
aws rds modify-db-instance \
  --db-instance-identifier wildframe-prod \
  --backup-retention-period 30 \
  --preferred-backup-window "03:00-04:00"
```

### Cache Setup

```bash
# Create ElastiCache cluster
aws elasticache create-cache-cluster \
  --cache-cluster-id wildframe-cache \
  --cache-node-type cache.t3.medium \
  --engine redis

# Enable multi-AZ
aws elasticache create-replication-group \
  --replication-group-description "Wildframe Cache" \
  --replication-group-id wildframe-cache \
  --engine redis \
  --num-cache-clusters 2
```

---

## Monitoring & Alerting

### Prometheus

```bash
# Port forward to local
kubectl port-forward svc/prometheus 9090:9090 -n monitoring

# Access at https://localhost:9090

# Query examples
# P95 latency
histogram_quantile(0.95, rate(http_request_duration_seconds_bucket[5m]))

# Error rate
rate(http_requests_total{status=~"5.."}[5m])
```

### Grafana

```bash
# Port forward to local
kubectl port-forward svc/grafana 3000:3000 -n monitoring

# The Helm chart ships no Grafana; this applies only if you installed one.
# Docker Compose: https://localhost:3001, admin/admin (loopback only)
```

### Key Metrics to Monitor

```
# Request Latency (should be < 100ms p95)
rate(http_request_duration_seconds_sum[5m]) / rate(http_requests_total[5m])

# Error Rate (should be < 0.1%)
rate(http_requests_total{status=~"5.."}[5m]) / rate(http_requests_total[5m])

# Database Connection Pool (should stay < 90% utilization)
db_connections_used / db_connections_max

# Cache Hit Rate (should be > 80%)
redis_keyspace_hits / (redis_keyspace_hits + redis_keyspace_misses)

# Kafka Consumer Lag (should be < 1000 messages)
kafka_consumer_lag_sum
```

### Alert Rules

The alert rules live in the repository, not in this document. These files are
authoritative; Prometheus validates them at startup, and
`tests/contract/test_prometheus_alert_rules.py` keeps them and the runbook
anchors below in sync:

- `infrastructure/prometheus/rules/wildframe-alerts.yml` — every alert rule.
  All thresholds are proposals pending owner approval.
- `infrastructure/alertmanager/alertmanager.yml` — routing. Every alert goes to
  a null receiver until notification destinations are approved; nothing is sent
  to Slack, PagerDuty or email.
- `deployments/docker-compose.dev.yml` — the `prometheus` and `alertmanager`
  services.

Every rule's `runbook_url` points at one of the anchors in this section. The
down and absent alerts derive the instance name from the `$labels.instance`
annotation variable; the HTTP alerts derive the service from `$labels.service`.

#### Alert: WildframeServiceDown <a id="alert-wildframeservicedown"></a>

- **Rule:** `up{job="wildframe-services"} == 0` for 1m (critical).
- **Meaning:** one backend (named by the instance label, e.g. `billing-service:8000`)
  stopped answering scrapes: crashed, OOM-killed, or its port is wrong.
- **First steps:** `docker ps | grep <service>`; then
  `docker logs --tail 100 <service>`; check the compose port against
  `infrastructure/prometheus/prometheus.yml`.

#### Alert: SearchContentEventsParked <a id="alert-searchcontenteventsparked"></a>

search-service could not apply a content event, so it removed the title from the
index, recorded it in `search_db.parked_content_events` and moved on.
`last_error` in that table starts with the kind of failure: `unavailable` (5xx,
429 or timeout, after 5 attempts on that message), `http_<status>` (such as 401
or 403: check the service's access to content-service), `malformed_response`,
`oversized` or `invalid_data`. Parked titles are retried every 60 seconds, also
when the Kafka consumer has stopped, and restored once
`GET /api/v1/content/{id}` answers properly.

#### Alert: SearchContentEventsParkedTooLong <a id="alert-searchcontenteventsparkedtoolong"></a>

The oldest parked title has waited more than an hour (critical). Fix the cause
shown in `last_error`. If it has already been fixed, check the search-service
logs for `parked content reconciliation failed` and restart the service.

#### Alert: AccountMailUndeliverable <a id="alert-accountmailundeliverable"></a>
The mail server refused an address, or a mail failed for a day. List them in `auth_db`:
`SELECT id, kind, user_id, attempts, created_at FROM account_mails WHERE status = 'dead';`
After fixing the cause, send again with
`UPDATE account_mails SET status = 'pending', attempts = 0, next_attempt_at = now() WHERE id = '<id>';`
or delete the row. The alert clears when none is left.

#### Alert: AccountMailDelayed <a id="alert-accountmaildelayed"></a>
Mail waits in `auth_db.account_mails`; nothing is lost. Check that notification-service is ready,
that it reaches the mail server (`notification_account_mail_total{outcome="failed"}`), and the
auth-service log lines `mail ... not sent`.

#### Alert: PostgresExporterDown <a id="alert-postgresexporterdown"></a>

- **Rule:** `up{job="postgres"} == 0` for 1m (critical).
- **Meaning:** `postgres-exporter` is not scrapeable — the exporter itself is
  down or PostgreSQL is unreachable from it.
- **First steps:** `docker ps | grep postgres-exporter`; then
  `docker logs --tail 100 postgres-exporter`.

#### Alert: RedisExporterDown <a id="alert-redisexporterdown"></a>

- **Rule:** `up{job="redis"} == 0` for 1m (critical).
- **Meaning:** `redis-exporter` is not scrapeable — the exporter is down or
  Redis is unreachable from it.
- **First steps:** `docker ps | grep redis-exporter`; then
  `docker logs --tail 100 redis-exporter`.

#### Alert: PrometheusSelfScrapeDown <a id="alert-prometheusselfscrapedown"></a>

- **Rule:** `up{job="prometheus"} == 0` for 1m (warning).
- **Meaning:** Prometheus cannot scrape itself, usually because the Prometheus
  process is overloaded or restarting in a loop.
- **First steps:** `docker ps | grep prometheus`; then
  `docker logs --tail 100 prometheus`.

#### Alert: ScrapeJobAbsent <a id="alert-scrape-job-absent"></a>

- **Rule:** `absent(up{job="<job>"})` for 5m, one alert per scrape job:
  `wildframe-services`, `postgres`, `redis`, `prometheus`.
- **Meaning:** `up == 0` cannot fire when a job has no targets at all. Absence
  means the job disappeared entirely: a broken config reload, a deleted job, or
  (for `wildframe-services`) a rename that left `prometheus.yml` behind.
- **First steps:** compare `prometheus.yml` against
  `deployments/docker-compose.dev.yml`; check the Prometheus log for
  `Error loading configuration`; re-run
  `promtool check config /etc/prometheus/prometheus.yml`.

#### Alert: WildframeHighErrorRatio <a id="alert-wildframehigherrorratio"></a>

- **Rule:** ratio of 5xx to all requests per `service` over 5m above 5%
  (critical), only while the service takes more than 0.1 req/s.
- **Meaning:** one backend is failing a meaningful share of requests. The
  label is `status_code`, not `status` — see
  `packages/sdk/wildframe_observability/metrics.py`.
- **First steps:** find the failing endpoints with
  `sum by (endpoint, status_code) (rate(http_requests_total{service="<service>",status_code=~"5.."}[5m]))`
  in the Prometheus UI; then read that service's logs.

#### Alert: WildframeHighLatencyP95 <a id="alert-wildframehighlatencyp95"></a>

- **Rule:** p95 of `http_request_duration_seconds` per `service` over 5m above
  500ms (warning), only while the service takes more than 0.1 req/s.
- **First steps:** find the slow endpoints with
  `histogram_quantile(0.95, sum by (endpoint, le) (rate(http_request_duration_seconds_bucket{service="<service>"}[5m])))`;
  check for database pool exhaustion or slow upstreams.

#### Alert: WildframePipelineJobFailed <a id="alert-wildframepipelinejobfailed"></a>

- **Rule:** `wildframe_pipeline_jobs_failed_total` for a stage rose in the last
  15 minutes (warning). The uploaded title is not playable and cannot be
  published.
- **First steps:** read the job (`GET /api/v1/pipeline/jobs/{job_id}`; the job id
  is in the media-pipeline log) for its `error`. Fix the cause, then
  `POST /api/v1/pipeline/jobs/{job_id}/retry` as an administrator. A bad source
  file needs a new upload.

#### Alert: WildframePipelineKeyRefused <a id="alert-wildframepipelinekeyrefused"></a>

- **Rule:** content-service or streaming-service answered media-pipeline's
  service key with 401 or 403 (critical).
- **First steps:** make `CONTENT_INTERNAL_TOKEN` and `STREAMING_INTERNAL_TOKEN`
  equal to the `INTERNAL_API_TOKEN` of each service, restart, then retry any
  failed job. Queued jobs continue by themselves.

#### Alert: WildframePipelineScannerNotSetUp <a id="alert-wildframepipelinescannernotsetup"></a>

- **Rule:** clamd did not report a sample that exceeds its limits, or hung up on
  a file as too long; jobs fail at `virus_scan` (critical).
- **First steps:** set `AlertExceedsMax yes` and `ScanArchive yes` in
  `clamd.conf` (limits: `oner-task.md`; the error names `StreamMaxLength` when
  that is the limit), restart clamd, then retry the failed
  jobs.

#### Alert: WildframePipelineIntakeFailed <a id="alert-wildframepipelineintakefailed"></a>

- **Rule:** a `content.uploaded` event raised while its job was being written.
- **First steps:** check media-pipeline's database, then replay the events in
  `content.uploaded.dlq`; queuing the same upload twice makes one job.

#### Alert: WildframePipelineJobStuck <a id="alert-wildframepipelinejobstuck"></a>

- **Rule:** the oldest queued or running job is more than 24 hours old.
- **First steps:** read the media-pipeline log. A backlog needs more replicas or
  CPU (`PIPELINE_ENCODES_PER_POD`); a job waiting for another service says so.

#### Alert: BillingCancellationNotStopped <a id="alert-billingcancellationnotstopped"></a>

- **Rule:** `billing_stripe_cancel_drift` above 0 (except `unverifiable`), or any
  `billing_cancellation_failures_total` increase in 15m (critical). Money is at stake.
- **First steps:** search the billing logs for `ALERT cancellation failed` and
  `still bills`. A user charged after asking to cancel: cancel that subscription
  in the Stripe dashboard at period end and refund the later charges (a full
  refund of the running period's charge ends the subscription and access at once). Check the
  user did ask before cancelling anything for `still_billing`: the mark also
  covers some subscriptions that ended by a Stripe event and were bought again.
  If the user did not ask, clear it:
  `UPDATE subscriptions SET legacy_cancel_suspect = false WHERE user_id = '<id>';`
- **`unmatched`:** Stripe charges a customer no user can be named for. Find the
  person in the Stripe dashboard, then set `user_id` in the subscription's
  metadata (the next run grants access) or cancel and refund.
- **Duplicate** (`duplicate` state or `billing_duplicate_subscriptions_total`
  rising): cancel only **one** of the two and decide the refund by hand. The row
  moves to the one still charging, at once or at the next hourly run. Do not
  cancel the other one, even if it shows as `still_billing` until then.
- `unverifiable` users (ids in the logs) need a manual Stripe customer search by
  email.

#### Alert: BillingReconciliationStale <a id="alert-billingreconciliationstale"></a>

- **Rule:** no reconciliation with Stripe has finished for over 3 hours
  (critical). Lost events are not being repaired.
- **First steps:** search the billing logs for `reconciliation`; check that
  `CANCELLATION_RECONCILE_INTERVAL_SECONDS` is above 0 and the database is up.

#### Alert: WildframeSLOAvailabilityFastBurn <a id="alert-wildframesloavailabilityfastburn"></a>

- **Rule:** one service's 5xx ratio is above 1.44 % (14.4x the 0.1 % budget of the
  99.9 % availability SLO) over both 1h and 5m. At this rate 2 % of the 30-day
  budget is spent per hour.
- **First steps:** treat as an active outage of that service: check recent deploys
  (roll back if one lines up), then the failing endpoints with
  `sum by (endpoint, status_code) (rate(http_requests_total{service="<service>",status_code=~"5.."}[5m]))`.
  Declare an incident following the incident process (docs/INCIDENT_RESPONSE.md, added in a separate PR).

#### Alert: WildframeSLOAvailabilitySlowBurn <a id="alert-wildframesloavailabilityslowburn"></a>

- **Rule:** 5xx ratio above 0.6 % (6x burn) over both 6h and 30m: 5 % of the monthly
  budget in 6 hours.
- **First steps:** same diagnosis as the fast burn; usually a partial failure (one
  endpoint or dependency). Fix within the working day; escalate if it worsens.

#### Alert: WildframeSLOAvailabilityBudgetDrain <a id="alert-wildframesloavailabilitybudgetdrain"></a>

- **Rule:** 5xx ratio above 0.1 % (1x burn) over both 3d and 6h, warning. The
  whole budget will be gone at the end of the window if this continues.
- **First steps:** file an issue; check `service:slo_availability_error_budget_remaining:ratio30d`
  and prioritize the reliability fix over feature work for that service.

#### Alert: WildframeSLOLatencyFastBurn <a id="alert-wildframeslolatencyfastburn"></a>

- **Rule:** more than 30 % of a service's requests took over 500 ms (6x the 5 % latency
  budget of "P95 < 500ms") over both 1h and 5m.
- **First steps:** see WildframeHighLatencyP95 above: slow endpoints, database pool
  exhaustion, slow upstreams.

#### Alert: WildframeSLOLatencyBudgetDrain <a id="alert-wildframeslolatencybudgetdrain"></a>

- **Rule:** more than 5 % of requests over 500 ms (1x burn) across both 3d and 6h, warning.
- **First steps:** find the slow endpoints and file a performance issue; see
  `service:slo_latency_error_budget_remaining:ratio30d`.

---

States, event order and crash recovery: [billing-state.md](billing-state.md).

## Daily Operations

### Morning Checklist

```bash
# Check overall system health
kubectl get nodes -n wildframe-production
kubectl get pods -n wildframe-production --field-selector=status.phase!=Running

# Monitor error rates
# NOTE: quote the whole URL. Unquoted, bash strips the inner quotes and the
# braces, and the query arrives malformed.
curl -G http://prometheus:9090/api/v1/query \
  --data-urlencode 'query=rate(http_requests_total{status=~"5.."}[5m])'

# Check resource utilization
kubectl top nodes
kubectl top pods -n wildframe-production

# Review logs for errors
kubectl logs -l app=api-gateway -n wildframe-production --tail=100 | grep ERROR
```

### Service Health Checks

```bash
# Auth Service
curl -s https://api.wildframe.com/auth/health | jq .
curl -s https://api.wildframe.com/auth/ready | jq .

# User Service  
curl -s https://api.wildframe.com/users/health | jq .
curl -s https://api.wildframe.com/users/ready | jq .

# Content Service
curl -s https://api.wildframe.com/content/health | jq .
curl -s https://api.wildframe.com/content/ready | jq .

# Streaming Service
curl -s https://api.wildframe.com/streaming/health | jq .
curl -s https://api.wildframe.com/streaming/ready | jq .
```

### Common Tasks

#### Horizontal Scaling

```bash
# Scale auth service to 5 replicas
kubectl scale deployment auth-service --replicas=5 -n wildframe-production

# Auto-scaling based on CPU
kubectl patch hpa auth-service -p '{"spec":{"minReplicas":3,"maxReplicas":20}}' -n wildframe-production
```

#### Database Operations

```bash
# Create snapshot
# The database is an Aurora cluster: use the cluster APIs
# (see docs/runbooks/disaster-recovery.md for the full procedure).
aws rds create-db-cluster-snapshot \
  --db-cluster-identifier wildframe-production \
  --db-cluster-snapshot-identifier wildframe-production-$(date +%Y%m%d-%H%M%S)

# Restore from snapshot into a NEW cluster, then add instances
aws rds restore-db-cluster-from-snapshot \
  --db-cluster-identifier wildframe-production-restore \
  --engine aurora-postgresql \
  --snapshot-identifier wildframe-production-20240101-120000
```

#### Redis Management

```bash
# Connect to Redis
kubectl exec -it svc/redis -- redis-cli

# Monitor Redis
info stats
info memory

# Clear cache
FLUSHDB

# Check memory usage
MEMORY STATS
```

---

## Incident Response

### P1 Incident: Service Down

1. **Immediate (0-5 min)**
   ```bash
   # Check service status
   kubectl describe pod <pod-name> -n wildframe-production
   kubectl logs <pod-name> -n wildframe-production --tail=50
   
   # Check for recent deployments
   kubectl rollout history deployment/<service> -n wildframe-production
   ```

2. **Diagnosis (5-15 min)**
   ```bash
   # Check events
   kubectl get events -n wildframe-production --sort-by=.metadata.creationTimestamp
   
   # Check resources
   kubectl top node
   kubectl top pod <pod-name> -n wildframe-production
   ```

3. **Recovery (15-30 min)**
   ```bash
   # Option A: Restart pod
   kubectl delete pod <pod-name> -n wildframe-production
   
   # Option B: Rollback
   kubectl rollout undo deployment/<service> -n wildframe-production
   kubectl rollout status deployment/<service> -n wildframe-production
   
   # Option C: Scale down and up
   kubectl scale deployment/<service> --replicas=0 -n wildframe-production
   sleep 10
   kubectl scale deployment/<service> --replicas=3 -n wildframe-production
   ```

### P2 Incident: High Error Rate

1. **Identify root cause**
   ```bash
   # Check error patterns
   kubectl logs deployment/api-gateway -n wildframe-production | grep ERROR | head -20
   
   # Check Prometheus
   rate(http_requests_total{status=~"5.."}[5m])
   ```

2. **Mitigation**
   ```bash
   # If database slow: check connections
   SELECT count(*) FROM pg_stat_activity;
   
   # If cache full: clear cache
   redis-cli FLUSHDB
   
   # If rate limit exceeded: scale service
   kubectl scale deployment/<service> --replicas=5 -n wildframe-production
   ```

### P3 Incident: Degraded Performance

1. **Identify bottleneck**
   - API latency: Check slow queries in logs
   - Database CPU: Check query performance
   - Cache hit rate: Monitor Redis
   - Network: Check bandwidth usage

2. **Optimize**
   ```bash
   # Add missing index
   ALTER TABLE users ADD INDEX idx_email (email);
   
   # Update statistics
   ANALYZE TABLE users;
   ```

---

## Rollback Procedures

### Kubernetes Rollback

```bash
# Check rollout history
kubectl rollout history deployment/api-gateway -n wildframe-production

# Rollback to previous version
kubectl rollout undo deployment/api-gateway -n wildframe-production

# Rollback to specific revision
kubectl rollout undo deployment/api-gateway \
  --to-revision=3 \
  -n wildframe-production

# Monitor rollback
kubectl rollout status deployment/api-gateway -n wildframe-production
```

### Helm Rollback

The release is `wildframe-prod` in namespace `wildframe-production` (staging: `wildframe-staging` / `wildframe-staging`). Prefer the **Rollback** GitHub workflow; see [docs/runbooks/rollback.md](runbooks/rollback.md). Helm does not revert database migrations.

```bash
# Check release history
helm history wildframe-prod -n wildframe-production

# Rollback
helm rollback wildframe-prod -n wildframe-production --wait   # no revision = the previous one

# Rollback to a specific revision, with cleanup
helm rollback wildframe-prod <REVISION> --cleanup-on-fail -n wildframe-production
```

### Database Rollback

```bash
# Restore from backup
psql -U postgres -d postgres < backup.sql

# Or restore the Aurora cluster to a point in time (new cluster; see
# docs/runbooks/disaster-recovery.md)
aws rds restore-db-cluster-to-point-in-time \
  --db-cluster-identifier wildframe-production-pitr \
  --source-db-cluster-identifier wildframe-production \
  --use-latest-restorable-time
```

---

## Troubleshooting

### Common Issues

#### Pods Not Starting

```bash
# Check pod status
kubectl describe pod <pod-name> -n wildframe-production

# Check logs
kubectl logs <pod-name> -n wildframe-production

# Check events
kubectl get events -n wildframe-production --sort-by='.lastTimestamp'
```

#### High Memory Usage

```bash
# Check resource usage
kubectl top pods -n wildframe-production

# Scale up if needed
kubectl scale deployment api-gateway --replicas=5 -n wildframe-production

# Check memory limits
kubectl describe node
```

#### Database Connection Issues

```bash
# Check connectivity
telnet db.xxx.rds.amazonaws.com 5432

# Check security groups
aws ec2 describe-security-groups --filter Name=group-name,Values=wildframe-db

# Check RDS status
aws rds describe-db-instances --db-instance-identifier wildframe-prod
```

#### API Rate Limiting

```bash
# Check rate limit status
curl -I https://api.wildframe.com/health

# Adjust rate limits
kubectl set env deployment/api-gateway \
  RATE_LIMIT_REQUESTS=100 \
  -n wildframe-production
```

### Health Checks

```bash
# Process liveness
curl https://api.wildframe.com/health

# Service readiness (dependency check)
curl -i https://api.wildframe.com/ready

# Database
kubectl exec -it <pod-name> -n wildframe-production -- psql -c "SELECT 1"

# Cache
kubectl exec -it <pod-name> -n wildframe-production -- redis-cli ping

# External API
curl -I https://api.wildframe.com/api/content
```

---

**Last Updated**: September 7, 2026