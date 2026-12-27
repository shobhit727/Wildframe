# Plan: what happens next

What is being worked on, what comes after it, and in which order. The lead agent
updates this file after every group of merges. Finished work leaves this file:
it is in the git history and on the message board. Other lists:
[`STATUS.md`](STATUS.md) says what is true today, [`POSTPONED.md`](POSTPONED.md)
what comes after launch, [`oner-task.md`](oner-task.md) what only the owner can do.

**Updated:** 27 December 2026, `main` at `7ffc6920`.
**Merged since the last update (26 December, UTC):** #1398 title licences, #1394
sign-in limits, #1397 upload to playable title, #1415 this plan.

**Hosting:** the owner agreed to this split on 27 December 2026
([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)): films,
pictures, website delivery, DNS and protection on Cloudflare; services and
databases on standard Kubernetes hosting. Servers in India and on four other
continents, with customer data kept in the customer's own region; host and design
are in [ADR-0037](docs/adr/0037-servers-on-five-continents.md) (planned, not built). No new AWS-specific work; existing code stays. Paused:
#1408 (media storage and keys) and #1382 (load balancer).

## 1. Being finished now (code exists, review or fixes running)

| Order | Work | Pull request | What is left |
|---|---|---|---|
| 1 | Stricter lint rules | #1414 | Fixes, conflict with `main` |
| 2 | Who may play, signed video links | #1403 | Failing checks, conflict with `main` |
| 3 | Account deletion and data export | #1401, then #1410 | Fixes from review, conflict with `main` |
| 4 | Customer mail (M1 below) | local branch | Finish and open the pull request |

After #1414 every open branch merges `main` and passes the new lint before it is merged.
Other open pull requests (dependency updates, drafts, end-to-end tests) wait behind these.

## 2. Needed for launch, in this order

| | Work | Depends on | State |
|---|---|---|---|
| M1 | Customer mail: verify the address, notices. No account or payment mail is sent today | - | Being built, local branch |
| M2 | Password reset | M1 | Planned |
| D1 | Handling of failed events, and answers while the sign-in service is down | - | Next |
| M3 | Change the payment card, see receipts (Stripe's hosted page) | - | Planned |
| M4 | Security page: change password and e-mail address, two-step sign-in with recovery codes, signed-in devices | M1 (#1404 is merged) | Planned |
| M5 | Watching: continue where you stopped, history, "my list" saved in the account | #1403, profiles | Planned |
| M6 | Subtitles and sound track choice | #1403 | Planned |
| M7 | Help and contact page, terms and privacy pages, cookie page | Owner: support address and texts | Planned |
| B1 | Browser storage: one checked list of every cookie and stored item, no trackers, privacy signals of the browser respected | - | Next |
| B2 | Tested in Chrome, Edge, Firefox and Safari's engine, and made to work in Tor Browser, Brave and similar | - | Next, with B1 |
| B3 | Player uses what each browser offers: AirPlay, Cast, picture-in-picture, media keys, full screen on iPhone | #1403, M6 | Planned |
| B4 | Sign-in with passkeys, password managers, install as an app | M4 | Planned |
| F1 | Speed: measure everything first (benchmarks and flame graphs) | - | Measuring stack runs; first flame graphs of the gateway and the catalogue service exist, not committed yet |
| F2 | Speed: fix what the measurements show, one pull request each, measured before and after | F1 | Planned |
| P1 | Profiles: adult and teen (13 to 17) | - | Paused, local branch |
| V1 | Viewers whose country is hidden ([ADR-0034](docs/adr/0034-viewers-whose-country-is-hidden.md)): decided, not built | #1403, card country from billing | Planned; also needs a way to recognise a hidden country |
| P2 | Copyright notices | - | Paused, local branch |
| P3 | Studio portal: studios and roles, upload, checks, approval, statistics, security, terms | #1403; storage part waits with #1408 | Studios and roles being built, statistics waiting |
| I1 | Replacing ingress-nginx (#1375) | Host choice (CF0) | On hold until the host is chosen |
| I2 | Kubernetes 1.36 before the first deployment | Scanner that knows 1.36 | Planned |
| C1 | Country-specific settings and texts | Owner | Partly |

### Own web layer and running in the cluster

The web layer is a small one of our own for the 15 services (ADR-0035, not yet in
the repository). Output must stay byte for byte the same.

| | Work | Depends on | State |
|---|---|---|---|
| W-A | Comparison of old and new output, and the shared request classes | - | Being built, local branch |
| W-B | The gateway's layers | W-A | Planned |
| W-C | Each service's own request code | W-A, #1414, #1401, #1403 | Planned |
| W-D | Calls between services: one shared client per service | - | Planned |
| W-E | Fewer round trips to Redis, same answers and limits | - | Planned |
| W-F | One write per log line, same lines | - | Planned |
| W-G | Database pool and queries, after the connection budget is written down | - | Planned |
| W-H | Sign tokens without reading the key again each time | - | Planned |
| S1 | Start in the cluster: start-up, workers, memory and CPU limits, connection settings (autoscaling and database scaling wait for hosting) | - | Being built, local branch |
| S3 | Background jobs: where and how they run | With S1 | Planned |

### Move to Cloudflare and a host

There is no data to move. "CF" numbers are the steps of ADR-0036.

| | Work | Depends on | State |
|---|---|---|---|
| CF0 | Owner: choose the host, switch on R2, add the domain, ask Cloudflare about video from R2 | - | Waiting for the owner (`oner-task.md`) |
| CF1 | Trial with a test bucket and made-up files (first on a local R2): checksums, signed uploads, multipart, one signature per film, speed from India, the USA, Europe and Australia | Real R2: CF0 | Planned |
| CF2 | Storage and delivery: signer, cache clearing, country header, picture sizes, Terraform for Cloudflare; AWS versions stay selectable | CF1, #1403 | Planned |
| CF3 | Host: Terraform for cluster, databases, Kafka and search, values, secrets; test environment, recovery rehearsal, load test | Host choice | Planned |
| Z1 | Zone on the account and in the token, table zone to site, settings per zone; one site serves all zones at first; with test data only: no real customer before the site of their zone is open | #1414, #1403, #1401 | Planned |
| Z2 | Catalogue separated from customer tables; read copy per site; each site raises its own change events and builds its own search index; a removed title disappears everywhere | Z1 | Planned |
| Z3 | Sign-in across sites; tool to move a customer | Z1 | Planned |
| Z4 | Keeping times, deletion and legal hold per zone | #1401, #1410, Z1 | Planned |
| Z5 | Settings for minors per zone | Profiles, Z1 | Planned |
| Z6 | Payments per site, totals for payouts | Z1 | Planned |
| Z7 | Server host: one site definition, five sets of values; own Kafka and search where the host has none; storage places enforced | After the host is chosen | Planned |
| Z8 | Staff access and emergency look per zone | Z1 | Planned |
| CF4 | Mail, protection of admin pages, Turnstile | CF0 | Planned |
| CF5 | Studio masters: own encryption per studio and virus scan for files over 1.9 GB; design before the portal opens | CF2 | Planned |
| CF6 | Website trial on Workers; move only if the security headers behave the same | CF2 | Planned |
| CF7 | Mark the AWS Terraform as unused; delete only with the owner's yes | CF2, CF3 | Planned |
| C-E | Encoding ladder: several picture sizes with matching bitrates, before the first launch title is encoded | - | Planned |

## 3. Rules for B1 to B4

- **One cookie.** Only what signing in needs. No advertising or tracking cookies, no outside scripts or fonts. Planned instead of a cookie banner: a page that explains the one cookie.
- A contract test fails when code stores something in the browser that is not on the list.
- The browser's "do not sell or share" signal (Global Privacy Control) switches optional measuring off without asking.
- Ask the browser what it can do; never guess from its name. A missing feature hides its button and breaks nothing.
- **Tor and VPN, owner's decision of 26 December 2026:** when the country is hidden, a paying viewer gets the titles licensed in the country of their payment card. The question already stated that signing in, browsing and the account work for everybody.
- Added by the lead agent, the owner can change it: without a card on file, titles licensed worldwide.
- Google Cast needs a script from Google: it is loaded only after a click on the Cast button.

## 4. Rules for F1 and F2

- Measure first, on one fixed commit, with scripts in this repository that anybody can run again.
- Before and after are measured in turns on the same machine; several runs each, with their spread.
- Change only what a measurement shows to be slow. No gain that can be measured: no change.
- Never faster by being less safe: password hashing, token and logout checks, encryption and limits stay as they are.

## 5. After launch

See [`POSTPONED.md`](POSTPONED.md). First: copy protection (DRM).
