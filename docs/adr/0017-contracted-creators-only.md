# ADR-0017: Only contracted creators upload; moderation decisions take effect directly

Status: Accepted (owner decision, 2026-12-23)

This implements [ADR-0016](0016-contracted-studios-and-creators-only.md).

## Context

Wildframe carries full films and series from studios and professional
creators. There are no open uploads. A moderation decision has to change what
users see and what a creator can do.

## Decision

- creators-service holds one invitation per account, with the contract
  reference, and an audit row for every invite, suspension and end. Accounts
  that existed before need an invitation before they can upload again.
- uploads-service asks creators-service before opening or completing a session,
  with the caller's own token, and does not cache the answer. No answer means no
  upload (`503`).
- moderation-service applies a rejection (archive the title) and a strike-limit
  suspension by calling content-service and creators-service with the
  moderator's token, before it commits the decision. Both calls are idempotent,
  so a failed decision is made again.

- Inviting and ending need a verified admin (role version and auth version)
  and a step-up token. Suspending needs the verified admin only:
  moderation-service does it with the moderator's token, and it only takes
  access away.
- A strike-limit suspension applies to every account, invited or not and ended
  or not. Payout accrual stops; amounts already accrued stay in the ledger.
- A title records its creator (`creator_id`). A title without one can still be
  flagged and taken down; no strike is issued.

After the migration, `GET /api/v1/admin/creators/uninvited` lists the creators
to invite.

## Why not events

Nothing consumes the moderation topics, and there is no service credential a
consumer could act with. A direct call keeps the moderator as the audited actor
and shows the moderator a failure at once. The events are still published.

## Consequences

Uploads depend on creators-service being up. Published titles are not changed
by suspending or ending a creator.
