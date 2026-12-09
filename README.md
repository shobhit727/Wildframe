# Wildframe

Wildframe is a FastAPI microservices OTT streaming platform with a Next.js frontend, Docker images, Helm/Kubernetes deployment, and GitHub Actions CI/CD.

> **Status: active development. Not production-ready.**

## Current architecture

- **15 backend services:** API gateway, auth, users, content, streaming, search, recommendations, billing, analytics, notifications, media pipeline, creators, moderation, uploads, and admin.
- **Frontend:** Next.js + TypeScript in `apps/web`.
- **Shared SDK:** `packages/sdk` for events and observability.
- **Infrastructure:** Docker, Kubernetes, Helm, Terraform, PostgreSQL, Redis, Kafka, Elasticsearch, Prometheus, Grafana, Loki, and Jaeger.

## CI/CD

The authoritative pipeline is `.github/workflows/ci-cd.yml`.

### Pull requests

CI runs:

1. Ruff, Black, and mypy.
2. Helm lint plus rendering of default, staging, and production values.
3. All 15 backend service test suites.
4. SDK tests.
5. Frontend lint, type-check, tests, and production build.
6. Docker build smoke tests for **all 15 backend images and the frontend image**.
7. Trivy and Semgrep security scanning.

Test and type-check failures are blocking. The workflow does not intentionally use `continue-on-error` or `|| true` for validation steps.

### Image publishing

Pushes to `main` and `develop` publish every backend service image and the frontend image to GHCR. Images are tagged with the commit SHA and branch reference. Deployments use the immutable SHA tag rather than the Helm chart's `appVersion`.

### Kubernetes deployment

- `develop` → staging EKS cluster.
- `main` → production EKS cluster.
- Helm uses `--atomic` and waits for every service deployment to become ready.
- Deployment verification checks `/health` for every backend service from inside the cluster.
- AWS authentication uses GitHub Actions OIDC; long-lived AWS access keys are not used by the deployment workflow.
- GHCR pull credentials are provisioned into the target namespace by the deployment job.

Production and staging deployment require GitHub environment secrets:

- `AWS_DEPLOY_ROLE_ARN` — IAM role trusted by GitHub's OIDC provider.
- `WILDFRAME_JWT_SECRET` — runtime JWT signing secret.
- `WILDFRAME_POSTGRES_PASSWORD` — database password matching the target PostgreSQL deployment.

Production should also use GitHub Environment protection rules for human approval before deployment.

## Docker

Every backend service has its own Dockerfile under `services/<service>/Dockerfile`. The frontend uses `apps/web/Dockerfile`.

Build an individual backend image locally:

```bash
# Build one service from the repository root.
docker build -f services/auth-service/Dockerfile -t wildframe/auth-service:dev .
```

Build the frontend:

```bash
# Build the Next.js production image from the repository root.
docker build -f apps/web/Dockerfile -t wildframe/web:dev .
```

`.dockerignore` is tracked and applies to both builds. It keeps the build
context at roughly **17 MB** instead of **2.7 GB**, which is what makes these
repository-root builds practical; without it every build uploads the whole
checkout, including `node_modules` and image/tensor artifacts.

## Local development

Prerequisites:

- Docker and Docker Compose
- Python 3.13
- Node.js 20.9+ (Next.js 16's minimum; CI uses 24)
- Poetry 2.4.1 (the version CI installs — see `POETRY_VERSION` in `.github/workflows/ci-cd.yml`)

Prepare development certificates and bind-mounted credentials **before**
starting Compose. The script is idempotent and creates the TLS pair, Kafka
PEM bundle/password files, and Prometheus metrics token:

```bash
bash scripts/generate-dev-certs.sh
```

Start the development stack:

```bash
# Start local infrastructure and application containers.
docker compose -f deployments/docker-compose.dev.yml up -d
```

Then bootstrap schemas and demo data (there is no migration framework —
tables are created from the SQLAlchemy models):

```bash
# Create all tables for the 14 app services (idempotent). Also adds any
# column the models declare that an existing table lacks, so re-run it after
# changing a model rather than writing ALTER TABLE by hand.
python scripts/init_schemas.py

# Seed genres, movies, series, an SVOD subscription and a demo admin user.
# Credentials are env-driven; if WILDFRAME_DEMO_PASSWORD is not set a random password is generated and printed once.
WILDFRAME_DEMO_EMAIL=demo@wildframe.com WILDFRAME_DEMO_PASSWORD='<choose-a-strong-password>' python scripts/seed_demo.py
# → log in at https://localhost:3000/login with the email/password from your environment
```

Seeding refuses when `ENVIRONMENT=production` or `DATABASE_URL` points outside disposable hosts
(`localhost`, `127.0.0.1`, `postgres`) unless `DEV_SEED_ALLOWED=true`.

Everything is TLS on the host: the Caddy proxy terminates HTTPS for every
service port (`https://localhost:8000` = gateway, `:8001` auth, …) and the
Next.js dev server serves `https://localhost:3000` with a locally-generated
self-signed cert (`apps/web/certificates/` — never committed; run
`bash scripts/generate-dev-certs.sh` before `docker compose up` or `npm run dev`).
That one script also emits the Kafka TLS bundles (`kafka-keystore.pem`,
`kafka-truststore.pem`) and the two broker password files, and is idempotent
across partially-generated states.
The cert carries SANs for `localhost`, both loopback addresses, and this
host's own global-scope addresses, discovered when the script runs — so
phones/devices on the LAN can hit `https://<this-host's-IP>:<port>` directly;
a plain-HTTP mirror of the gateway also exists at `http://localhost:8080` for
tooling that cannot trust self-signed certs. Re-run
`bash scripts/generate-dev-certs.sh` after changing networks (delete the
existing pair first — the script will not overwrite it).

### If the dev stack fails on first start

Three failure modes observed on a real first boot (2026-11-10). All are
ordering problems, and the order that works is `bash
scripts/generate-dev-certs.sh` **before** the first `docker compose up`:

- **Kafka restart-loops with bash errors** (`$'\r': command not found`,
  `umask: 077: octal number out of range`) — run
  `docker logs deployments-kafka-1 --tail 30` to see them. The commit blob is
  LF, but a Windows checkout with `core.autocrlf=true` wrote CRLF into the
  working-tree copy of `deployments/kafka-entrypoint.sh` (and the cert
  script), and the CRLF file was bind-mounted into the container — bash
  refuses CRLF scripts on every platform. The repo now pins `*.sh` to LF
  via `.gitattributes` (`text eol=lf`), which overrides any developer's
  `core.autocrlf` on the next checkout; if a working-tree script still
  arrives with CRLF endings, convert it in place with
  `sed -i 's/\r$//' <path>`.
- **Prometheus will not start: `error mounting ... metrics_bearer_token
  ... not a directory`.** If the token file did not exist when the container
  first started, Docker materialized the bind-mount *source* as a directory,
  so the real file can never replace it. Fix in order: delete the
  `infrastructure/prometheus/metrics_bearer_token` directory,
  `docker stop deployments-prometheus-1`, run the cert script (it writes the
  token), then `docker compose -f deployments/docker-compose.dev.yml up -d
  --force-recreate prometheus`.
- **Grafana/Caddy churn or missing host ports** — same root cause: the certs
  were absent at first mount. Generate them and recreate the containers.

Be aware that a stack "up and healthy" per `docker compose ps` can still be
wrong: healthy services have been seen while every real route 500'd. Probe a
real endpoint, not `/health` (`/openapi.json`, or the frontend landing page
via `curl -sk https://localhost:3000/`).

For the full getting-started walkthrough (ports, demo data, troubleshooting), see
`docs/QUICKSTART.md` — the one quick-start guide. For service-specific
development, see `docs/DEVELOPMENT.md`.

## Testing

The CI workflow is the primary reproducible validation environment. For local testing, see:

- **`HOW_TO_RUN_TESTS.md`** — the canonical source for commands *and* test counts.
- `docs/TEST_GUIDE.md` — how to write and debug tests, and the test stack's shape.

The old root `TESTING_GUIDE.md` and `TEST_GUIDE.md` were merged into
`HOW_TO_RUN_TESTS.md` and removed in December 2026.

### Backend Unit Tests

Backend unit/route tests run per service (a combined `pytest services/` sweep
from the repo root breaks on shadowed `app.*` imports). **6,943 collected
across the 15 services** as of 2026-10-14 — see `HOW_TO_RUN_TESTS.md` for the
per-service table and for the one suite that does not currently parse:

```bash
for svc in services/*/; do
  (cd "$svc" && PYTHONPATH="$PWD" pytest tests --asyncio-mode=auto) || exit 1
done
```

`PYTHONPATH="$PWD"` is what CI sets and what `auth-service`,
`content-service` and `streaming-service` need; without it pytest resolves
imports against the wrong path.

Shared SDK tests (**795**) span the SDK's test directories and run from the repo
root:

```bash
PYTHONPATH="$PWD/packages/sdk" python -m pytest -c pyproject.toml \
  packages/sdk/tests/ \
  packages/sdk/wildframe_compliance/tests/ \
  packages/sdk/wildframe_events/tests/ \
  packages/sdk/wildframe_observability/tests/ \
  --asyncio-mode=auto
```

CI enforces an **85% per-service coverage floor**
(`--cov-fail-under="${COVERAGE_FLOOR:-85}"`) and fails the build below it.

### Integration Tests

The repo also ships a live-stack integration suite (`tests/integration/`, 110
tests) that exercises the full HTTPS stack — auth token lifecycle, gateway
rate limiting, cross-service authorization/audience verification, billing
webhook idempotency, health/readiness, and pipeline idempotency. It needs the
compose stack up (skips itself when down) and is intentionally excluded from
the CI unit matrix:

```bash
poetry run pytest tests/integration -q    # ~12 min
```

### Contract Tests

**84 tests across 12 files**, blocking in the `backend-route-contract` CI job:

```bash
pytest tests/contract -q
```

It starts with route drift — frontend API paths must resolve to registered
backend routes — but also enforces that no service verifies JWTs with a shared
secret, that no private key is committed, and several compose/metrics/policy
invariants. All 84 pass.

### Frontend Tests

```bash
cd apps/web

# Unit tests (Vitest) — 866 tests across 46 files
npm run test

# E2E tests (Playwright)
npm run dev              # Terminal 1
npx playwright test      # Terminal 2
```

### Playwright E2E Tests

The `frontend-e2e` CI job is **blocking**.

**Test Suites:** 10 spec files (`apps/web/e2e/`)
- `auth.spec.ts` — login, signup, protected-route redirects
- `home.spec.ts`, `browse.spec.ts` — landing and catalogue
- `watch.spec.ts` — playback: movie, series, seasons/episodes
- `account.spec.ts`, `my-list.spec.ts` — account and My List
- `billing.spec.ts` — subscription page
- `creator.spec.ts` — creator pages
- `admin.spec.ts` — admin console and its sub-routes

**Run locally:**
```bash
# Terminal 1: Start the frontend dev server
npm run dev

# Terminal 2: Run Playwright tests
npx playwright install --with-deps chromium   # first run only
npx playwright test
```

**Run in CI:**
```bash
npx playwright test --reporter=github
```

**Test count:** **122 tests across 10 spec files**, covering **15 routes**.
Dev TLS material comes from `scripts/generate-dev-certs.sh`, which the
Playwright config runs automatically.

### CI Test Commands (reference)

```bash
# Backend unit tests (per service)
for svc in services/*/; do
  (cd "$svc" && pytest tests --asyncio-mode=auto) || exit 1
done

# Frontend unit tests
cd apps/web && npx vitest run

# Frontend E2E tests
cd apps/web && npx playwright test

# Integration tests (needs docker compose stack)
poetry run pytest tests/integration -q

# Contract tests
pytest tests/contract -q
```

Avoid treating old completion reports as current test evidence. CI results from the current commit are authoritative.

## Documentation source of truth

Historical completion summaries and audit snapshots live in `docs/archive/`, each marked as a historical snapshot. They are retained for project history and are not a current release declaration. There is one getting-started guide (`docs/QUICKSTART.md`) and one testing guide (`HOW_TO_RUN_TESTS.md`).

For current information, start with:

- `README.md` — current project status and architecture.
- `STATUS.md` — current implementation status.
- `DOCS_INDEX.md` — index of every `.md` file in the repo with summaries.
- `docs/INDEX.md` — documentation index.
- `docs/DEPLOYMENT_GUIDE.md` — deployment architecture and requirements.
- `docs/OPERATIONS.md` — operational procedures.
- `SECURITY.md` — vulnerability reporting policy.
- `PROJECT_MEMORY/` — engineering backlog, bugs, risks, and technical debt.

## Known production gaps

Wildframe is not production-ready yet. Major remaining work includes:

- production secrets and database credential lifecycle;
- load and capacity testing;
- DRM for protected media;
- complete observability sink/dashboard wiring;
- production ingress, TLS, DNS, CDN, and external media delivery;
- disaster recovery, backups, restore testing, and operational runbooks;
- payment-provider production configuration and compliance work;
- final AWS/EKS hardening and environment-specific configuration.

## Security

Do not report vulnerabilities through public GitHub issues or pull requests. See `SECURITY.md` for the private reporting process.

## License

Proprietary — Wildframe Platform.
