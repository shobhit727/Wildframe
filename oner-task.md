# Owner tasks

Things only the repository owner (or someone they appoint) can do. Each says what,
why, the steps and which change needs it. Remove an item when it is done. Older,
longer notes are in this file's git history. What was put off for later is in
[`POSTPONED.md`](POSTPONED.md).

Last updated: 27 December 2026.

## Before anything can go live

### 1. Open an AWS account
- **On hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)).
- **What:** an AWS account the project can use.
- **Why:** nothing can be deployed without it. The other steps in this section depend on it.
- **Steps:** create the account, turn on billing, then ask a developer to follow `docs/GO_LIVE.md`.
- **Needed by:** every deployment; #1382.

### 2. Set up the two deployment environments on GitHub
- **Partly on hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)): only the AWS role, cluster and region values. The environments and reviewers are needed with any host.
- **What:** environments named `staging` and `production`.
- **Why:** deployments are skipped until they exist. The reviewer on `production` is the manual approval.
- **Steps:**
  1. Repository Settings, Environments: create both.
  2. On `production`, add required reviewers (at least two people if you can).
  3. In each: add the secret `AWS_DEPLOY_ROLE_ARN` and the variables `EKS_CLUSTER_NAME` and `SMOKE_BASE_URL` (`AWS_REGION` is optional). A developer gets the values from AWS.
  4. In `production` also add the variable `PROMETHEUS_URL`.
- **Needed by:** #1311 (merged).

### 3. Store the production passwords and keys
- **What:** one secret named `wildframe-runtime` in each environment.
- **Why:** services refuse to start when a value is missing.
- **Steps:** have a developer create it with these entries. Never put a value in git or chat.
  - `JWT_SECRET_KEY`, `JWT_PRIVATE_KEY`, `POSTGRES_PASSWORD`, `SEARCH_CURSOR_SECRET`, `METRICS_TOKEN`, `PLAYBACK_URL_SIGNING_SECRET`
  - `STRIPE_API_KEY` (live key) and `STRIPE_WEBHOOK_SECRET`
  - `MFA_ENCRYPTION_KEY`: a new random value of 32 characters or more, different from `JWT_SECRET_KEY`. Keep a copy somewhere safe; if it is lost, two-step sign-in stops working for users who set it up.
  - `REDIS_URL` (production): the address with its password, copied from the secret that the infrastructure setup creates in AWS.
  - A second secret, `wildframe-kafka-sasl`, and a real message-server address in place of the placeholder `kafka-prod:9092`.
- **Details:** `docs/DEPLOYMENT_GUIDE.md`, "Runtime secrets".
- **Needed by:** #1340 (two-step sign-in key), #1351 (`REDIS_URL`), #1286 (all merged).

### 4. Prepare the databases
- **What:** only if a database from before already holds data you want to keep. A new, empty one needs nothing.
- **Why:** older databases lack changes the new code expects.
- **Steps:** give `docs/runbooks/database-migrations.md` to whoever runs the database. Extra one-off steps for old data:
  - analytics: run `services/analytics-service/sql/0001_client_event_key.sql`;
  - billing: the `payout_ledger` cleanup in `docs/DATABASE_SCHEMA.md`;
  - uploads and moderation: `python scripts/init_schemas.py --allow-add outbox_events.claimed_by,outbox_events.claimed_at`.
- **Needed by:** #1335, #1169, #1170, #1230 (merged).

### 5. Move the infrastructure records to one per environment
- **On hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)).
- **What:** a one-time move of the Terraform state.
- **Why:** staging must not read or change production.
- **Steps:** a developer follows `docs/runbooks/terraform-state-migration.md`; you run or approve each command.
- **Needed by:** #1312 (merged).

### 6. Set up recovery from a regional failure
- **On hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)).
- **What:** backups and a standby database in a second region, and a list of who to call.
- **Why:** without it an AWS region outage can lose data or stop the service.
- **Steps:**
  1. Accept the extra monthly cost, then have a developer apply the Terraform.
  2. Fill in "Who to call" in `docs/runbooks/disaster-recovery.md`.
  3. Choose where alerts are sent (an e-mail address or a chat channel) and tell a developer. Alert rules exist, but nothing receives them yet.
  4. Book the first restore practice.
- **Needed by:** #1309 (merged).

### 7. Keep message copies when the message server is set up
- **What:** check that existing message topics have the planned number of copies.
- **Why:** changing the setting does not always change topics that already exist.
- **Steps:** ask the developer who runs Kafka to check after rollout.
- **Needed by:** #1289 (merged).

### Say who hears the Redis memory alarm
- **On hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)).
- **What:** an SNS topic (with your address subscribed) in `redis_alarm_actions`.
- **Why:** the alarm at 70% memory notifies nobody until then; a full Redis breaks logout and sign-in.

### Check the trusted proxies on the real cluster
- **On hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)).
- **What:** staging and production trust `10.0.0.0/16` and expect an AWS load balancer directly in front of the gateway.
- **Why:** with another range or set-up all users share one rate limit (#130).
- **Steps:** have a developer compare both with the settings listed under `TRUSTED_PROXY_HOPS` in `docs/ENV_REFERENCE.md`.

### Turn on the country gate
- **Partly on hold until the hosting decision** ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)): only the AWS set-up. The country list and the sanctioned countries are needed with any host.
- **What:** open India, the US, the UK, Australia and the EU, and refuse other countries (account management stays open to existing users).
- **Why:** once this change is deployed, production refuses every request until the gate is set up.
- **Steps:** have a developer follow the three steps in `docs/DEPLOYMENT_GUIDE.md`, "Country gate". To hold a region back, remove its name from `open_regions` in `infrastructure/helm/wildframe/allowed-countries.yaml`. Territories with their own country code (for example Puerto Rico or Jersey) stay closed for now.
- **Lawyer:** fill `blocked_countries` in the same file with the sanctioned countries. They lose account management too.
- **Needed by:** #1399.

### Enter the title licences
- **What:** each studio title needs a licence saying where and when it may be shown.
- **Why:** once `titleLicence.enforce` is on, a title without a licence is hidden. It is off now.
- **Steps:** have a developer follow `docs/DEPLOYMENT_GUIDE.md`, "Title licences". Switch it on only after the country gate (#1399) is live and playback checks licences (#1403).
- **Needed by:** #1398.

## Before charging anyone (launch is paid only, so this comes before launch)

### 8. Turn on the Stripe events that end access
- **What:** three more events on the Stripe webhook endpoint.
- **Why:** refunds and lost disputes reach Wildframe only through them.
- **Steps:** in the Stripe dashboard, open the webhook endpoint and add `charge.dispute.closed`, `charge.refunded` and `refund.created` to the checkout and subscription events. Details: `docs/billing-state.md`.
- **Needed by:** #1373 (merged).

## GitHub settings

### 9. Require checks before merging
- **What:** choose which checks must pass before anything reaches `main`.
- **Why:** the `prod` rule currently requires none.
- **Steps:**
  1. Settings, Rules, `prod`: under required status checks add Backend Lint, the Backend Test jobs, Frontend CI and Security Scan.
  2. The same rule also requires a `production` deployment before merging. Turn that off until item 2 works.

### 10. Tidy up old branches
- **What:** delete merged branches.
- **Why:** more than 100 branches make it hard to see current work.
- **Steps:** Settings, General: turn on "Automatically delete head branches". Delete old merged ones from the Branches page.

## Decisions

### 12. Approve or reject the proposed decisions
- **What:** records marked Proposed in `docs/adr/`: 0001, 0008, 0010, 0011, and 0002 in #1383.
- **Why:** they stay proposals until you say yes. 0002 also asks whether to wait with the new kind of sign-in token.
- **Steps:** read the "Decision" part of each and answer yes or no.

### 13. Old consent records
- **What:** decide how long old consent records are kept and how deleting a user treats them.
- **Why:** the current period, 7 years, is a default.
- **Needed by:** #1335 (merged).

### 14. Creator payouts
- **What:** decide how creator payouts handle tax and reconciliation.
- **Steps:** a developer or adviser gives you the options; choose one. The guaranteed minimum pay is also open: see [`POSTPONED.md`](POSTPONED.md), "Before the first payout to a studio".

### 15. Old test key and password in git history
- **What:** confirm that the development certificate key and the development password that appear in old commits are not used anywhere real.
- **Why:** anything committed to a public repository must be treated as known (#788).
- **Steps:** change any that is in real use. Rewriting history is your call and is not automated.

## To arrange

### 16. An address for copyright notices
- **What:** an address where copyright owners can send notices.
- **Why:** the request pages need somewhere to point.
- **Steps:** choose or create the address and tell a developer. See [`POSTPONED.md`](POSTPONED.md) (takedown requests).
- **Needed by:** #1026.

### 17. A way to collect sales tax
- **What:** choose how sales tax is collected.
- **Why:** it has to be chosen before the first sale.
- **Steps:** have a developer or adviser list the options, then choose one. See [`POSTPONED.md`](POSTPONED.md) (sales tax).

### 18. An ID check provider
- **What:** a service that checks identity, for 18+ titles in India and Germany.
- **Why:** those titles stay hidden there until it exists.
- **Steps:** have a developer compare providers, then choose one. Dates and related work: [`POSTPONED.md`](POSTPONED.md).

### 19. Stripe test keys for a trial run
- **What:** test-mode keys from your Stripe account.
- **Why:** payments have only been tested against a stand-in for Stripe.
- **Steps:** copy the test keys in the Stripe dashboard and store them as a secret for the developer. Never send them in chat or commit them. See [`POSTPONED.md`](POSTPONED.md) (test payments).
- **Needed by:** #1252.

### 20. Confirm the price and the creator share on the front page
- **What:** the front page shows $7.99 a month and at least 55% of net subscription revenue to creators.
- **Why:** visitors read both as promises.
- **Steps:** say yes, or give the figures to show instead.

### 21. A support e-mail address
- **What:** an e-mail address customers can write to.
- **Why:** the help page needs it.
- **Steps:** choose or create the address, decide who reads it, and tell a developer. See [`PLAN.md`](PLAN.md), M7.

### 22. A mail service for customer mail
- **Amazon SES is replaced** by any SMTP provider; Cloudflare Email Service is a candidate (beta). See [ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md).
- **What:** a mail provider with SMTP, to send mail to customers.
- **Why:** address verification, password reset and notices need it.
- **Steps:**
  1. Choose the provider and the domain mail is sent from.
  2. Verify the domain with the provider and add its SPF, DKIM and DMARC records where the domain's DNS is managed.
  3. Check the provider's sending limit is high enough.
  4. Tell a developer the sending address, and store the sending credentials with the other production secrets (item 3).

### 23. Studio contracts and viewers whose country is hidden
- **What:** contracts with studios must allow this: a paying viewer whose country is hidden (Tor, VPN) watches what is licensed in the country of their payment card.
- **Why:** you decided so on 26 December 2026 ([ADR-0034](docs/adr/0034-viewers-whose-country-is-hidden.md)).
- **Steps:** have this written into the studio contracts before they are signed. If one is already signed, agree it as an addition.

## Before uploads can become playable titles

### 24. Deployment steps for the upload pipeline
- **What:** add `CONTENT_INTERNAL_TOKEN` and `STREAMING_INTERNAL_TOKEN` (different, 32+ characters each) to the `wildframe-runtime` Secret; create the media bucket and give media-pipeline read access to the uploads bucket and write access to the media bucket; run `alembic upgrade head` for `content_db`, `uploads_db` and `streaming_db`; run a ClamAV daemon that media-pipeline can reach (`CLAMAV_ADDRESS`). The daemon is not part of the chart, which closes every pod by default: give its pod (label `app: clamav`) a network rule that lets media-pipeline in on port 3310 and one that lets it fetch signature updates.
- **Why:** without these no upload finishes processing.

### 25. Set up the virus scanner's limits
- **What:** in `clamd.conf` set `AlertExceedsMax yes`, `ScanArchive yes`, `MaxFileSize 2000M`, `MaxScanSize 2000M`, `StreamMaxLength 2000M` and `MaxScanTime 600000` (10 minutes, in milliseconds).
- **Why:** without the first two no video is processed, because the scanner would not say which files it skipped. A file above any of the limits is refused. Where several scanners answer at one address, give all of them the same settings.
- **Very large files:** those above 1.9 GB are refused until the studio portal has Amazon GuardDuty Malware Protection for S3 scan large masters (up to 100 GB per file); nothing to decide now. Amazon GuardDuty is replaced: a scan for large files will be designed before the studio portal opens ([ADR-0036](docs/adr/0036-cloudflare-storage-delivery-protection.md)).

### 26. Approve each new video
- **What:** an admin approves every new or replaced file before viewers can play it (`POST /api/v1/title-versions/{upload_id}/approve` on content-service).
- **Why:** processing an upload does not publish it.
- **Care with originals:** never unpack or run anything from an uploaded original; the scan does not open password-protected or embedded compressed data.

### 27. Switch on R2 in Cloudflare
- **What:** switch on R2, Cloudflare's file storage, in your Cloudflare account.
- **Why:** films and pictures will be stored there, and the first tests need it.
- **Steps:**
  1. In the Cloudflare dashboard open R2 and switch it on. It needs a payment card; use is free up to 10 GB.
  2. Never put keys in chat or in the repository. A developer says where to store them.

### 28. Add the domain to Cloudflare
- **What:** add the website's domain to Cloudflare.
- **Why:** DNS, certificates, protection and video delivery run through it.
- **Steps:**
  1. In the Cloudflare dashboard add the domain.
  2. Ask a developer to compare the DNS records Cloudflare found with the current ones.
  3. Then change the name servers where the domain was bought.

### 29. Ask Cloudflare about video from R2
- **What:** a written answer that our films may be delivered this way.
- **Why:** Cloudflare's terms restrict video; we need it in writing before launch.
- **Steps:** send this to Cloudflare sales or support and keep the answer:

  > We plan to store our own licensed films in R2 and serve them through your CDN on our own domain, with signed links, to our viewers. May we do this on a Pro or Business plan? Are there limits on traffic or requests we should know about? Please confirm in writing.

### 30. Open the account at the chosen server host
- **What:** an organisation and billing account at the server host. The host is open: Google Cloud is proposed and is being compared with Amazon Web Services.
- **Why:** the services and databases need servers in five places ([ADR-0037](docs/adr/0037-servers-on-five-continents.md)).
- **Steps:**
  1. Create an organisation and a billing account in your own name.
  2. Set a budget alert.
  3. Do not create servers by hand.
  4. Never put keys in chat or in the repository.
