# Owner tasks

Things only the repository owner (or someone they appoint) can do, one line each.
Remove an item when it is done. Longer notes are in this file's git history. What was put off for later is in
[`POSTPONED.md`](POSTPONED.md).

Last updated: 25 December 2026.

## Before anything can go live

### 1. Open an AWS account
- Create an AWS account with billing on, then have a developer follow `docs/GO_LIVE.md` (needed by every deployment).

### 2. Set up the two deployment environments on GitHub
- Create the GitHub environments `staging` and `production`, add reviewers on `production`, and set the values listed in `docs/DEPLOYMENT_GUIDE.md`, "Pipeline".

### 3. Store the production passwords and keys
- Store the `wildframe-runtime` secret (and `wildframe-kafka-sasl`, plus a real Kafka address) as in `docs/DEPLOYMENT_GUIDE.md`, "Runtime secrets"; never in git or chat.

### 4. Prepare the databases
- Only for a database with old data: follow `docs/runbooks/database-migrations.md`, the analytics SQL and `payout_ledger` cleanup, and `python scripts/init_schemas.py --allow-add outbox_events.claimed_by,outbox_events.claimed_at` for uploads and moderation.

### 5. Move the infrastructure records to one per environment
- Run or approve the one-time Terraform state move in `docs/runbooks/terraform-state-migration.md`.

### 6. Set up recovery from a regional failure
- Approve the second-region cost, fill in "Who to call", choose where alerts go and book a restore practice (`docs/runbooks/disaster-recovery.md`).

### 7. Keep message copies when the message server is set up
- After the Kafka rollout, have a developer check that existing topics have the planned number of copies.

### Check the trusted proxies on the real cluster
- Have a developer compare the trusted proxies of the real cluster with `TRUSTED_PROXY_HOPS` in `docs/ENV_REFERENCE.md` (#130).

## Before charging anyone (launch is paid only, so this comes before launch)

### 8. Turn on the Stripe events that end access
- On the Stripe webhook endpoint also enable `charge.dispute.closed`, `charge.refunded` and `refund.created`, besides the checkout and subscription events (`docs/billing-state.md`).

## GitHub settings

### 9. Require checks before merging
- In Settings, Rules, `prod`, require Backend Lint, Backend Test, Frontend CI and Security Scan; turn off the required `production` deployment until item 2 works.

### 10. Tidy up old branches
- Turn on "Automatically delete head branches" and delete old merged branches.

## Decisions

### 12. Approve or reject the proposed decisions
- Say yes or no to the Proposed records in `docs/adr/`: 0001, 0008, 0010, 0011, and 0002 (#1383).

### 13. Old consent records
- Decide how long old consent records are kept and what deleting a user does to them (default: 7 years).

### 14. Creator payouts
- Choose how creator payouts handle tax and reconciliation, and set the guaranteed minimum pay before the first payout.

### 15. Old test key and password in git history
- Check that the old development certificate key and password in git history are used nowhere real (#788).
