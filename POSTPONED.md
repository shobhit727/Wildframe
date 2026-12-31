# Postponed: what we will add later

What was deliberately left out for now, ordered by when it is due. **Whoever
postpones something adds it here in the same change; whoever builds it removes
it.** Work already in progress in an open pull request is not listed, only what
it leaves for later. Tasks only the owner can do are in [`oner-task.md`](oner-task.md).

Checked against `main` on 25 December 2026; rows added or changed on 26 December
were checked that day. "#123" is an issue or pull request on GitHub.

## First after launch

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Content protection (DRM) | Launch does not wait for it | First large item after launch; needs a vendor | ADR-0031, `docs/DRM_SCOPE.md` | DRM setting records only; no protection |

## Due before launch

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Portal where studios upload, manage titles and see figures | Part of launch | Before launch | Owner decision, 25 December 2026 | Contracted creator accounts and uploads |
| A "needs DRM" setting per title; such a title cannot be released | Comes with launching before DRM | Before launch | ADR-0031 | Not built |
| 18+ titles only after a credit card or an ID check | Profiles and age evidence are not built yet | Before launch | Owner decision, 25 December 2026 | Not built |
| Choose how sales tax is handled | Owner: "Decide later" | Before the first sale | Owner decision, 25 December 2026 | Nothing chosen |
| First set-up on AWS and the first test on real servers | No AWS account yet | Owner opens the account | `oner-task.md`, `docs/GO_LIVE.md`, #1110, #1112, #1124 | Terraform, Helm charts and deploy workflow |
| Move the infrastructure records to one per environment | Needs AWS access | With the AWS set-up | `docs/runbooks/terraform-state-migration.md`, #1312 | Separate settings files per environment |
| Test payments with real Stripe test keys | Tests so far stand in for Stripe | Owner provides test keys | #1252, #1373 | Stripe integration |
| Accept or reject the load balancer and post-quantum record | Waiting for the owner's answer | Before the load balancer is deployed | ADR-0002 (#1383), #1382 | In open pull requests only |
| Operator guides and load tests | Product work came first | Before real users | #1264, #1262, `STATUS.md` | Some runbooks |
| Server and network settings still to finalise | Needs the real accounts | With the AWS set-up | #1109, #1111, `STATUS.md` | Partly, in `infrastructure/` |
| Rupee prices for India | Left for a later change | Before launch: India is a day-one country | #1373 | Not built |
| Rules for renewing Indian card payments | Left for a later change | Before launch | #1373 | Not built |
| Choose where alerts are sent (e-mail or chat channel) | No receiver chosen | Before real users | `docs/runbooks/disaster-recovery.md` | Alert rules in `infrastructure/prometheus/rules/` |
| Finish the age check on restricted pages | Sign-ins carry no age yet, so these pages refuse everyone | Before launch, with profiles | #1023 | The check is connected in the API gateway |
| Decide how copyright owners send takedown requests | Waiting for the owner's decision | Before launch | #1026 | Request pages are written, not connected |

## On hold until the hosting decision

Paused on 27 December 2026: a move to Cloudflare and a standard host was agreed
([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)); servers are
planned in India and on four other continents (host and design: ADR-0037). Nothing is removed. The AWS rows in the tables above are on hold
too.

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Media storage buckets, per-studio keys, key emergency tools | AWS-specific | Hosting decision | #1408 | In an open pull request only |
| Load balancer in front of the API, and replacing ingress-nginx | AWS-specific | Hosting decision | #1382, #1375 | In an open pull request only |
| Delivery set-up for video, pictures and the website | Was planned on CloudFront; moves to Cloudflare | `PLAN.md`, CF2 | [`PLAN.md`](PLAN.md) | Video distribution in Terraform |
| Autoscaling and database scaling in the cluster | Depends on the host | Hosting decision | [`PLAN.md`](PLAN.md), S1 | Partly, in `infrastructure/` |
| Server site in Sao Paulo (decided by the owner on 27 December 2026) | Planned | Opens when South America opens | [ADR-0037](docs/adr/0037-servers-on-five-continents.md) | Nothing |
| Amazon SES for customer mail | Replaced by any SMTP provider | Not planned | `oner-task.md`, item 22 | Nothing |

## Before the first payout to a studio

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Set the guaranteed minimum pay | Owner: "Decide later" | Before the first payout; built as a setting with no default | Owner decision, 25 December 2026 | Payout records |
| Payouts to studios abroad | Owner: "Plan later" | Before the first such payout | Owner decision, 25 December 2026 | Payout records |

## Due by 13 May 2027

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Choose an ID check provider | None chosen | Before the two items below | Owner decision, 25 December 2026 | Nothing |
| ID check for a teen's parent in India | Needs the provider | By 13 May 2027 | #1259, ADR-0013 | Nothing that checks identity |

## Lint, step 2

Old findings are frozen, so new code is already held to these rules. What is left
is fixing the old ones and turning on more checks. Counts from 26 December 2026.

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Fix the frozen ruff findings (4,276; most: I001 579, ANN201 285, SIM117 220, PLC0415 211, G004 187) | Would conflict with every open pull request | When few are open | `AGENTS.md` section 18.1 | `scripts/ci/lint_baseline.json` |
| Fix the frozen ESLint findings (737, of them 19 floating and 16 misused promises) | Same | Same | `AGENTS.md` section 18.1 | `apps/web/eslint-suppressions.json` |
| Require type annotations in mypy (`disallow_untyped_defs`: about 466 errors in 15 services) | Not part of step 1 | After the ruff ANN findings fall | This table | Not switched on |
| Remove unused mypy settings from the root `pyproject.toml` | CI reads each service's own file, so a run cannot prove them unused | With the item above | `.github/workflows/ci-cd.yml` | Settings still there |

## Months 7 to 12 after launch

The existing free-plan and ads code is **kept and only switched off**. Do not
delete it. The switch, `FREE_PLAN_ENABLED`, is not built yet.

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Free plan with ads, in steps | Paid only at launch | Months 7 to 12 | ADR-0021, ADR-0014 | Free tier in billing; ad records and routes in content-service |
| Card check for the free plan | Belongs to the free plan | With the free plan | ADR-0013 | Not built |
| Personalised ads for adults who choose them | Belongs to the free plan | With the free plan | ADR-0014 | Not built |
| Ads for teens based only on the title being watched | Belongs to the free plan | With the free plan | ADR-0014 | Not built |

## Later, no date set

| What | Why later | When, or what must happen first | Described in | Already in the code |
|---|---|---|---|---|
| Watermarked previews for outsiders, 4K, files over 100 GB | Not needed for the first portal | After the portal | Owner decision, 25 December 2026 | Nothing |
| Lint rules, second step: import order, newer syntax, log format | First step comes first | Unless the first lint change already adds it | Owner decision, 25 December 2026 | Ruff settings in `pyproject.toml` |
| Yearly plans, free trials and intro discounts | Monthly plans only at launch | Owner decides to add them | Owner decision, 25 December 2026 | A trial-length field on plans |
| 18+ titles in India and Germany | Hidden until there is an ID check | After the ID check provider | Owner decision, 25 December 2026 | Nothing |
| More countries | Day one is India, US, UK, Australia and the EU | Owner opens a country | ADR-0012, #1399 | Country setting (#1399) |
| Small territories such as Puerto Rico and Jersey | Not part of day one | With more countries | ADR-0012, #1399 | Nothing specific |
| Settle the list of countries that are blocked completely | Not settled | With the country setting | #1399 | `blocked_countries` in the country file (#1399), empty |
| UPI payments in India | Card payments first | Owner decides, then a later change | #1373 | Nothing |
| Switch on title licence enforcement | No real licences entered yet | After real licences are entered and the country setting is live | #1398 | Licence tables; the check is in #1398 |
| Our own Tor onion address (`.onion`) | Not needed to use the site with Tor | No date set | Lead agent's plan, 26 December 2026 | Nothing |
| Unsubscribe link | No advertising mail is sent | Before any advertising mail is sent | Lead agent's plan, 26 December 2026 | Nothing |
| Push and SMS notifications | No provider chosen | No date set | Lead agent's plan, 26 December 2026 | Channel classes in notification-service that answer "not configured" |
| Filters by year and rating | Not needed for launch | No date set | Lead agent's plan, 26 December 2026 | Search filters by content type only |
| Text reviews | Star ratings only at launch | Owner decides to add them | ADR-0015 | Review table; old text is kept but not shown |
| Post-quantum cryptography, later phases | Some wait on suppliers or a trigger | After ADR-0002 is accepted | #1375 to #1380 | Nothing from these phases |
| Full end-to-end test work | Still being finished | #1233, then #1250 | ADR-0011 | In those pull requests |
| Make the repository private | Owner keeps it public for now | Owner decides | `Message-board.md`, 23 December | Not applicable |
| Family, privacy and age screens that exist but are not connected | Waiting on profile work | With profiles | #1251, #1259 | Code exists, not switched on |
| Gateway `AuthenticationMiddleware` | Left in place on purpose, unused | Decide when the gateway is next changed | `services/api-gateway/app/middleware.py` | Written and tested, not used |
| Streaming maturity routes | Left in place on purpose, not connected | With age checks at playback | `services/streaming-service/app/api/routes/maturity.py` | Written and tested, not connected |

## Decided against, do not build

- Profiles for children under 13 ([ADR-0013](docs/adr/0013-adult-accounts-with-teen-profiles.md)).
- Open public uploads ([ADR-0016](docs/adr/0016-contracted-studios-and-creators-only.md)).
- A separate screen for parents to see what a teen profile watched: the account
  holder can open the profile (owner, 25 December 2026).
