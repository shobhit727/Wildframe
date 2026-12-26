# 0019. Country gate: closed by default, one list, checked at the edge

Status: accepted

> 26 December 2026: changed in part by
> [ADR-0034](0034-viewers-whose-country-is-hidden.md) for viewers whose country
> is hidden. That is decided, not built; the text below is what runs now.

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
- From a closed or unknown country an existing user can still manage and leave
  the account: sign in and out, change the password, see and cancel the
  subscription, delete the account, export its data, view what the account page
  shows and read the privacy notices. These routes are listed one by one in
  `services/api-gateway/app/account_routes.json`, which the gateway and the web
  ACL both read; every other route is refused. Sign-up, purchases, browsing,
  search and playback are not listed.
- `blocked_countries` in the country file is a second list, for sanctions, filled
  by the owner's lawyer and empty until then. Those countries are refused on the
  account routes too.
- A refused visitor to the web app sees "Wildframe is not available there yet"
  with a link to account management.
- Territories with their own country code, such as Puerto Rico or Jersey, stay
  closed for now.
- Local development and tests opt out with `ALLOW_UNKNOWN_COUNTRY`; production
  refuses to start with it.

## Why

- Closed by default: a forgotten setting then refuses traffic and cannot open a
  country by mistake.
- Account routes stay open: someone who travels or moves must not be kept paying
  for, or unable to delete, an account. An explicit list means a new route is
  closed until someone decides otherwise.
- One list: three layers with their own lists would drift.
- WAF over a lookup database in the gateway: no database to license and keep
  current, and the refusal happens before traffic reaches the cluster.

## Consequences

- Until the web ACL is attached and `countryGate.header` is set, production
  refuses every request.
- An unknown country cannot be checked against the blocked list, so it gets the
  account routes.
- The account export and deletion routes are listed before they exist on this
  branch; a payment-method route does not exist yet and must be added to the list
  when it does.
- The legal and contact pages are web pages, which the API's web ACL does not
  cover.
- CloudFront answers 403, not 451, and serves a viewer it cannot locate.
- Cloudflare in front of the load balancer changes which header to trust; see
  `docs/DEPLOYMENT_GUIDE.md`, "Country gate".
