# ADR-0020: Who may play a title, and how the media is delivered

| Field | Value |
|---|---|
| Status | **Proposed**: the access rule needs the owner's confirmation |
| Date | 2026-12-24 |
| Implementation | streaming-service, content-service, billing-service, web |

## Decision

- One function, `may_play` in streaming-service, decides. Country, rating and
  profile rules are added there.
- A premium title needs a live paid plan or a purchase; a title with a price and
  no premium flag needs a purchase; anything else is free to a signed-in account.
- It fails closed. An allow is reused for 60 seconds; if billing or
  content-service cannot be asked, an allow already given holds for up to 10
  minutes. Refusals are never cached. The cache is per process, so after a
  restart, or on another replica, there is nothing to fall back on.
- Playlists are served by streaming-service under a grant in the URL path. Every
  segment URL is signed: CloudFront in deployments, S3 presigned locally. Both
  live 6 hours, to outlast a film with pauses.

## Rejected

- Failing open during a billing outage: unpaid viewers would get premium titles.
- No cache at all: a short billing outage would stop every paying viewer.
- A shared cache in Redis: it would add a dependency to playback for a 10-minute
  grace window.
- CloudFront signed cookies: the media host is not on the web app's domain.

## Consequences

A refunded or cancelled viewer can keep playing for up to 60 seconds (10 minutes
during an outage), and segment URLs already issued work until they expire. This
is access control, not DRM: see [DRM_SCOPE.md](../DRM_SCOPE.md).
