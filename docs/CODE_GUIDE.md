# Code guide: what is where, and what to be careful with

This guide is for someone who opens the project for the first time and does not want to read every
line. Every code file starts with a short text that says what the file does. Longer functions have a
comment above them or numbered steps (`Step 1`, `Step 2`) inside.

For a full reading order, see [`CODEBASE_LEARNING_OUTLINE.md`](../CODEBASE_LEARNING_OUTLINE.md). To
start the project on your computer, see [`QUICKSTART.md`](QUICKSTART.md).

## How a click travels through the system

1. The browser shows a page from `apps/web` (Next.js).
2. The page calls `apps/web/src/api/client.ts`. This is the only place that talks to the servers.
3. The call goes to `services/api-gateway`. It checks the sign-in, the country and the number of
   requests, then passes the call on to the right service.
4. The service answers from its own PostgreSQL database. Every service has its own.
5. If other services must know about a change, the service sends an event through Kafka.

## Almost every service looks the same inside

| File or folder | What it is |
|---|---|
| `app/main.py` | the start of the service. Read its first lines to learn what the service does |
| `app/api/` | the web addresses (routes) the service answers |
| `app/services.py` or `app/services/` | the rules: what is allowed, what happens in which order |
| `app/repositories.py` or `app/repositories/` | reading from and writing to the database |
| `app/models.py` or `app/models/` | the database tables |
| `app/schemas.py` or `app/schemas/` | the shape of questions and answers |
| `app/core/settings.py` | all settings, read from environment variables |
| `migrations/` | the steps that change the database tables |
| `tests/` | the tests of this service |

Small services leave some of these out. `api-gateway` has no database and passes calls on in
`app/api/gateway_routes.py`.

## The services

| Service | What it does | Start reading at | Be careful with |
|---|---|---|---|
| `api-gateway` | the one entrance for all calls | `app/middleware.py` | finding the real address of the caller, request limits, the age and country rules |
| `auth-service` | sign-in, sessions, tokens, second sign-in step | `app/security/__init__.py` | the names inside the token, the key handling for the second step |
| `user-service` | profiles, devices, preferences | `app/api/routes/__init__.py` | the check that a session is still valid |
| `content-service` | the catalogue: titles, episodes, rights per country | `app/services/__init__.py` | rights and licences, the outbox that sends events |
| `search-service` | search, with Elasticsearch | `app/core/event_consumer.py` | what happens when an event fails, the shape of the search index |
| `streaming-service` | decides whether a title may play, and gives the address of the video | `app/core/licence.py` | the licence check before playback |
| `media-pipeline` | turns an uploaded film into streamable video | `app/services.py` | leases (two workers must never do the same job), the ffmpeg safety checks |
| `uploads-service` | receives large files in parts | `app/services.py` | finishing an upload, the check that the creator may upload |
| `billing-service` | subscriptions, purchases, refunds, payouts, with Stripe | `app/services.py` | everything: this is money. Run the billing tests after every change |
| `creators-service` | creator accounts, milestones, payouts, invitations | `app/services.py` | the payout calculation, and that nothing is paid twice |
| `moderation-service` | reports, decisions, strikes | `app/services.py` | sending a decision to the other services |
| `recommendation-service` | personal lists of titles | `app/services.py` | the rule that decides when a list is too old |
| `notification-service` | e-mail and messages in the app | `app/services.py` | the format of delivery errors, the daily e-mail limit |
| `analytics-service` | counts views and events | `app/services.py` | the key that stops double counting |
| `admin-service` | user control, alerts, settings, audit log | `app/services/admin.py` | the order of saving and sending events, the audit log |

## The other folders

| Folder | What it is |
|---|---|
| `apps/web` | the website. `src/app` holds the pages, `src/components` the building blocks, `src/stores/auth.ts` who is signed in |
| `packages/sdk` | code that all services share: token checks, events, logs. A change here changes every service |
| `infrastructure` | Helm charts, Terraform, Grafana, Caddy |
| `deployments` | the Docker Compose files for your computer |
| `scripts` | helpers: certificates, database set-up, demo data |
| `.github` | the automatic checks on GitHub |
| `load-tests` | tests with many visitors at once |
| `tests/contract` | tests that check that services and files fit together |

## Code that exists but is not connected yet

These files have routes, but no `app/main.py` includes them. No request reaches them. Do not connect
one without adding the sign-in check and tests first.

| Service | Files in `app/api/routes/` |
|---|---|
| `admin-service` | `documents.py`, `eu.py`, `india.py`, `processors.py`, `transfers.py` |
| `analytics-service` | `dsar.py`, `tracking.py` |
| `auth-service` | `age.py`, `dsar_verify.py` |
| `billing-service` | `billing_tiers.py`, `commerce.py` |
| `content-service` | `ads.py`, `dsar.py`, `reviews.py` |
| `creators-service` | `onboarding.py`, `payout.py` |
| `moderation-service` | `dmca.py` |
| `streaming-service` | `drm.py`, `maturity.py` |
| `user-service` | `child.py`, `dsar.py`, `privacy.py` |

## Scripts that do not work as they are

- `start_services.sh`, `backend-quickstart.sh`, `run_tests.sh` and `run_all_tests.sh` contain a
  fixed folder of another computer. Use the commands in [`QUICKSTART.md`](QUICKSTART.md) and
  [`HOW_TO_RUN_TESTS.md`](../HOW_TO_RUN_TESTS.md).
- `scripts/dev/auth-e2e.js` has a typing error in line 34 and does not start.

## Unfinished work

Unfinished work is not on `main`. It is on its own branches. The list with the state of each branch
is in [issue 1437](https://github.com/shobhit727/wildframe/issues/1437), and everything that is open
is in [issue 1509](https://github.com/shobhit727/wildframe/issues/1509).

## Before you change something

1. Make a new branch: `git switch -c fix/short-name`.
2. Read the first lines of the file and the comments of the function.
3. Change it, and change the comment if it is no longer true.
4. Run the tests of that service from its own folder.
5. If you changed a table, add a migration. If you changed `packages/sdk`, test every service.
