# Plan: what happens next

What is being worked on, what comes after it, and in which order. The lead agent
updates this file after every group of merges. Finished work leaves this file:
it is in the git history and on the message board. Other lists:
[`STATUS.md`](STATUS.md) says what is true today, [`POSTPONED.md`](POSTPONED.md)
what comes after launch, [`oner-task.md`](oner-task.md) what only the owner can do.

**Updated:** 26 December 2026, `main` at `a4edf5ab`.
**Merged on 26 December (UTC):** #1409 refunds, #1399 country list, #1404 logout in
every service, #1413 cluster settings. #1412 (documentation) was merged late on
25 December.

## 1. Being finished now (code exists, review or fixes running)

| Order | Work | Pull request | What is left |
|---|---|---|---|
| 1 | Stricter lint rules | #1414 | Fixes running |
| 2 | Limits on sign-in attempts | #1394 | Draft: second review passed, only the conflict with `main` is left |
| 3 | Title licences by country and date | #1398 | Fixes pushed (`ab694007`), second check running |
| 4 | Upload, virus scan, encoding | #1397 | Third review done, last fixes running |
| 5 | Media storage and key emergency tool | #1408 | Review running |
| 6 | Who may play, signed video links | #1403 | After #1397 and #1398; three failing checks, conflict |
| 7 | Account deletion and data export | #1401, then #1410 | #1401 fixes running |

After #1414 every open branch merges `main` and passes the new lint before it is merged.
Other open pull requests (dependency updates, drafts, end-to-end tests) wait behind these.

## 2. Needed for launch, in this order

| | Work | Depends on | State |
|---|---|---|---|
| M1 | Customer mail: verify the address, notices. No account or payment mail is sent today | - | Assigned, no code yet |
| M2 | Password reset | M1 | Planned |
| D1 | Handling of failed events, and answers while the sign-in service is down | - | Next |
| M3 | Change the payment card, see receipts (Stripe's hosted page) | - | Planned |
| M4 | Security page: change password and e-mail address, two-step sign-in with recovery codes, signed-in devices | M1 (#1404 is merged) | Planned |
| M5 | Watching: continue where you stopped, history, "my list" saved in the account | #1403, profiles | Planned |
| M6 | Subtitles and sound track choice | #1397, #1403 | Planned |
| M7 | Help and contact page, terms and privacy pages, cookie page | Owner: support address and texts | Planned |
| B1 | Browser storage: one checked list of every cookie and stored item, no trackers, privacy signals of the browser respected | - | Next |
| B2 | Tested in Chrome, Edge, Firefox and Safari's engine, and made to work in Tor Browser, Brave and similar | - | Next, with B1 |
| B3 | Player uses what each browser offers: AirPlay, Cast, picture-in-picture, media keys, full screen on iPhone | #1403, M6 | Planned |
| B4 | Sign-in with passkeys, password managers, install as an app | M4 | Planned |
| F1 | Speed: measure everything first (benchmarks and flame graphs) | - | Measuring stack runs; first flame graphs of the gateway and the catalogue service exist, not committed yet |
| F2 | Speed: fix what the measurements show, one pull request each, measured before and after | F1 | Planned |
| P1 | Profiles: adult and teen (13 to 17) | - | Paused, local branch |
| V1 | Viewers whose country is hidden ([ADR-0034](docs/adr/0034-viewers-whose-country-is-hidden.md)): billing and playback built; the country gate and recognising a hidden address are open | #1398, #1403, card country from billing | Planned |
| P2 | Copyright notices | #1397 | Paused, local branch |
| P3 | Studio portal: studios and roles, upload, checks, approval, statistics, security, terms | #1397, #1403, #1408 (#1404 is merged) | Studios and roles being built, statistics waiting |
| I1 | AWS load balancer controller instead of ingress-nginx (#1375) | #1399, #1413 (both merged) | Planned |
| I2 | Kubernetes 1.36 before the first deployment | Scanner that knows 1.36 | Planned |
| C1 | Country-specific settings and texts | Owner | Partly |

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
