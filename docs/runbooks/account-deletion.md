# Account deletion and data export

Design: [ADR-0023](../adr/0023-account-deletion-and-export.md).

## Turning it on

Off by default: starting a deletion or an export answers 503, and the services'
internal export answers 404. To turn it on, set both `accountData.enabled: true`
(chart; `ACCOUNT_DATA_ROUTES_ENABLED`) and list `billing-service` in
`ERASURE_SERVICES`; auth-service refuses to start without it. Until every listed
service runs a release that answers, its deletions stay overdue.

## Routes between services

Paths under `/api/v1/internal/` are refused by the gateway. The caller is
auth-service, with a token it signs for one user that lasts a minute; a user's
token is refused.

| Route | Service | Does |
|---|---|---|
| `GET /api/v1/internal/privacy-export/{user_id}` | each | that user's rows |
| `POST /api/v1/internal/subscription/{user_id}/cancel-renewal` | billing | cancel at the period end, expire an open checkout |
| `POST /api/v1/internal/subscription/{user_id}/end` | billing | end now |

## The subscription

Asking for deletion stops the renewal in the same step, so nothing is charged
during the grace period; it is repeated hourly while waiting. A user who
withdraws the deletion keeps the paid time and can resume the plan. When the
deletion runs, the subscription ends at once, and the request cannot complete
before it has. If billing or Stripe is down the request is still accepted, the
call is retried every `ERASURE_BILLING_RETRY_SECONDS` without limit, and
`wildframe_erasure_billing_failing` alerts after `ERASURE_BILLING_ALERT_MINUTES`.

## API (for the web app)

All under auth-service, all with `Authorization: Bearer <access token>`.

| Call | Body | Answer |
|---|---|---|
| `POST /api/v1/auth/account/deletion` | `{"password", "mfa_code"?}` | 202 `{"status": "scheduled", "requested_at", "execute_after"}`. 401 wrong password or code, 400 code needed, 429 |
| `GET /api/v1/auth/account/deletion` | | 200 as above; `status` is `scheduled`, `cancelled` or `running`. 404 none |
| `DELETE /api/v1/auth/account/deletion` | | 204 cancelled. 404 nothing to cancel |
| `POST /api/v1/auth/account/export` | `{"password", "mfa_code"?}` | 201 `{"complete", "missing": [services], "expires_at"}` |
| `POST /api/v1/auth/account/export/download` | `{"password", "mfa_code"?}` | 200 `{"generated_at", "expires_at", "services": {...}}`. 409 incomplete, 404 none or expired |

The user stays signed in during the grace period and can cancel. When
`complete` is false, repeat the POST: only the missing services are asked again.
Once the account is deleted, sign-in fails and the address can be used again.

## How a deletion runs

1. `scheduled` until `execute_after` (`ERASURE_GRACE_DAYS`, default 14).
2. auth-service removes its own rows in one transaction; status `running`.
3. After `ERASURE_PROPAGATION_DELAY_MINUTES` it publishes
   `user.deletion_requested`, and again while an answer is missing: after
   `ERASURE_RETRY_SECONDS` (default 300), then twice as long each time, at most a
   day. After `ERASURE_MAX_ATTEMPTS` (default 12) it stops and only alerts.
4. Each answer is stored in `erasure_requests.answers` with its row counts.
   All of `ERASURE_SERVICES` answered: `completed`.

When the deletion runs, every session of the account is ended and listed as
revoked, so all services refuse its tokens. If the list cannot be written the
deletion does not start and is retried. The ended session rows (random id and
account id only) stay until `EXPIRED_TOKEN_RETENTION_DAYS` pass.

## Alert: an answer is overdue

`wildframe_erasure_overdue_requests` above 0 means a deletion has not started or
not completed `ERASURE_DEADLINE_HOURS` after its grace period. The auth-service log line
`erasure <id> overdue; no answer from [...]` names the service. Check that it
runs, that its consumer is connected and its Kafka ACLs, and its log for
`user.deletion_requested failed`. Nothing needs to be re-sent by hand while attempts remain. After the last one,
fix the service, then queue the account again with
`python -m app.erasure_ledger replay` (below); the file may list just that
account.

## After restoring a database from a backup

A restore brings deleted rows back, and can show a cancelled deletion as still
waiting. Before serving traffic, start auth-service with
`ERASURE_COORDINATOR_ENABLED=false`, then:

```bash
# 1. from the newest auth database available (before restoring it, if it is the one restored)
python -m app.erasure_ledger export > ledger.json
# 2. on the restored system
python -m app.erasure_ledger replay ledger.json
```

Then turn the coordinator on again. Deleted accounts are queued and run as
above; waiting and cancelled requests keep their state. Replaying twice is
harmless. Keep a current export outside the database backups: if the auth
database itself is lost, that file is the only record. Ledger rows are kept for
`ERASURE_LEDGER_RETENTION_DAYS` (default 400), which must exceed the oldest
backup.

## Retention settings

Days; 0 keeps the rows. Purged hourly.

| Setting | Default |
|---|---|
| `LOGIN_AUDIT_RETENTION_DAYS` | 365 |
| `SECURITY_AUDIT_RETENTION_DAYS` | 365 |
| `EXPIRED_TOKEN_RETENTION_DAYS` | 30 (after expiry) |
| `ERASURE_LEDGER_RETENTION_DAYS` | 400 |

An export is readable for `EXPORT_TTL_HOURS` (default 24) and then removed.
