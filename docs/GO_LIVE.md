# Go-Live Runbook

Everything code-side is ready. What separates dev from production is
infrastructure that requires **your** accounts and credentials. This is the
exact order to go live.

## 0. What is already automated (no action needed)

- CI/CD: lint + 15 service test suites + SDK + frontend + Docker build smoke +
  Trivy and Semgrep on every PR; images build & push on main; deploys gated on
  the environment secret `AWS_DEPLOY_ROLE_ARN` and the environment variables listed in
  `DEPLOYMENT_GUIDE.md`, "Pipeline".
- TLS everywhere, strict CORS allow-list, TrustedHost production gate,
  CSP at runtime, NIST password policy, JWT rotation + step-up reauth,
  playback concurrency with idle reaping, HttpOnly refresh cookies.
- `deployments/docker-compose.dev.yml`: every service has
  `restart: unless-stopped` and health-gated `depends_on`, so a rebooted host
  brings the whole stack back by itself.

## 1. AWS account + Terraform (P0)

```bash
cd infrastructure/terraform
# one-time remote state (isolated from app runtime, see issue #413):
terraform init -backend-config="bucket=wildframe-tfstate" ...
terraform plan -var-file=production.tfvars   # review
terraform apply                              # VPC, EKS, RDS, ElastiCache, S3+CF
```

You need: an AWS account, an IAM role for CI
(`AWS_DEPLOY_ROLE_ARN`, a secret in each GitHub environment), and a Route53
zone (or Cloudflare DNS as the Terraform assumes).

**Kubernetes version.** Terraform creates EKS 1.35 (nodes on Amazon Linux
2023). 1.35 is in standard support until 2027-03-27; after that it costs $0.60
instead of $0.10 per cluster hour. It is the default, not 1.36, because the CI
scanner (checkov 3.4.15, `CKV_AWS_339`) knows versions only up to 1.35 and its
rule stays on.

**Before the first apply, and before 2027-03-27 at the latest:** raise checkov
to a release that knows 1.36, then set `kubernetes_version` to `1.36`, so
nothing is launched on a version with weeks of standard support left. After
that, raise the version once a year, check `vpc_cni_addon_versions`, and move
kubectl and Helm in the workflows with it.

**Before the chart.** Kafka topics are `kafka.strimzi.io/v1` resources: install a Strimzi
operator of 1.0 or later (tested by Strimzi on Kubernetes 1.30 to 1.36). The chart's Ingress defaults to
the `nginx` class; ingress-nginx was retired in March 2026, so choose a
maintained controller.

## 2. Secrets (P0)

Set in AWS Secrets Manager and wire to EKS (ExternalSecrets or SSM):

- the application secrets listed in
  [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) "Runtime secrets", including
  `JWT_PRIVATE_KEY`, `MFA_ENCRYPTION_KEY` and `REDIS_URL`
- Postgres master password (RDS-managed)
- `STRIPE_API_KEY` / `STRIPE_WEBHOOK_SECRET` (live mode)
- SMTP/notification creds

The owner's steps are in [`oner-task.md`](../oner-task.md).

CI already refuses images built with dev defaults; services refuse to boot in
`ENVIRONMENT=production` with known-insecure secrets.

## 3. Database schema (P0)

Schemas are applied by Alembic. The Helm migration Job runs `alembic upgrade head`
per service before the workloads start; a fresh production database needs nothing
else. Do not run `scripts/init_schemas.py` against production. A database that was
already built by it is adopted once with `alembic stamp 0001`
(see [runbooks/database-migrations.md](runbooks/database-migrations.md)).

## 4. DNS + TLS (P0)

- Point `wildframe.com` / `api.wildframe.com` at Cloudflare/ALB.
- ACM certs for both hostnames (Terraform includes them).
- Set frontend env `NEXT_PUBLIC_API_URL=https://api.wildframe.com` at build.
- Backend `CORS_ALLOWED_ORIGINS=["https://wildframe.com"]`,
  `TRUSTED_HOSTS=["wildframe.com","api.wildframe.com"]`,
  `ENVIRONMENT=production`.

## 5. First deploy (P0)

```bash
git push origin main          # images build & push
# Deploy Staging runs automatically; verify, then approve Deploy Production
```

A deploy job is skipped, and says so, until its environment has every value it needs.

## 6. Post-deploy verification (P0)

- `https://api.wildframe.com/health` per service → 200
- Register a real user, log in, play a title, check admin console
- Stripe test webhook → 200 in billing logs
- Grafana: dashboards populated; alert route fires to your email/Slack

## Network policy (check on the first staging deployment)

The chart denies all traffic except what `templates/networkpolicy.yaml` opens.
The rules were tried on a single-node k3s cluster (its built-in kube-router
enforcer, stand-in pods, production values). They have not run on EKS.

Before deploying:

1. Enforcement: Terraform sets `enableNetworkPolicy: "true"` on the VPC CNI
   add-on. It runs in the CNI's standard mode, so a new pod is unrestricted for
   the moment before its rules are in place. Before the first apply, check the
   add-on versions for your cluster version with
   `aws eks describe-addon-versions --addon-name vpc-cni` (and
   `eks-pod-identity-agent`, which you then pin in
   `pod_identity_agent_addon_version`; unset, EKS picks its default).
2. Staging and production values set `networkPolicy.enforced`: PostgreSQL and
   Redis must then be outside the cluster, with `external.postgres.enabled` and
   `external.redis.enabled` true and their `cidrs` set to the VPC range
   (likewise `external.kafka` / `external.elasticsearch` if those are managed).
   Point `infra.postgresHost` and `infra.redisHost` at them. `helm template`
   fails if a range is missing.
3. Kafka or Elasticsearch run inside the namespace need their own ingress and
   egress policies: the default deny covers their pods too.
4. `ingress.loadBalancerCidrs` must be the subnets of the load balancer in front
   of the gateway.
5. Terraform installs the Pod Identity agent and associates roles with the
   media-pipeline and uploads-service accounts in `wildframe-<environment>`.
   It does not create the uploads bucket: create `uploads_bucket_name` (default
   `wildframe-uploads`) or point it and `S3_BUCKET` at an existing one; a
   bucket encrypted with your own KMS key also needs that key's permissions on
   the role. Leave `S3_ACCESS_KEY_ID` unset so the role is used. media-pipeline
   does not install boto3 yet, which its cache invalidation needs. The
   instance metadata address stays closed to pods.
6. Prometheus must run in the `monitoring` namespace (`monitoringNamespace`).

After deploying to staging (`NS=wildframe-staging`; `wget` or a Python one-liner
from inside the named pod):

| From | To | Expected |
|---|---|---|
| all deployments | `kubectl rollout status` | ready (probes pass) |
| streaming-service | `http://content-service:8000/health` | answers |
| auth-service | `http://content-service:8000/health` | times out |
| billing-service | `https://api.stripe.com` | answers |
| content-service | `https://api.stripe.com` | times out |
| billing-service | `http://169.254.169.254/` | times out |
| notification-service | the SMTP host and port | connects |
| Prometheus | targets page | all services up |
| outside | the public `/api/v1/content` | answers |

## 7. Before announcing (P1)

- CloudTrail + GuardDuty verified (#415/#410), ECR scan-on-push (#412)
- S3 media bucket versioning (#411), RDS PITR confirmed by a restore drill
- Branch protection + CODEOWNERS active (#401/#402)
- Load test the streaming path; confirm `MAX_ACTIVE_SESSIONS` sizing

## The honest short version

Code: done. CI: done. What only you can provide: **an AWS account with
billing, a domain, and Stripe live keys.** Wire those into step 1–2 and the
existing pipeline takes it from there.
