# ADR-0023: Account deletion and data export are coordinated by auth-service

Status: Accepted

## Context

A signed-in user can export their data and delete their account. The data is
spread over separate service databases, any of which can be down at the time.

## Decision

- auth-service coordinates. Its request row is the outbox: a step is committed,
  then published from the committed state, and published again until every
  service in `ERASURE_SERVICES` has answered, with a doubling wait and at most
  `ERASURE_MAX_ATTEMPTS` times; then it alerts.
- Services learn of a deletion from `user.deletion_requested` and answer on
  `user.data_erased` with row counts, after their own commit.
- Each service states its personal data once, in a `PrivacyMap`
  (`wildframe_compliance.erasure`): delete, anonymise or keep with a reason.
- Export does not travel over Kafka. auth-service calls an internal route of
  each service with a token it signs for that one user (the signing key every
  service already verifies, so there is no new secret). The gateway refuses
  internal paths, and the user must give the password to build and to download.
- The subscription is stopped by a direct call to billing-service when deletion
  is requested and ended when it runs, retried until it succeeds: a charge
  cannot wait for an event after the grace period.
- Deletion needs the password (and MFA code) again and has a grace period in
  which it can be cancelled.
- When the deletion runs, not when it is asked for (the user must be able to
  sign in and cancel), every session of the account is ended and put on the
  revocation list of ADR-0004, so every service refuses its tokens.

## Why

- A synchronous delete across services cannot survive one of them being down.
- A separate outbox table would duplicate the request row, which already records
  what is still owed.
- Publishing waits longer than an access token lives, so a token issued before
  the deletion cannot write new rows behind it.

## Consequences

- A service that stores personal data must have a `PrivacyMap`, consume the
  topic and be listed in `ERASURE_SERVICES`. A test per service fails when a
  table with a user column is missing from the map.
- The request rows are the ledger replayed after a backup restore
  (`docs/runbooks/account-deletion.md`).
- A failed message is not redelivered by Kafka; the coordinator's republish is
  the only retry.
