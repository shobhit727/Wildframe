# 0022. Sign-in attempts are throttled by address and account together

Status: accepted

## Decision

`POST /auth/login` counts attempts in Redis, for any submitted address whether
or not it has an account:

- per client address (IPv6: /64) and account: `LOGIN_RATE_LIMIT_ATTEMPTS` (5)
  per `LOGIN_RATE_LIMIT_WINDOW` (15 minutes), cleared by a correct password;
- per account across all addresses: `LOGIN_ACCOUNT_RATE_LIMIT_ATTEMPTS` (100)
  per hour. Past it, an address the account registered or signed in from in the
  last 90 days is still checked, and every other IPv4 address or IPv6 /48 keeps
  `LOGIN_ABOVE_CEILING_ATTEMPTS` (2) per 15 minutes.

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

- Other people's attempts never lock the owner out: a new network always gets
  its few tries, so the right password works there.
- The ceiling no longer stops all guessing from new addresses: it cuts it to two
  tries per network. Someone holding very many IPv4 addresses or IPv6 /48s gets
  that many times two per 15 minutes.
- Someone on the owner's own address or /48 can still use up that network's
  tries for 15 minutes.
- There is no password reset yet. When added, it must not depend on these counts
  and should clear them.
- Redis unavailable means sign-in is refused, as at the gateway.
