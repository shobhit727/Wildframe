# Wildframe Deployment Guide

## Scope

This document describes the current GitHub Actions → GHCR → AWS EKS deployment path.

Wildframe is **not production-ready by default**. The workflow assumes that the AWS infrastructure, EKS clusters, PostgreSQL, Redis, Kafka, Elasticsearch, DNS/TLS, and required GitHub environments already exist and are correctly configured.

### Dev TLS and Kafka trust material

Production TLS is terminated by your ingress/load balancer and is not managed
by this repository. **Development** TLS is a separate, self-contained path:
`scripts/generate-dev-certs.sh` mints a self-signed cert/key under
`apps/web/certificates/` (never committed) and also emits everything the local
Kafka brokers need to come up with TLS:

- `kafka-keystore.pem` — Kafka PEM keystore (private key and certificate
  concatenated into one file, which is what Kafka's PEM keystore format
  requires)
- `kafka-truststore.pem` — Kafka PEM truststore (the certificate alone)
- `kafka_keystore_password` and `kafka_key_password` — the two broker password
  files. `cp-kafka` reads these from **files**, not environment variables, which
  is why the password files are generated rather than only exported.

The script is idempotent and self-repairing: it skips regeneration when the web
certs already exist but still ensures the Kafka PEM bundle and the password
files are present, so it converges from any of the three partially-generated
states (nothing, web certs only, web certs + Kafka PEMs but no passwords).

The `Security Scan` job runs it before Trivy, and the Playwright config runs it
before the E2E suite, so both work from a clean checkout with no manual step.

## Pipeline

```text
Pull request
    |
    +--> lint / type-check / tests / Helm lint / Docker build smoke / Trivy + Semgrep

push main
    |
    +--> build 15 backend images + web-app, tagged sha-<commit>, push to GHCR
    +--> scan-images: Trivy on each PUSHED image (CRITICAL/HIGH with a fix fails)
    +--> Deploy Staging          (environment: staging)
    |      migrations (gated, no-op until Alembic) -> helm upgrade --atomic --wait
    |      -> rollout + endpoint checks -> scripts/deploy/smoke.sh
    |      any failure after the upgrade: helm rollback to the prior revision
    +--> Deploy Production       (environment: production = manual approval)
           same steps, then scripts/deploy/watch-prometheus.sh for 10 minutes;
           breach or failure: helm rollback to the prior revision, job red
```

There is no `develop` branch; staging deploys from `main`. Both deploy jobs use
`concurrency` groups `deploy-staging` / `deploy-production` with
`cancel-in-progress: false`, so deploys queue and are never cancelled mid-flight
(the workflow-level group cancels pull-request runs only). A deploy for a commit
that is no longer the head of `main` is refused as "superseded".

**A deploy that is not configured does not look like a success.** If the
environment's secrets/variables below are missing, the job logs a warning,
writes `NOT DEPLOYED` plus the missing names to the run summary, sets
`deployed=false`, and Production is skipped (no approval is requested for
nothing).

### Environment secrets and variables (names only)

Create the GitHub environments `staging` and `production` and set, in **each**:

| Name | Kind | Purpose |
|---|---|---|
| `AWS_DEPLOY_ROLE_ARN` | secret | IAM role assumed through GitHub OIDC; per environment so staging cannot touch production |
| `EKS_CLUSTER_NAME` | variable | cluster to deploy to |
| `SMOKE_BASE_URL` | variable | public base URL the smoke test calls (ingress, `/api` only) |
| `AWS_REGION` | variable, optional | defaults to `us-east-1` |
| `PROMETHEUS_URL` | variable, production only | Prometheus the watch queries; **required**, deploy is NOT DEPLOYED without it |
| `PROMETHEUS_TOKEN` | secret, optional | bearer token for that Prometheus |
| `PROM_SELECTOR` | variable, optional | label matchers, e.g. `namespace="wildframe-production"` |
| `WATCH_MINUTES` | variable, optional | watch window, default 10 |

Production's required reviewers are the approval step. The previous repo-level
`vars.AWS_DEPLOY_ROLE_ARN` is no longer read.

### Service-to-service traffic

Services call each other on `http://<service>:8000` (the Service port). The
namespace denies traffic by default: a new call needs an entry in `$calls` in
`templates/networkpolicy.yaml`, and
`tests/contract/test_network_policy_calls.py` fails until it has one.

### Smoke test

`scripts/deploy/smoke.sh` (replaces the old placeholder) checks gateway
`/health` and `/ready` (through a `kubectl port-forward`, since the ingress only
exposes `/api`), `GET /api/v1/genres`, `GET /api/v1/content`, and that
`GET /api/v1/auth/me` without a token is 401/403. It is read-only and runs every
check before failing. Run it by hand with `SMOKE_BASE_URL=... scripts/deploy/smoke.sh`.

### Rollout watch and automatic rollback

`scripts/deploy/watch-prometheus.sh` samples `http_requests_total` and
`http_request_duration_seconds_bucket` (the metrics the alert rules use). It
fails after 3 consecutive bad samples (5xx ratio > 2% or p95 > 1.5 s, with at
least 0.2 req/s so an idle system is not judged), or if Prometheus cannot be
queried. Thresholds are env vars in the script header. The deploy then runs
`helm rollback` to the revision recorded before the upgrade. Manual rollback:
the **Rollback** workflow, runbook: [runbooks/rollback.md](runbooks/rollback.md).

### Migrations

`scripts/deploy/migrate.sh` runs as its own step before the app rollout, with
the chart's migration hook switched off for the upgrade. Until a
`services/*/alembic.ini` exists (#1137) it prints `SKIPPED` and does nothing, so
**no schema change is applied by the pipeline today**. Helm rollback never
reverts a migration; keep migrations backward compatible.

### What has not been verified

None of this has run against a real cluster, registry or Prometheus: it was
written and tested without deployment infrastructure. Tests prove the workflow
structure and the scripts' exit codes against fake servers only. The web-app
image is built and scanned but the chart has no web Deployment (#1275 item 4,
#1124), so the frontend is not deployed.

## CI Pipeline Details (18 jobs, several matrixed)

`.github/workflows/ci-cd.yml` defines **18 jobs**. `backend-test`,
`docker-build-smoke`, `build-images` and `backend-lint` fan out over a
**15-service** matrix.

| Job | Tools |
|---|---|
| `lockfile-integrity` | declared dependency floors vs. the lockfiles |
| `supply-chain-guard` | `verify-supply-chain.py` (action pinning, scanner suppressions) + 4 unit tests |
| `backend-lint` | ruff, black, mypy |
| `helm-lint` | helm lint + default/staging/production rendering + chart policy tests |
| `backend-test` | pytest + pytest-cov, 15-service matrix |
| `backend-sdk-test` | pytest over `packages/sdk` |
| `backend-route-contract` | pytest (`tests/contract`, 84 tests across 12 files) |
| `compose-smoke` | the dev stack, real health probes |
| `frontend-ci` | ESLint, tsc, vitest, production build |
| `frontend-e2e` | Playwright — 122 tests across 10 files, 15 routes (blocking) |
| `docker-build-smoke`, `docker-build-frontend-smoke` | Docker |
| `security-scan` | Trivy, Semgrep, CodeQL |
| `build-images`, `build-frontend` | push to GHCR |
| `deploy-staging`, `deploy-production` | requires AWS OIDC + environment secrets |

> **There is no `Integration` job.** `tests/integration/` (110 tests) runs only
> when invoked explicitly against a live stack. Any table listing an
> "Integration" CI stage is wrong.

Per-service coverage is enforced at an **85% floor**
(`--cov-fail-under="${COVERAGE_FLOOR:-85}"`).

**Total time**: ~15-20 minutes

### CI Pipeline Commands (reference)

```bash
# Backend lint
ruff check services/
black --check services/
mypy services/*/app --config-file pyproject.toml

# Frontend lint
cd apps/web && npm run lint

# Backend unit tests (per service)
for svc in services/*/; do
  (cd "$svc" && pytest tests --asyncio-mode=auto) || exit 1
done

# Frontend unit tests
cd apps/web && npx vitest run

# Integration tests (needs docker compose stack)
poetry run pytest tests/integration -q

# Contract tests
pytest tests/contract -q

# Frontend E2E tests
cd apps/web && npx playwright test --reporter=github

# Security scan
trivy fs --severity HIGH,CRITICAL .

# Helm lint
helm lint infrastructure/helm/wildframe
```

## GitHub configuration

Create GitHub Environments named `staging` and `production` and set the per-environment secrets and variables listed under "Environment secrets and variables" in the Pipeline section above.

`WILDFRAME_JWT_SECRET` and `WILDFRAME_POSTGRES_PASSWORD` are not read by the workflow. They are only shell variables used in the manual `kubectl create secret` command in the "Runtime secrets" section below.

For production, configure required reviewers on the `production` Environment. The deployment job itself is not an approval mechanism; GitHub Environment protection is.

## AWS OIDC

The deployment workflow uses `aws-actions/configure-aws-credentials` with `role-to-assume`. Do not add long-lived `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY` credentials to the repository.

The IAM role must trust GitHub's OIDC provider and restrict the `sub` claim to this repository and the intended branch/environment.

## Container images

Each backend service is built from:

```text
services/<service>/Dockerfile
```

The frontend is built from:

```text
apps/web/Dockerfile
```

Images are published to:

```text
ghcr.io/<owner>/<repo>/<service>
```

where `<owner>/<repo>` is `${{ github.repository }}` — CI builds the image path
as `${{ env.REGISTRY }}/${{ env.IMAGE_NAME }}/<service>` rather than hardcoding
an account name. For this repository that currently resolves to
`ghcr.io/shobhit727/Wildframe/<service>`, which is also the `repository` value
in `infrastructure/helm/wildframe/values.yaml`. The frontend image is published
as `ghcr.io/<owner>/<repo>/web-app`.

The deployment uses the immutable tag:

```text
sha-<GITHUB_SHA>
```

This prevents a deployment from silently changing because a mutable `latest` tag was overwritten.

## Kubernetes deployment

Helm chart:

```text
infrastructure/helm/wildframe
```

Staging:

```text
Cluster: wildframe-staging
Namespace: wildframe-staging
Values: infrastructure/helm/values-staging.yaml
```

Production:

```text
Cluster: wildframe-production
Namespace: wildframe-production
Values: infrastructure/helm/values-production.yaml
```

The workflow runs:

```bash
# Deploy the exact image produced by the current GitHub Actions run.
helm upgrade --install wildframe-prod infrastructure/helm/wildframe \
  -f infrastructure/helm/values-production.yaml \
  --namespace wildframe-production \
  --create-namespace \
  --set-string image.tag="sha-${GITHUB_SHA}" \
  --set-string imagePullSecrets[0].name=ghcr-pull \
  --set migration.enabled=false \
  --atomic --wait --timeout 15m
```

`--atomic` causes Helm to roll back if the upgrade fails.

## Runtime secrets

The Helm chart does not store the real JWT or PostgreSQL credentials in Git.

The deployment contract is a Kubernetes Secret named `wildframe-runtime` containing:

```text
JWT_SECRET_KEY
JWT_PRIVATE_KEY
MFA_ENCRYPTION_KEY
PLAYBACK_URL_SIGNING_SECRET
POSTGRES_PASSWORD
SEARCH_CURSOR_SECRET
METRICS_TOKEN
STRIPE_API_KEY
STRIPE_WEBHOOK_SECRET
REDIS_URL            (production only: rediss://:<token>@host:6379/0)
```

(`JWT_SECRET_KEY` is a legacy value, kept only because services still validate
it at startup; token signing uses `JWT_PRIVATE_KEY`, see "Rotating JWT signing
keys" below. Every setting is listed in [ENV_REFERENCE.md](ENV_REFERENCE.md).)

The deployment workflow must create/update that secret from GitHub Environment secrets before running Helm.

### Redis AUTH and TLS (production)

ElastiCache runs with TLS required and an AUTH token. Terraform generates the token (`random_password.redis_auth`) and writes it, with the full URL, to the Secrets Manager secret named by the `redis_secret_name` output (JSON keys `REDIS_AUTH_TOKEN` and `REDIS_URL`; the URL has the form `rediss://:<token>@<primary endpoint>:6379/0`). The Helm chart reads `REDIS_URL` from the `wildframe-runtime` Secret (`secrets.redisUrlKey: REDIS_URL` in `values-production.yaml`), so the deployment Secret must contain a `REDIS_URL` key.

Owner actions (BLOCKED: no AWS access yet): after the first `terraform apply`, copy the `REDIS_URL` value from that secret into `wildframe-runtime` (ExternalSecrets or the manual `kubectl create secret` step above), then deploy. Pods without the key fail to start (fail closed); there is no plaintext fallback in production. The token is in Terraform state (it is `sensitive` and never an output), so the state bucket's KMS encryption and access list are what protect it; this belongs in `docs/runbooks/terraform-state-migration.md` (PR #1312) when that lands: the per-env state move carries this secret with it.

**Rotating the token, including after a leak.** `ROTATE` alone does not revoke
anything: ElastiCache keeps accepting the previous token until a `SET`
([AWS: Authenticating with the Redis AUTH command](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/auth.html)).
Do all three steps; after a leak, do them back to back.

1. `terraform taint random_password.redis_auth`, then `terraform apply`. This
   applies the new token with `ROTATE`: old and new both work.
2. Copy the new `REDIS_URL` into `wildframe-runtime` (patch that key, see
   "Rotating runtime secrets") and restart every Deployment that uses Redis.
   Wait for the rollout to finish.
3. Revoke the old token by setting the same new token with `SET`
   (`REDIS_AUTH_TOKEN` in the Secrets Manager secret):

   ```bash
   aws elasticache modify-replication-group \
     --replication-group-id wildframe-production \
     --auth-token "$NEW_REDIS_AUTH_TOKEN" \
     --auth-token-update-strategy SET --apply-immediately
   ```

**Adding AUTH to a group that has none.** Apply with `ROTATE` first (clients
with and without the token are both accepted), move every client to the new
`REDIS_URL`, then run the `SET` command above. Until `SET`, unauthenticated
connections still work. A group with transit encryption off needs
`transit_encryption_mode = "preferred"` first, and changing
`transit_encryption_enabled` itself forces replacement (not an issue for a new
stack).

Do not commit real credentials to `values.yaml`, `values-staging.yaml`, `values-production.yaml`, or any Markdown file.

### Redis memory and logouts

The list of logged-out tokens lives in Redis, so it runs with `noeviction`: at
100% memory writes are refused (logout answers `503`, sign-in limits refuse).
Terraform alarms at 70% (`aws_cloudwatch_metric_alarm.redis_memory`); set
`redis_alarm_actions` to SNS topic ARNs so that someone is told. When it fires,
use a larger `redis_node_type`, or give the list its own Redis through
`REVOCATION_REDIS_URL` on every service.

### Key requirements and consumers

| Key | Consumed by | Requirements |
| --- | --- | --- |
| `JWT_SECRET_KEY` | all services (legacy) | >= 32 chars, not a known-insecure value; not used to sign or verify tokens |
| `POSTGRES_PASSWORD` | all services | must match the database deployment |
| `SEARCH_CURSOR_SECRET` | `search-service` only | >= 32 chars, not a known-insecure value |
| `METRICS_TOKEN` | all services (`/metrics` guard) | high-entropy random value (e.g. `openssl rand -hex 32`); the cluster Prometheus must send the same value |
| `MFA_ENCRYPTION_KEY` | `auth-service` only | >= 32 chars, differs from `JWT_SECRET_KEY`; keep a copy, losing it makes stored MFA secrets unreadable |

`SEARCH_CURSOR_SECRET` signs the search pagination cursor. It is deliberately a
**separate key** from `JWT_SECRET_KEY`: the two have different lifecycles, and
sharing one key would mean rotating either silently invalidates the other.

`search-service` validates this key at startup whenever `ENVIRONMENT` is not
`development`. If it is missing, too short, or a known-insecure value, the pod
fails validation and crash-loops. The chart injects it into `search-service`
only, so the other 14 services are unaffected if the key is absent — but
`search-service` will not start. A `secretKeyRef` pointing at a key that does
not exist is a hard container-start failure, not a silent empty value.

The dev default `dev-cursor-secret-change-in-production-min-32-bytes` is on the
service's known-insecure list. It satisfies the length check and is still
rejected — this is why a placeholder that looks strong enough is not safe to
copy into a real environment.

`METRICS_TOKEN` is the bearer token every service's `/metrics` endpoint
requires. The chart sets `ENVIRONMENT=production` on every service unless a
service overrides it. In that mode, a request without
`Authorization: Bearer <METRICS_TOKEN>` gets a 401, and so does every request
when the token is unset. The chart injects it from `secrets.existingSecret`
under the key named by `secrets.metricsTokenKey` (default `METRICS_TOKEN`). A
production render fails if `secrets.metricsTokenKey` is empty. As with the
other keys, a Secret that lacks the key stops every pod from starting. Seed it
before the first deploy (or before upgrading to a chart that injects it), and
give the cluster Prometheus the same value: see `docs/MONITORING.md`
("Kubernetes scrape authentication").

### Rotating runtime secrets

The chart never rotates secrets. Rotation is an out-of-band cluster operation
against the live Secret; the key *names* stay stable, so no chart or values
change is required.

Change only the key you are rotating. Never rotate by re-running
`kubectl create secret ... | kubectl apply`: that replaces the Secret with just
the keys on the command line and drops the others (`JWT_PRIVATE_KEY`,
`MFA_ENCRYPTION_KEY`, ...).

```bash
# Generate a value that satisfies the service validator.
NEW_CURSOR_SECRET="$(openssl rand -base64 48)"

# Patch that one key; every other key stays as it is. The value goes through
# stdin so it does not appear in the process list.
printf '{"stringData":{"SEARCH_CURSOR_SECRET":"%s"}}' "$NEW_CURSOR_SECRET" |
  kubectl -n wildframe-production patch secret wildframe-runtime \
    --type merge --patch-file /dev/stdin

# secretKeyRef values are read at container start, so pods must roll to pick
# up the new value.
kubectl -n wildframe-production rollout restart deployment/search-service
kubectl -n wildframe-production rollout status deployment/search-service
```

Creating the Secret for the first time needs every key listed under
"Runtime secrets" (one `--from-literal`, or `--from-file` for the PEM key, each).

What breaks while rotating `SEARCH_CURSOR_SECRET`:

- **Only `search-service` is affected.** It is injected into that deployment alone.
- **In-flight pagination cursors are invalidated.** Any cursor a client is
  holding fails HMAC verification and the client restarts pagination. Expect a
  brief UX blip, not a security event, and no impact on stored data.
- **Issued JWTs are unaffected.** That separation is the reason this is a
  distinct key; rotating it does not sign users out.
- **Staging is independent.** It reads the same Secret name in the
  `wildframe-staging` namespace, so rotate each namespace separately.

Rotate `POSTGRES_PASSWORD` the same way (and change it in the database
first or at the same time). Do **not** treat `JWT_SECRET_KEY` as the token
signing key: access and refresh tokens are RS256 and are rotated as described
in the next section.

Rotating `METRICS_TOKEN` requires a rollout restart of every service
Deployment. Update the Prometheus credential at the same time: until both
sides agree, scrapes return 401 and the targets show as down.

### Rotating JWT signing keys (RS256 / JWKS)

Tokens are RS256. `auth-service` signs them with `JWT_PRIVATE_KEY` and
publishes the public key at `/.well-known/jwks.json`; every other service (and
the SDK verifier) fetches that JWKS and picks the key by the token's `kid`
header. No shared secret is involved in verification. The mechanism is in
`services/auth-service/app/security/jwks.py`.

| Variable | Service | Meaning |
|---|---|---|
| `JWT_PRIVATE_KEY` | auth-service | PEM PKCS#8 private key (`BEGIN PRIVATE KEY`). Required when `ENVIRONMENT` is not `development`/`test`; startup fails without it. Literal `\n` is accepted for newlines. |
| `JWT_KEY_ID` | auth-service | `kid` stamped on new tokens and on the published key (default `k1`). **Must change on every rotation.** |
| `JWT_PUBLIC_KEY` | auth-service | Optional. If set it is published *instead of* the key derived from `JWT_PRIVATE_KEY`. Leave it unset, or update it with the private key. |
| `JWT_PREVIOUS_JWKS` | auth-service | JSON list of JWK objects (or a `{"keys": [...]}` document) for retired keys that must still verify. Entries with the current `kid` are ignored. |
| `JWT_EXPIRATION_MINUTES` / `REFRESH_TOKEN_EXPIRATION_DAYS` | auth-service | Token lifetimes (defaults 15 minutes and 7 days). They set how long an old key must stay published. |

`JWT_SECRET_KEY` and `JWT_PREVIOUS_SECRETS` are **legacy** (from the removed
HS256 scheme). Changing them does not rotate or revoke any token. Two caveats:
`auth-service` still tries `JWT_SECRET_KEY` as a **decrypt-only** key for MFA
secrets written before `MFA_ENCRYPTION_KEY` was mandatory (see
`MFA_ENCRYPTION_KEY` and `MFA_ENCRYPTION_KEY_PREVIOUS` in
`docs/ENV_REFERENCE.md`), so changing it can make those old MFA secrets
undecryptable. It is never used to encrypt outside development. In production
(`ENVIRONMENT` not `development`/`test`) `auth-service` refuses to start unless
`MFA_ENCRYPTION_KEY` is set to a non-placeholder value of at least 32
characters that differs from `JWT_SECRET_KEY` (not required when
`MFA_ENABLED=false`); generate one with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`; and most other services still refuse to
start in production without a 32+ character `JWT_SECRET_KEY` even though they
no longer verify with it.

> Provisioning gap (#1271): the Helm chart currently injects only
> `JWT_SECRET_KEY` from the runtime Secret. It does not inject
> `JWT_PRIVATE_KEY`, `JWT_KEY_ID` or `JWT_PREVIOUS_JWKS`, so the steps below
> need those variables added to the `auth-service` Deployment (and the keys
> added to the `wildframe-runtime` Secret) before they apply in-cluster.

#### Planned rotation (no downtime)

Rotation never has to log anyone out as long as the old public key stays in the
JWKS until every token it signed has expired. Refresh tokens are JWTs signed
with the same key, so the old key must stay published for
`REFRESH_TOKEN_EXPIRATION_DAYS` (7 days by default), not just the 15-minute
access-token lifetime.

1. Capture the *current* public key as a JWK, from a running auth-service pod
   (it prints the key it is publishing right now):

   ```bash
   kubectl -n wildframe-production exec deploy/auth-service -- \
     python -c "from app.security.jwks import get_current_jwk; import json; print(json.dumps(get_current_jwk()))"
   ```

2. Generate the new key pair and pick a new, never-used `kid`:

   ```bash
   openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out new-jwt-key.pem
   ```

3. Update the auth-service configuration: `JWT_PRIVATE_KEY` = contents of
   `new-jwt-key.pem`, `JWT_KEY_ID` = the new kid (for example `2026-12`),
   `JWT_PREVIOUS_JWKS` = `[<JWK from step 1>]` (append to the list if one is
   already present), and remove any `JWT_PUBLIC_KEY` that belongs to the old key.
4. Roll `auth-service` (`kubectl rollout restart deployment/auth-service`).
   Environment is read at container start. New tokens carry the new `kid`;
   old tokens still verify because the JWKS now lists both keys.
5. Check the published set: `curl -s https://<auth-host>/.well-known/jwks.json`
   must list the new kid first and the old kid second.
6. Wait for old tokens to expire: `REFRESH_TOKEN_EXPIRATION_DAYS` after the
   roll (default 7 days). Verifiers cache the JWKS for 300 seconds and refetch
   once on an unknown `kid`, so no restart of other services is needed.
7. Remove the old entry from `JWT_PREVIOUS_JWKS`, roll `auth-service` again, and
   delete the old private key from every store.

Mechanism checked locally (auth-service code, development environment): a token
signed with key `2026-06` verifies after switching to key `2026-12` with the
old JWK in `JWT_PREVIOUS_JWKS`; without it the same token is rejected
(`unknown kid`); and reusing the old `kid` with a new key is rejected
(signature failure), which is why `JWT_KEY_ID` must change. A malformed
`JWT_PREVIOUS_JWKS` is ignored silently (old tokens simply stop verifying), so
check step 5 after every change. This was not dry-run on a Compose or
Kubernetes stack.

#### Emergency rotation (key compromised)

Do the planned steps but leave `JWT_PREVIOUS_JWKS` empty (do not publish the
compromised key). Every outstanding access and refresh token then fails
verification, so all users must sign in again. Expect 401s from other services
until their JWKS cache refreshes (up to 300 seconds, sooner on the unknown-`kid`
refetch). Delete the compromised private key everywhere and review the audit
trail for the exposure window.

> Provisioning gap: the deployment workflow currently does not create or update
> `wildframe-runtime`; it only creates the `ghcr-pull` image-pull secret. Until
> that is wired up, the `kubectl` command above is the actual rotation path, and
> the Secret must be seeded manually before the first deploy or every pod that
> references it will fail to start. Tracked separately from this change.

## Image pull authentication

The deployment creates a namespace-local `ghcr-pull` Docker registry secret and configures the Helm deployment to use it. The GitHub token used for this must have package read access.

If GHCR packages are made public later, the pull secret can remain; it is harmless and keeps the deployment contract consistent.

## Account mail

Before this version takes traffic ([ADR-0032](adr/0032-customer-mail.md)):

- run `alembic upgrade head` for `auth_db` and `notification_db`;
- add `MAIL_TOKEN_KEY` (32+ random characters) to the runtime Secret;
  `auth-service` does not start without it;
- set `PUBLIC_WEB_URL` (https) on `auth-service`, and `SMTP_HOST`, `SMTP_PORT`
  and `SMTP_FROM` on `notification-service`; put the provider's user name and
  password in the Secret and name the keys in `secrets.smtpUsernameKey` and
  `secrets.smtpPasswordKey`. `notification-service` does not start without a
  mail server over STARTTLS.

## Health and rollout verification

Every backend deployment uses `/health` for startup/liveness and `/ready` for readiness. Readiness endpoints return a non-2xx response when a required dependency is unavailable, so Kubernetes stops routing traffic to that pod without restarting it for a transient dependency outage. In billing, analytics, creators, media-pipeline, notification, recommendation, uploads and admin, `/ready` also fails when the service's tables are missing.

After Helm succeeds, CI waits for all 15 backend deployments:

```bash
# Fail the deployment if any service does not become ready.
for svc in $SERVICES; do
  kubectl rollout status "deployment/$svc" --timeout=10m
done
```

The rollout gate waits for each deployment to become ready. After the rollout gate, `scripts/deploy/smoke.sh` makes real HTTP requests (see Pipeline > Smoke test).

## Failure behavior

Deployment validation must be blocking. Do not add `continue-on-error: true` or `|| true` to deployment verification, smoke tests, rollout status, security scans, or application tests merely to make the workflow green.

If a deployment fails, inspect the workflow job logs and Kubernetes state before retrying:

```bash
# Inspect rollout state.
kubectl get deployments -n wildframe-production

# Inspect failed pods.
kubectl get pods -n wildframe-production

# Inspect recent events.
kubectl get events -n wildframe-production --sort-by=.lastTimestamp
```

## Production prerequisites

Before enabling automatic production deployment, verify:

- [ ] EKS cluster exists and is reachable by the deployment IAM role.
- [ ] GitHub OIDC trust policy is restricted to this repository/environment.
- [ ] `production` Environment requires approval.
- [ ] `AWS_DEPLOY_ROLE_ARN` environment secret and the other names in the Pipeline section are configured in both environments.
- [ ] The `wildframe-runtime` Secret is seeded in the cluster (see "Runtime secrets"); `POSTGRES_PASSWORD` in it matches the database deployment.
- [ ] `WILDFRAME_SEARCH_CURSOR_SECRET` is configured (>= 32 chars, not a known-insecure value) and present in the `wildframe-runtime` Secret.
- [ ] GHCR package access works from the cluster.
- [ ] PostgreSQL, Redis, Kafka, and Elasticsearch endpoints are configured.
- [ ] Ingress, TLS, DNS, and CDN are configured.
- [ ] Backups and restore procedures have been tested.
- [ ] Monitoring and alert routing are configured.
- [ ] Load and failure testing has been completed.

## What this guide does not claim

A green CI run proves that the repository's automated checks passed. It does **not** prove that AWS infrastructure, credentials, databases, external integrations, DNS, TLS, CDN, payments, DRM, or disaster recovery are production-ready.

## Country gate

Wildframe serves only the countries in
`infrastructure/helm/wildframe/allowed-countries.yaml`: India, the United
States, the United Kingdom, Australia and the EU member states. The countries are
grouped by region and `open_regions` says which regions are served, so removing
one name holds a region back. After a change, upgrade the release and apply
Terraform. The reasons are in
[ADR-0019](adr/0019-country-gate-closed-by-default.md). Territories with their
own country code (such as `PR`, `JE` or `RE`) are closed unless listed.

Viewers whose country is hidden will be treated differently
([ADR-0034](adr/0034-viewers-whose-country-is-hidden.md)). That is decided, not
built: the table below is what runs now.

| Layer | What it does with any other country |
|---|---|
| CloudFront (video) | 403. CloudFront serves a viewer whose location it cannot determine. |
| Load balancer web ACL (`country.tf`) | 451, including an unknown country |
| API gateway | 451 with `{"detail": {"error": "country_not_available"}}` |

Health checks and the Stripe webhook are answered from anywhere. From a closed
or unknown country, the account routes in
`services/api-gateway/app/account_routes.json` are answered too, so existing
users can manage and leave their account; add a route there only on purpose.
Countries in `blocked_countries` get nothing, account routes included.

**How the API learns the country.** An ALB adds no country header. A regional
AWS WAF web ACL has one Allow rule per open country that inserts
`x-amzn-waf-viewer-country`. A client cannot forge it: WAF overwrites a header
of that name and first blocks any request that already carries an `x-amzn-waf-`
header
([AWS documentation](https://docs.aws.amazon.com/waf/latest/developerguide/customizing-the-incoming-request.html)).
The gateway reads the header only from a `TRUSTED_PROXIES` peer, drops any client
copy of `x-viewer-country`, and sets that header for the services.

**To turn it on in production:**

1. Set `api_alb_arn` (and `web_app_origin`) and apply Terraform.
2. Check the ACL is attached to the load balancer.
3. Set `countryGate.header: x-amzn-waf-viewer-country` in the release values.

Until step 3 the gateway trusts no header and refuses every request. Do not set
it without the ACL attached.

**With Cloudflare in front** the load balancer sees Cloudflare's addresses, so
the geo match rules above would judge the wrong client. Before adding it, limit
the load balancer to Cloudflare's address ranges and either set the header to
`cf-ipcountry` or give the geo match statements a `forwarded_ip_config`.

Local development and tests set `ALLOW_UNKNOWN_COUNTRY=true`; production refuses
to start with it.

## Title licences

A studio licence says in which country (ISO 3166-1 alpha-2, or `GLOBAL`) and in
which period a title may be shown. Administrators manage them; the reasons are in
[ADR-0020](adr/0020-title-licences-decide-where-a-title-shows.md).

| Route (admin) | Use |
|---|---|
| `POST`, `GET /content/api/v1/rights/holders` | Studios and other rights holders |
| `POST /content/api/v1/rights/licenses` | One licence: title, holder, territory, `avail_start`, `avail_end` (with time zone) |
| `GET /content/api/v1/rights/licenses?content_id=` | A title's licences |
| `PUT`, `DELETE /content/api/v1/rights/licenses/{id}` | Change the period, or remove |
| `GET /content/api/v1/rights/unlicensed` | Published titles with no licence running now for a country we serve (or `GLOBAL`), hidden from every viewer under enforcement |

Enforcement is off by default. **To switch it on:**

1. The country gate (#1399) must be live: it tells the services the viewer's
   country and removes a client's own `X-Viewer-Country`.
2. Enter the licences until `/rights/unlicensed` lists nothing you want shown.
3. Playback must call `check_title_licence` (#1403) first.
4. Set `titleLicence.enforce: true` and upgrade the release.

With it on, lists, detail pages and search leave out titles with no running
licence for the viewer's country, and
`GET /content/api/v1/content/{id}/availability?country=` says whether a title may
be played. A missing or malformed country counts as unknown: only titles with a
`GLOBAL` licence show. `POST /billing/api/v1/billing/purchase` sells a title only
when it is licensed in the buyer's country: otherwise 403, also for an unknown
country (even with a `GLOBAL` licence), and 503 if content-service cannot answer.
A checkout already opened is recorded when Stripe reports the payment. Services that read the catalogue for themselves send
`X-Viewer-Country: *`; this is safe only once the country gate is live, because
the gate removes that header from client requests.

**Playback does not check licences yet.** The streaming routes do not call
`check_title_licence` (`services/streaming-service/app/core/licence.py`); do not
switch enforcement on before they do.

Creating, changing and deleting a licence, and adding a holder, are recorded in
the `content_audits` table.
