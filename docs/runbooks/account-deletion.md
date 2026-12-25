# Account deletion and data export

Design: [ADR-0023](../adr/0023-account-deletion-and-export.md).

## Turning it on

`ACCOUNT_DATA_ROUTES_ENABLED` is `false` by default, and starting a deletion or
an export then answers 503. Set it to `true` once every service that stores
personal data is listed in `ERASURE_SERVICES`; until billing is one of them, a
deleted account's subscription would keep charging.

## API (for the web app)

All under auth-service, all with `Authorization: Bearer <access token>`.

| Call | Body | Answer |
|---|---|---|
| `POST /api/v1/auth/account/deletion` | `{"password", "mfa_code"?}` | 202 `{"status": "scheduled", "requested_at", "execute_after"}`. 401 wrong password or code, 400 code needed, 429 |
| `GET /api/v1/auth/account/deletion` | | 200 as above; `status` is `scheduled`, `cancelled` or `running`. 404 none |
| `DELETE /api/v1/auth/account/deletion` | | 204 cancelled. 404 nothing to cancel |
| `POST /api/v1/auth/account/export` | `{"password", "mfa_code"?}` | 201 `{"complete", "missing": [services], "expires_at"}` |
| `GET /api/v1/auth/account/export` | | 200 `{"generated_at", "expires_at", "services": {...}}`. 409 incomplete, 404 none or expired |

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

## Alert: an answer is overdue

`wildframe_erasure_overdue_requests` above 0 means a deletion has been running
longer than `ERASURE_DEADLINE_HOURS`. The auth-service log line
`erasure <id> overdue; no answer from [...]` names the service. Check that it
runs, that its consumer is connected and its Kafka ACLs, and its log for
`user.deletion_requested failed`. Nothing needs to be re-sent by hand while attempts remain. After the last one,
fix the service, then queue the account again with
`python -m app.erasure_ledger replay` (below); the file may list just that
account.

## After restoring a database from a backup

A restore brings deleted rows back. Before serving traffic:

```bash
# 1. from the newest auth database available (before restoring it, if it is the one restored)
python -m app.erasure_ledger export > ledger.json
# 2. on the restored system
python -m app.erasure_ledger replay ledger.json
```

Every listed account is queued at once and runs as above. Replaying twice is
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
