# 0032. Account mail: an outbox in auth-service, sent over SMTP by notification-service

Status: Accepted

## Context

An account mail (confirm the address, password changed) must not be lost when
Kafka, notification-service or the mail server is down. It carries a link whose
secret must not stand readable in a database, a queue or a log.

## Decision

- auth-service writes the mail into its own `account_mails` table in the same
  transaction as the change that causes it. A worker in auth-service hands it to
  `POST /internal/mail` on notification-service, which sends it by SMTP. No
  Kafka in between.
- The route takes a service token of auth-service only, and the gateway forwards
  nothing under `/internal`.
- The link secret is `HMAC-SHA256(MAIL_TOKEN_KEY, "kind:row id")`. Only its
  SHA-256 is stored. A random secret would have to be stored readable until the
  mail is sent; a derived one is computed again for every attempt. It stands
  after `#` in the link, so web servers and `Referer` headers do not see it.
- A verification link works once, for 24 hours, while the account is active and
  still has that address.
- Failed mails wait 15 s, doubling up to an hour. A mail is dead when the server
  refuses the recipient, or after `MAIL_MAX_ATTEMPTS` attempts and
  `MAIL_GIVE_UP_HOURS`. Dead mails stay in the table and raise an alert.
- SMTP uses STARTTLS with a verified certificate and TLS 1.2 or newer. Outside
  development notification-service refuses to start without it.
- Any SMTP provider works; nothing is tied to one.
- An unconfirmed address blocks neither sign-in nor payment.

## Consequences

- A crash after the mail server accepted a mail and before notification-service
  recorded it sends that mail twice. SMTP offers no way to rule this out; the
  `Message-ID` is the same for both.
- Changing `MAIL_TOKEN_KEY` voids links that were already sent. Users ask for a
  new one.
- `POST /auth/verify-email` takes only `{"token"}`, and no response carries a
  token.

## Options considered

- A Kafka event to notification-service: an outage of the broker would delay
  mail, and the event would need the address and link stored a second time.
- Sending from auth-service: every later sender would repeat the SMTP code.
- A signed token (JWT) in the link: longer, and single use would still need a row.
