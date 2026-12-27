# ADR-0026: Who may play a title, and how the media is delivered

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-24 |
| Implementation | streaming-service, content-service, billing-service, web |

## Decision

- One function, `may_play` in streaming-service, decides. Rating and profile
  rules are added there.
- A title needs a live paid plan or a purchase; a title with a price and no
  premium flag needs a purchase.
- `FREE_PLAN_ENABLED` (Helm `freePlan.enabled`) is off at launch: paid plans
  only. When on, a title that is neither premium nor priced plays for any
  signed-in account and the web app offers the free plan again. streaming-service
  enforces it; billing-service tells the web app (`GET /api/v1/billing/offer`).
- The title must be licensed for the viewer's country (ADR-0020). That answer is
  asked every time, so an outage of content-service refuses once it is asked,
  and the grace below covers billing and access terms only.
- It fails closed. An allow is reused for 60 seconds; if billing or
  content-service cannot be asked, an allow already given holds for up to 10
  minutes. Refusals are never cached. The cache is per process, so after a
  restart, or on another replica, there is nothing to fall back on.
- Playlists are served by streaming-service under a grant in the URL path. Every
  segment URL is signed and lives 6 hours, to outlast a film with pauses. The
  signer is one small interface: sign one path prefix once per playback, with an
  expiry. CloudFront is its only production implementation (a local S3 store is
  presigned object by object in development). One signature covers all segments
  of a playlist, which is sent compressed. Segments are stored as immutable.
- Without a configured signer no playlist is served. No unsigned link is made.
- A paying viewer for whom the request carries no country is matched against the
  licences of the payment card's country, if Wildframe is open there
  ([ADR-0034](0034-viewers-whose-country-is-hidden.md)).

## Rejected

- Failing open during a billing outage: unpaid viewers would get premium titles.
- No cache at all: a short billing outage would stop every paying viewer.
- A shared cache in Redis: it would add a dependency to playback for a 10-minute
  grace window.
- CloudFront signed cookies: the media host is not on the web app's domain.

## Consequences

A refunded or cancelled viewer can keep playing for up to 60 seconds (10 minutes
during an outage), and segment URLs already issued work until they expire. This
is access control, not DRM. A version approved while someone is watching can reach
their player mid-stream, which may make it reload: see [DRM_SCOPE.md](../DRM_SCOPE.md).
