# Architecture Decision Records

One file per decision: `NNNN-kebab-case-title.md`, numbered sequentially from
`0001`. Never renumber or delete a record; supersede it with a new one and set
the old record's status to `Superseded by ADR-NNNN`.

Statuses: `Proposed` → `Accepted` | `Rejected`; later `Superseded by ADR-NNNN`.
A record stays `Proposed` until the approvals it lists are recorded in it.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-aws-eks-with-cloudflare-edge.md) | AWS EKS compute with a Cloudflare edge | Proposed |
| [0003](0003-no-outside-contributions.md) | Outside contributions are not accepted | Accepted |
| [0004](0004-logout-revokes-at-once.md) | Logout revokes the access token at once | Accepted |
| [0005](0005-removed-content-hidden-files-kept.md) | Removed content is hidden, its files are kept | Accepted |
| [0006](0006-cancel-at-period-end-at-stripe.md) | Cancellation takes effect at period end and reaches Stripe | Accepted |
| [0007](0007-alembic-for-schema-changes.md) | Alembic for database schema changes | Accepted |
| [0008](0008-pyjwt-replaces-python-jose.md) | PyJWT replaces python-jose | Proposed |
| [0009](0009-server-request-ids-and-edge-trace-context.md) | The edge makes request IDs and ignores client trace context | Accepted |
| [0010](0010-no-personal-data-in-traces.md) | No personal data in traces | Proposed |
| [0011](0011-full-e2e-on-main-smoke-on-prs.md) | Full E2E on main and nightly, smoke on pull requests | Proposed |
| [0012](0012-day-one-launch-regions.md) | Day-one launch regions | Accepted |
| [0013](0013-adult-accounts-with-teen-profiles.md) | Adult account holders, with adult and teen profiles | Accepted |
| [0014](0014-ads-personalised-only-for-consenting-adults.md) | Personalised ads only for consenting adults | Accepted |
| [0015](0015-star-ratings-only.md) | Star ratings only at launch | Accepted |
| [0016](0016-contracted-studios-and-creators-only.md) | Content only from contracted studios and creators | Accepted |
| [0017](0017-contracted-creators-only.md) | Only contracted creators upload; decisions take effect directly | Accepted |
| [0018](0018-upload-to-ready.md) | How an upload becomes a playable title | Proposed |
| [0019](0019-country-gate-closed-by-default.md) | Country gate: closed by default, one list, checked at the edge | Accepted |
| [0020](0020-title-licences-decide-where-a-title-shows.md) | Title licences decide where and when a title shows | Accepted |
| [0021](0021-paid-only-at-launch.md) | Paid plan only at launch, free plan with ads later | Accepted |
| [0022](0022-sign-in-throttling.md) | Sign-in attempts are throttled by address and account together | Accepted |
| [0023](0023-account-deletion-and-export.md) | Account deletion and data export are coordinated by auth-service | Accepted |
| [0031](0031-launch-before-drm.md) | Launch before DRM; DRM follows as the first large item | Accepted |
| [0034](0034-viewers-whose-country-is-hidden.md) | Viewers whose country is hidden get what their card's country licenses | Accepted |
| [0036](0036-cloudflare-storage-delivery-protection.md) | Cloudflare for storage, delivery and protection | Accepted |
| [0037](0037-servers-on-five-continents.md) | Servers on five continents, customer data stays in its zone | Accepted |

ADR-0002 (post-quantum cryptography) is in #1383. Numbers 0018, 0024 to 0030,
0032 (customer mail), 0033 (password reset) and 0035 (own web layer) are taken by
open or planned work.
