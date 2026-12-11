# Disaster recovery runbook

Closes #1281 and the backup/restore part of #1264. Owner decision: **RPO 15 min, RTO 4 h, cross-region.**

Terraform that backs this runbook: `infrastructure/terraform/dr.tf` (cross-region copies, S3 replica) and the `aws_rds_cluster.postgres` block in `main.tf` (PITR, deletion protection). The contract test is `tests/contract/test_terraform_disaster_recovery.py`.

**Status: not yet drilled.** Every duration below is an estimate. The first drill (section 7) replaces them with measured numbers; until then treat the 4 h budget as unproven.

## 1. What is protected, and how

| Store | Authoritative? | Protection | RPO achieved | Restore path |
|---|---|---|---|---|
| Aurora PostgreSQL (all 15 service DBs) | Yes | Automated backups + native PITR, retention `db_backup_retention` (default 30 d, min 7), kept even if the cluster is deleted; deletion protection outside development; hourly AWS Backup snapshot copied to the DR region (`dr_backup_retention_days`, default 35 d) | In-region PITR: ~5 min. **Cross-region: about 1 h plus copy time** (see gap below) | 4.2 / 4.3 |
| S3 media bucket | Yes (video objects) | Versioning + cross-region replication with S3 Replication Time Control (99.99 % within 15 min), KMS key in the DR region. Delete markers are not replicated, so "removed" content stays in the replica | 15 min | 4.5 |
| Redis (ElastiCache) | No | Nightly snapshot, 7 d retention (main.tf) | n/a, reconstructable | 5 |
| Kafka (Strimzi, in cluster) | No (see 5) | Topic definitions are in Helm (`kafka-topics.yaml`) | n/a, replayable from the outbox | 5 |
| Terraform state | Yes | Versioned S3 bucket + DynamoDB lock | object versions | `docs/runbooks/terraform-state-migration.md` |
| Secrets (Aurora master password) | Yes | Managed by RDS in Secrets Manager, recreated on restore | n/a | 4.4 |

### Known gap: cross-region database RPO is ~1 h, not 15 min

`aws_db_instance_automated_backups_replication` only works for RDS *instances*, not Aurora clusters, so cross-region PITR is not available for this cluster. The supported options are:

1. **Implemented here:** AWS Backup hourly snapshot copied to the DR region. Worst-case cross-region data loss is the snapshot interval plus the copy time (about 1 to 2 h). In-region loss (bad deploy, dropped table, AZ failure) is still within 15 min via PITR.
2. **Needs an owner decision (cost and a standing DR-region stack):** an Aurora Global Database with a secondary cluster in `dr_region`. Typical lag is under 1 s, which would meet 15 min cross-region. Until it is adopted, a total loss of the primary region can lose up to ~2 h of database writes. Media is unaffected.

## 2. Who to call

No on-call roster or paging tool is configured in the repo (`docs/OPERATIONS.md` lists no destinations; Alertmanager sends nowhere). The owner must fill this table before the first drill; the incident commander declares a disaster and starts the clock.

| Role | Responsibility | Name / contact (owner to fill) |
|---|---|---|
| Incident commander | Declares DR, owns the decision to fail over, keeps the timeline | |
| Infrastructure lead | Runs sections 4.1 to 4.5 | |
| Database owner | Section 4.2/4.3 and verification (6) | |
| Application lead | Helm redeploy, smoke tests (4.6) | |
| AWS Support | Restore or copy stuck; quota raises in the DR region | AWS console, Business support case severity "Production system down" |

## 3. Decide: which restore?

| Situation | Action | Section |
|---|---|---|
| Bad write, dropped table, bad migration, primary region healthy | PITR clone in the same region to just before the event | 4.2 |
| Whole primary region unavailable | Rebuild in `dr_region` from the cross-region recovery point + replicated bucket | 4.1 to 4.6 |
| Cluster deleted by mistake | PITR from the retained automated backups (`delete_automated_backups = false`), else the final snapshot `wildframe-production-final` | 4.2 |

Never restore *over* the existing cluster. Always restore to a new cluster identifier, verify, then switch traffic.

## 4. Regional failover, step by step (RTO budget)

Environment: `ENV=production`, `PRIMARY=us-east-1`, `DR=us-west-2` (the defaults of `aws_region` and `dr_region`).

| # | Step | Estimate | Cumulative |
|---|---|---|---|
| 0 | Detect, confirm the region is down, declare DR | 15 min | 0:15 |
| 4.1 | Stand up network, EKS and Redis in the DR region (Terraform) | 40 min | 0:55 |
| 4.2 | Restore Aurora from the newest recovery point | 75 min | 2:10 |
| 4.3 | Add instances, parameter groups, verify | 20 min | 2:30 |
| 4.4 | Secrets, DNS and config | 15 min | 2:45 |
| 4.5 | Point the app at the replicated media bucket | 10 min | 2:55 |
| 4.6 | Helm deploy, smoke tests, verification queries (6) | 30 min | 3:25 |
| | Buffer | 35 min | **4:00** |

Steps 4.1 and 4.2 run in parallel in practice (different people); the table is the conservative serial sum, which still fits 4 h with a 35 min buffer.

### 4.1 Infrastructure in the DR region (about 40 min)

The root module is regional. Use a **separate state key** so the DR stack never touches the primary state (see the state-migration runbook for the per-environment backend files).

```bash
cd infrastructure/terraform
terraform init -backend-config=backends/production-dr.hcl   # key: production-dr/terraform.tfstate
terraform apply -var environment=production -var aws_region=us-west-2 \
  -var 'availability_zones=["us-west-2a","us-west-2b","us-west-2c"]' \
  -var dr_enabled=false -var eks_public_access_cidrs='["<corp-egress-cidr>"]' \
  -target=aws_eks_cluster.main -target=aws_eks_node_group.general \
  -target=aws_elasticache_replication_group.redis
```

`dr_enabled=false` is deliberate: the DR stack must not try to replicate back into the failed region. If the primary Terraform state is unreachable, the DR key keeps working because it lives in its own object; if the state bucket's region is down, restore the bucket object from its replica or recreate the stack with a local state and import later (the DR stack is small).

### 4.2 Restore Aurora (about 75 min)

List cross-region recovery points and pick the newest `COMPLETED` one:

```bash
VAULT=wildframe-production-dr
aws backup list-recovery-points-by-backup-vault --region us-west-2 \
  --backup-vault-name "$VAULT" --by-resource-type Aurora \
  --query 'sort_by(RecoveryPoints,&CreationDate)[-1].[RecoveryPointArn,CreationDate,Status]' --output text
```

Restore it as a new cluster (Aurora needs the cluster API, not `restore-db-instance-from-db-snapshot`):

```bash
aws backup start-restore-job --region us-west-2 \
  --recovery-point-arn "<arn from above>" \
  --iam-role-arn "$(aws iam get-role --role-name wildframe-production-aws-backup --query Role.Arn --output text)" \
  --metadata '{"DBClusterIdentifier":"wildframe-production-dr","Engine":"aurora-postgresql","DBSubnetGroupName":"<dr subnet group>","VpcSecurityGroupIds":"<sg id>","KmsKeyId":"<dr rds kms key>","DeletionProtection":"true"}'
aws backup describe-restore-job --region us-west-2 --restore-job-id <id>   # until COMPLETED
```

In-region PITR (bad write, primary region healthy) is a different command:

```bash
aws rds restore-db-cluster-to-point-in-time --region us-east-1 \
  --db-cluster-identifier wildframe-production-pitr \
  --source-db-cluster-identifier wildframe-production \
  --restore-to-time 2026-12-11T09:55:00Z \
  --db-subnet-group-name wildframe-production-postgres --vpc-security-group-ids <sg id> \
  --kms-key-id <rds kms key arn> --deletion-protection
```

(Use `--use-latest-restorable-time` instead of `--restore-to-time` for "as late as possible". Check the window first: `aws rds describe-db-clusters --db-cluster-identifier wildframe-production --query 'DBClusters[0].[EarliestRestorableTime,LatestRestorableTime]'`.)

### 4.3 Add instances (about 20 min)

A restored cluster has no instances. Create them (same class as `db_instance_class`):

```bash
for i in 1 2; do
  aws rds create-db-instance --region us-west-2 --db-instance-identifier wildframe-production-dr-$i \
    --db-cluster-identifier wildframe-production-dr --engine aurora-postgresql --db-instance-class db.r6g.xlarge
done
aws rds wait db-instance-available --region us-west-2 --db-instance-identifier wildframe-production-dr-1
```

### 4.4 Secrets, DNS, config (about 15 min)

- The restored cluster does not carry the managed master secret. Set one: `aws rds modify-db-cluster --db-cluster-identifier wildframe-production-dr --manage-master-user-password --apply-immediately`, then read the new secret ARN from `describe-db-clusters` (`MasterUserSecret`).
- Update the external-config secret the chart reads (`infra.*` values: database host = the new cluster endpoint, Redis host = the new replication group, Kafka bootstrap unchanged in-cluster). Do not put passwords in values files.
- Lower DNS TTL beforehand (drill item) and repoint the API record to the DR load balancer.

### 4.5 Media (about 10 min)

The replica bucket is `terraform output dr_media_bucket`. Objects are already there; nothing is copied. Point the services at it by overriding the media bucket value in the DR Helm values, and give CloudFront an origin for the replica (or serve directly via presigned URLs until the distribution is recreated). Objects are encrypted with the DR-region KMS key `dr_s3_kms_key_arn`; the services' IAM roles need `kms:Decrypt` on it.

### 4.6 Deploy and smoke (about 30 min)

```bash
helm upgrade --install wildframe infrastructure/helm/wildframe -n wildframe-production \
  -f <dr-values.yaml> --wait --timeout 20m
kubectl -n wildframe-production get pods
```

Then run the verification queries (6) and the pipeline smoke tests against the DR endpoint.

## 5. Redis and Kafka: what is reconstructable

**Redis (ElastiCache, nightly snapshot).** Holds rate-limit counters, caches and idempotency keys. All of it is reconstructable: caches refill, rate-limit windows reset, idempotency keys expire. The one thing that matters is token revocation (logout revokes immediately): after a Redis loss, revoked-but-unexpired access tokens become valid until they expire. For a DR failover, either restore the latest snapshot into the new replication group (`restore-from-snapshot`, 5 to 10 min, loses up to 24 h of revocations) or, safer, keep the access-token lifetime short and force a global session reset (rotate the JWT signing key) as part of failover. Decision for the incident commander; default is to rotate the key.

**Kafka (Strimzi in cluster, replication factor 1 today, see #1282).** Topics are declared in Helm and recreated by the topic operator on deploy. Event data is not the system of record: services write state to Postgres first and publish through an outbox, so after a restore the outbox republishes unpublished rows. Consumers must tolerate replay (event-id dedupe is tracked in #1246). Consumer offsets are lost with the cluster: new consumers start from the configured reset policy, so check each consumer's `auto.offset.reset` and replay the outbox from the restored timestamp. If Kafka topics must be preserved, that requires replication factor 3 and a persistent volume backup (Velero or MirrorMaker 2); that is not in scope here and is the reason the RPO claim covers Postgres and S3 only.

## 6. Verification queries

Run after 4.3 and again after 4.6. Connect with the new master secret via a bastion or `kubectl run psql`.

```sql
-- 1. Freshness: how much data was lost (compare with the incident start time)
SELECT max(created_at) AS newest_row FROM users;          -- auth DB
SELECT max(created_at) AS newest_row FROM content;        -- content DB
-- 2. Newest billing write (each service owns its database; there are no cross-database joins)
SELECT max(created_at) AS newest_row FROM subscriptions;   -- billing DB
-- 3. Extensions and migrations present
SELECT extname FROM pg_extension ORDER BY 1;
SELECT version_num FROM alembic_version;                   -- per service, once Alembic lands
-- 4. Row counts of critical tables match the last known figures from monitoring
SELECT relname, n_live_tup FROM pg_stat_user_tables ORDER BY n_live_tup DESC LIMIT 10;
```

Table names are the `__tablename__` values in each service's models (`users`, `content`, `subscriptions`); run each query in that service's database and adjust if a column differs. Application checks: log in as a test user, play a video (proves the media bucket and KMS), start a checkout in the Stripe test mode, confirm `/health` and `/ready` on every service.

Record: restore start and end times, the newest row timestamp (= measured RPO), and the time of the first successful smoke test (= measured RTO).

## 7. Quarterly restore drill

Run every quarter, in a scratch AWS account or a dedicated `drill` environment, never over production. Owner: database owner. Put the result in `docs/runbooks/dr-drill-log.md` (create on first run).

1. **Prepare (T-1 week).** Confirm the contacts table (section 2) is current; confirm DR vault has recovery points less than 2 h old (`list-recovery-points-by-backup-vault`) and the replica bucket's replication metrics show no failed objects (`ReplicationLatency`, `OperationsFailedReplication` in CloudWatch).
2. **Start the clock** at the simulated declaration.
3. **PITR drill (in-region).** Restore to a point 30 min ago into `wildframe-drill-pitr`; run the section 6 queries; record elapsed time and `max(created_at)` gap.
4. **Cross-region drill.** Run 4.2 and 4.3 in the DR region into `wildframe-drill-dr`; record backup-to-restore time and the age of the recovery point (the achieved RPO).
5. **Media drill.** Read three random object versions from the replica with the DR KMS key; confirm a deliberately deleted test object still exists in the replica.
6. **Full-stack drill (twice a year).** Do 4.1, 4.4 to 4.6 against the restored cluster.
7. **Teardown.** Delete the drill clusters and instances (`--skip-final-snapshot` is acceptable only for drill identifiers), confirm no `wildframe-drill-*` resources remain.
8. **Record** in the drill log: date, who, recovery point age, each step's duration, total vs the 4 h RTO, defects found, and the follow-up issues. A drill that exceeds RTO or RPO is a P1 follow-up.
9. **Close the loop.** Replace the estimates in section 4 with the measured durations.

Docs also fixed in this change: the snapshot and restore snippets in `docs/OPERATIONS.md` now use the Aurora cluster API and point here.
