# 0019. Country gate: closed by default, one list, checked at the edge

Status: accepted

## Context

Wildframe opens in chosen regions and adds others later (the day-one regions are
in ADR-0012). The API sits behind an AWS Application Load Balancer, which adds no
country header; video is delivered by CloudFront.

## Decision

- One file, `infrastructure/helm/wildframe/allowed-countries.yaml`, groups
  countries by region and names the open regions. Helm and Terraform read it.
- Anything not listed is refused, and so is a request whose country is unknown.
- The country comes only from the edge: a regional AWS WAF web ACL inserts
  `x-amzn-waf-viewer-country` and blocks clients that send `x-amzn-waf-` headers.
  The gateway believes it only from a trusted proxy.
- The gateway answers 451 with `country_not_available`. Health checks and the
  Stripe webhook are exempt.
- Local development and tests opt out with `ALLOW_UNKNOWN_COUNTRY`; production
  refuses to start with it.

## Why

- Closed by default: a forgotten setting then refuses traffic and cannot open a
  country by mistake.
- One list: three layers with their own lists would drift.
- WAF over a lookup database in the gateway: no database to license and keep
  current, and the refusal happens before traffic reaches the cluster.

## Consequences

- Until the web ACL is attached and `countryGate.header` is set, production
  refuses every request.
- A signed-in customer travelling outside the open countries is refused too.
- CloudFront answers 403, not 451, and serves a viewer it cannot locate.
- Cloudflare in front of the load balancer changes which header to trust; see
  `docs/DEPLOYMENT_GUIDE.md`, "Country gate".
