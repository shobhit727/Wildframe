# 0022. Sign-in attempts are throttled by address and account together

Status: accepted

## Decision

`POST /auth/login` counts attempts in Redis, for any submitted address whether
or not it has an account:

- per client address (IPv6: /64) and account: `LOGIN_RATE_LIMIT_ATTEMPTS` (5)
  per `LOGIN_RATE_LIMIT_WINDOW` (15 minutes), cleared by a correct password;
- per account across all addresses: `LOGIN_ACCOUNT_RATE_LIMIT_ATTEMPTS` (100)
  per hour. Past it, only an address the account signed in from in the last 90
  days is checked.

Nothing is written to the account itself to block sign-in.

## Why

The account owner should be able to sign in whatever others submit, answers
should not depend on whether an account exists, and guessing should stay costly.

## Options considered

- A block stored on the account: one party's attempts affect everyone who uses
  the account. Rejected.
- A count per address only: no bound on guessing spread over many addresses.
- Address and account together, plus an account ceiling that known addresses
  pass: chosen.
- A signed device token or a human check for unknown devices: stronger than
  recognising an address, but needs web and mobile work. A later addition.

## Consequences

- Above the account ceiling, the owner on a network they have not used must wait
  for the window.
- A password reset flow, when added, should clear both counts.
- Redis unavailable means sign-in is refused, as at the gateway.
