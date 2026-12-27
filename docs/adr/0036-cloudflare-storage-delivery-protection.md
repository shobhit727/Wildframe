# 0036. Cloudflare for storage, delivery and protection

Status: **Accepted** for the split below. Nothing is built yet. The host and the
design of the server locations follow in ADR-0037 (being planned).

Date: 27 December 2026

## Context

The code and Terraform target AWS: S3 and CloudFront for video, AWS WAF for the
country check, EKS, Aurora and ElastiCache for the services
([ADR-0001](0001-aws-eks-with-cloudflare-edge.md), still Proposed).

On 27 December 2026 the owner said: "I prefer Cloudflare from a business point of
view", asked to stop further AWS work, and said there might be a migration.

On the same day, after the recommendation below, the owner said: "Yes, plan the
move that way and compare hosts".

## Decision

- Films, pictures, website delivery, DNS and protection on Cloudflare.
- The services and their databases on standard Kubernetes hosting: servers in
  India and on four other continents, with customer data kept in the customer's
  own region. The owner, 27 December 2026: "We can't have data centers only in
  India. We need data centers in 4 other continents of the world."
- Host and design follow in ADR-0037 (being planned, not built). The storage
  place for data of customers in the EU and India is to be checked by counsel.

| Part | Goes to | Condition |
|---|---|---|
| Films, pictures, uploads | R2 | Checksums, signed upload links and multipart tested |
| Video delivery, signed links | Cloudflare CDN with a signature check (Pro plan) | New signer behind the interface of #1403; written answer on video from R2 |
| DNS, certificates, attack protection | Cloudflare | Domain added to Cloudflare |
| Viewer's country, Tor | Cloudflare's country header | Trusted only from the edge ([ADR-0034](0034-viewers-whose-country-is-hidden.md)) |
| Customer mail | Any SMTP provider; Cloudflare Email Service is a candidate | It is in beta; keep a second provider ready |
| Picture sizes | Cloudflare Images | - |
| Bots at sign-up and sign-in | Turnstile | A fallback for Tor and VPN users |
| Admin pages, Grafana | Cloudflare Access and Tunnel | On top of our own sign-in |
| Backups, old logs | R2, own bucket with bucket lock | Only after the data-location answer |
| Catalogue answers | Cloudflare cache per country | Country, licence and removed titles stay correct |
| Website (Next.js) | First at the host behind the CDN, later perhaps Workers | Security headers behave the same |
| Video conversion | Host; Containers possibly later | - |
| The services, PostgreSQL, Redis, Kafka, search | Host | - |

## Checked facts

Read on the linked pages on 27 December 2026. Prices and terms change: check
again before acting.

- **R2 storage:** no charge for traffic out. Standard storage is $0.0185 per
  GB-month from 1 January 2027 ($0.015 until then; existing subscriptions keep
  that until 15 March 2027). Reads are $0.36 per million, 10 million a month free.
  [R2 pricing](https://developers.cloudflare.com/r2/pricing/)
- **R2 bandwidth:** by default up to 100 Gbps down per account.
  [R2 limits](https://developers.cloudflare.com/r2/platform/limits/)
- **Video over the normal CDN:** without an Enterprise contract, video and large
  files must be served through paid Cloudflare services; the terms name the
  Developer Platform, Images and Stream
  ([terms](https://www.cloudflare.com/service-specific-terms-application-services/),
  last updated 14 December 2026), and Cloudflare's
  [announcement](https://blog.cloudflare.com/updated-tos/) names R2. An
  [older documentation page](https://developers.cloudflare.com/fundamentals/reference/policies-compliances/delivering-videos-with-cloudflare/)
  names only Stream and Stream Delivery. **Get it in writing before launch.**
- **Signed links:** checked at the edge, one signature can cover a whole path
  prefix; Pro plan or higher
  ([token authentication](https://developers.cloudflare.com/waf/custom-rules/use-cases/configure-token-authentication/)).
  Pro is $25 a month paid monthly, Business $250
  ([plans](https://www.cloudflare.com/plans/)).
- **CloudFront, for comparison:** flat-rate plans without overage charges, per
  distribution: $15 (10 million requests, 50 TB), $200 (125 million, 50 TB),
  $1,000 to $10,000 (up to 600 TB)
  ([AWS](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html)).

What this means for cost: with 6-second pieces at 3 Mbit/s, 50 TB is about
22 million reads, so R2 reads cost about $4 to $5 a month, plus storage and the
Cloudflare plan (calculated, not measured). CloudFront's $15 plan has no own
cache or response header rules (same AWS page), which our video set-up was
designed to use, so it may not fit; the next plan is $200. The saving grows with
traffic.

## What Cloudflare does not cover

- **Encryption keys:** R2 manages them; own keys only by sending one with each
  request ([data security](https://developers.cloudflare.com/r2/reference/data-security/),
  [SSE-C](https://developers.cloudflare.com/r2/examples/ssec/)).
- **Bucket policies:** not supported
  ([S3 compatibility](https://developers.cloudflare.com/r2/api/s3/api/)).
- **Storage place:** can be guaranteed for the EU and the US (and FedRAMP); Asia
  is only a hint and there is no choice for India
  ([data location](https://developers.cloudflare.com/r2/reference/data-location/)).
- **Upload virus scan:** an Enterprise add-on that reads the first 50 MB
  ([malicious uploads](https://developers.cloudflare.com/waf/detections/malicious-uploads/)).
  Our own scanner in the upload pipeline stays.
- **Containers:** at most 8 vCPU, 24 GiB and 40 GB disk per instance (predefined
  sizes up to 4 vCPU and 12 GiB); by default the disk is lost when an instance
  restarts; requests go through a Durable Object; traffic out costs $0.025 to
  $0.05 per GB, also to R2
  ([limits](https://developers.cloudflare.com/containers/platform/limits/),
  [pricing](https://developers.cloudflare.com/containers/platform/pricing/),
  [FAQ](https://developers.cloudflare.com/containers/faq/)).
- **Database:** no PostgreSQL server of its own; Hyperdrive connects to an outside
  one, for example PlanetScale
  ([Hyperdrive](https://developers.cloudflare.com/hyperdrive/)).
- **Events, cache, search:** K2 is a public beta with 10 GB per account and we
  found no Kafka protocol ([K2](https://developers.cloudflare.com/k2/platform/limits/)).
  We found no replacement for Redis or Elasticsearch.

## Open tests and questions

1. Cloudflare's written confirmation that our video service may be served from R2.
2. On real R2: uploads with SHA-256 checksums, signed upload links, multipart.
3. One signed path prefix for a whole HLS playback.
4. The viewer's country from Cloudflare instead of AWS WAF, trusted only from the
   edge, and a signal for hidden countries ([ADR-0034](0034-viewers-whose-country-is-hidden.md)).
5. Where data about viewers in India may be stored.
   [ADR-0001](0001-aws-eks-with-cloudflare-edge.md), section 1.2, records a
   location requirement for India, and R2 offers no guaranteed place there.
6. Which host runs the services and databases, and what it costs.

## Until it is built

- No new AWS-specific work. Existing AWS code stays; nothing is deleted.
- Storage (S3 API with a configurable endpoint), link signing and mail (SMTP)
  stay replaceable, and the AWS versions stay selectable.
- The steps are in [`PLAN.md`](../../PLAN.md).

## Consequences

The AWS-specific parts on `main` (Terraform, CloudFront delivery, the WAF country
check) need replacements. The AWS target of ADR-0001 no longer applies, and
ADR-0019 needs a new record for where the country comes from.
