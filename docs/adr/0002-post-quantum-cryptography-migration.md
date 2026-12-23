# ADR-0002: Post-quantum cryptography migration

| Field | Value |
|---|---|
| Status | **Proposed**; not accepted until the approvals in [§8](#8-approvals-required) are recorded |
| Date | 2026-12-23 |
| Scope | Every use of cryptography in the repository and its planned AWS deployment |
| Related | #1382 (API load balancer), #1375 to #1380 (phases), ADR-0001 (edge), #1352 and #1354 (PyJWT) |
| Supersedes | none |

Vendor facts were read on **2026-12-23** and carry a tag `[Sn]` resolved in
[§9](#9-sources). They change quickly: read them again before acting. Anything
not confirmed from a primary source is marked **UNVERIFIED**. This record
changes no configuration, and nothing has been applied to an AWS account.

## 1. Context

A large quantum computer would break the public-key algorithms in use today:
RSA, elliptic-curve signatures and elliptic-curve key exchange. None is known
to exist. Two kinds of use need different urgency:

- **Key exchange protects secrecy.** Someone can record encrypted traffic now
  and decrypt it once such a machine exists. The harm starts today, so this
  comes first.
- **Signatures prove origin.** They are checked when used. A recording gives an
  attacker nothing; a forgery needs the machine to exist while we still accept
  the old algorithm. This can wait, but not indefinitely.

Symmetric encryption, hashes and HMACs are not broken. NIST says AES-128 "will
remain secure for decades to come" and does not ask for larger keys [S1].

NIST's final transition report (IR 8547, October 2026) is reported to deprecate
RSA and elliptic-curve algorithms after 2030 and disallow them after 2035 [S2].
The dates come from published summaries; the report's own text is
**UNVERIFIED** here.

## 2. Inventory

"Record now" means traffic recorded today could be decrypted later.

### 2.1 Key exchange: urgent

| Link | Today | Record now? | Controlled by | State of post-quantum support |
|---|---|---|---|---|
| Browser to CloudFront (video) | TLS, policy `TLSv1.2_2021` (`infrastructure/terraform/main.tf`) | Yes | AWS, browser | **Already offered.** Every CloudFront policy offers X25519MLKEM768 to TLS 1.3 clients [S3] |
| CloudFront to S3 | TLS | Yes | AWS | "Coming soon" [S4] |
| Browser to API | **Undefined on `main`.** Production enables an `nginx` Ingress without a `tls:` block; no load balancer is defined | Yes, or readable today if nothing terminates TLS | Us, AWS | Decided in [§3.1](#31-what-terminates-tls-for-the-api): an ALB with a hybrid policy [S5], built in #1382 |
| Load balancer to the gateway pod | Plain HTTP inside the VPC (planned) | Readable by anyone inside the network | Us | Same position as service to service below |
| Services to Aurora | TLS forced (`rds.force_ssl`), version 15.6 | Yes, from inside the VPC | Us, AWS | Needs Aurora PostgreSQL 18 and a changed `ssl_groups` [S7] |
| Services to Redis | ElastiCache requires TLS; the chart renders `redis://` (#1277) | Yes, once TLS works | Us, AWS | Control plane only; client connections not listed [S4] |
| Services to Kafka | Configurable; no production broker (#1112) | Yes, once TLS works | Us | Amazon MSK is not on the AWS list [S4]. Java gets it in OpenJDK 27 [S8]; our development broker runs Java 11 |
| Services to S3, KMS, Secrets Manager | TLS through boto3 | Yes | AWS, us | Endpoints support it [S4][S9]. Our base image has OpenSSL 3.5.6, which offers it by default |
| Services to Stripe | TLS | Yes | Stripe | Our client offers it. Stripe's side is **UNVERIFIED** |
| Service to service in the cluster | Plain HTTP | Readable today by anyone inside the network | Us | No key exchange to migrate. Encrypting it is a separate decision |
| Development (Caddy) | Self-signed RSA-2048 certificate | No real data | Us | Already negotiated by `caddy:2` (2.11.9) |

### 2.2 Signatures: must change before a quantum computer exists

| Use | Today | Controlled by | Note |
|---|---|---|---|
| Access, refresh, step-up, MFA and email tokens | RS256, RSA-2048; `packages/sdk/wildframe_auth`, `services/auth-service/app/security` | Us | Lifetimes from 5 minutes to 7 days. The public key is published in the JWKS, so a quantum computer could derive the private key |
| Public TLS certificates | ACM: RSA or ECDSA only [S10] | AWS, browsers | Chrome plans Merkle Tree Certificates, not post-quantum X.509, in its root store [S11] |
| Database, cache and broker certificates | RSA or ECDSA | AWS, or us for a self-run broker | Changes with the vendor |
| Images, commits, releases | Not signed; actions and base images pinned by SHA | Us | SHA-256 digests are not broken |
| CloudFront signed URLs or cookies | None configured | Us | If added, keep lifetimes short |

### 2.3 Not broken: no change

| Use | Algorithm |
|---|---|
| KMS keys for EKS secrets, Aurora, Redis, S3, logs, backups | Symmetric AES-256; none is asymmetric |
| Stored MFA secrets | Fernet: AES-128-CBC with HMAC-SHA-256. The key requirement is tracked in #1307 |
| Passwords | bcrypt. Not memory-hard, but a quantum computer does not break it. Argon2id would be an ordinary improvement, not part of this work |
| Playback URLs, search cursors | HMAC-SHA-256 |
| Stripe webhooks | HMAC-SHA-256, defined by Stripe |
| Stored token digests | SHA-256 |

## 3. Decisions

1. **Key exchange first, always hybrid.** X25519MLKEM768 combines the classical
   and the new algorithm, so it is no weaker than today if either one fails.
2. **Keep TLS 1.2 allowed on public endpoints.** Requiring TLS 1.3 would
   disconnect older smart TVs and phones. Those clients keep classical key
   exchange, a gap we accept and measure.
3. **Leave the CloudFront policy as it is.** Newer policies add nothing for
   post-quantum protection.
4. **Do not sign tokens with ML-DSA yet** ([§4](#4-token-signing-not-yet)).
   Prepare the code so that the change is safe later.
5. **No hand-written cryptography**, and no unaudited library in production.
   Use only what OpenSSL, `cryptography`, AWS and our JWT library ship.
6. **Leave symmetric encryption, HMACs and password hashes alone.**

7. **An AWS Application Load Balancer terminates TLS for the API**
   ([§3.1](#31-what-terminates-tls-for-the-api)).

### 3.1 What terminates TLS for the API

**Decision (2026-12-23):** an Application Load Balancer (ALB), created by the AWS
Load Balancer Controller, with policy
`ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09`. The owner left this choice to us.

**Why:** AWS operates and patches the part that faces the internet. It offers
the hybrid today and still accepts TLS 1.2 [S5]. It attaches to AWS WAF and ACM,
and Cloudflare (ADR-0001) can be put in front later without replacing it.

| Alternative | Why it lost |
|---|---|
| Keep ingress-nginx | Retired in March 2026; no security fixes |
| Another in-cluster controller (Traefik, Envoy Gateway) | We would patch an internet-facing TLS server ourselves, and it would still need an AWS load balancer in front |
| Network Load Balancer | Offers the hybrid too, but cannot route by path or redirect HTTP, so it would still need a controller behind it |
| Cloudflare only | Still needs an origin with TLS. ADR-0001 is not accepted, and the plan and DNS are open. It fits in front of the ALB |
| CloudFront in front of the API | Adds a second layer that still needs an origin, and competes with Cloudflare in ADR-0001 |
| EKS Auto Mode | AWS would run the controller too, but it changes how the whole cluster gets its nodes. AWS does not support moving existing load balancers to it later [S15] |

**We tried to prove the choice wrong.** Nothing blocks it:

| Concern | Finding |
|---|---|
| Request limits | ALB: 16 KB per header, 64 KB for all headers [S16]. The gateway's own limits are not higher (8 KB and 64 KB), and an ML-DSA-65 token still fits |
| Uploads | Video parts go straight to S3 through signed URLs. The gateway takes at most 5 MiB (10 MiB for multipart) |
| Timeouts | The gateway gives up on a service after 30 s; the ALB waits 60 s |
| Idle connections | **Needed a fix.** gunicorn closes them after 2 s, and an ALB reusing one answers 502. Reproduced locally; the gateway now waits 75 s |
| WebSocket and server-sent events | Not used today. An ALB supports WebSocket |
| Client address | **Needed a fix.** Every client would share the ALB's address and one rate limit. The gateway now trusts `X-Forwarded-For` from the ALB's subnets only: 1 trusted hop, 2 with Cloudflare |
| WAF | **Needed a fix.** The AWS common rules block bodies over 8 KB, so that rule only counts. The WAF inspects only the first 8 KB of a body [S17] |
| Cost | About $35 a month before traffic [S18] |
| Cloudflare in front | The ALB must then refuse everyone else: allow only Cloudflare's addresses and require its client certificate, which an ALB can verify [S19]. Steps in `docs/runbooks/alb-ingress.md` (#1382) |

**What it costs us:** the controller runs in our cluster and is ours to upgrade.
Traffic from the ALB to the gateway is plain HTTP inside the VPC, like all
service-to-service traffic today.

## 4. Token signing: not yet

Measured with `cryptography` 50.0.0 (OpenSSL 4.0.1) on our real claim sets with
a sample email address. Times are median CPU time on a shared machine.

| | RS256 | ML-DSA-44 | ML-DSA-65 | ML-DSA-87 |
|---|---|---|---|---|
| Signature, bytes | 256 | 2420 | 3309 | 4627 |
| Access token, bytes | 837 | 3727 | 4912 | 6670 |
| Refresh token, bytes | 765 | 3655 | 4840 | 6598 |
| Sign, µs | 332 | 585 | 960 | 1272 |
| Verify, µs | 36 | 168 | 215 | 506 |

| Limit | Value | ML-DSA-65 |
|---|---|---|
| Browser cookie (refresh token) | 4096 bytes | **Does not fit** |
| `MAX_REFRESH_TOKEN_LENGTH` in `apps/web` | 2048 characters | **Rejected**; ML-DSA-44 is too |
| Gateway `MAX_HEADER_FIELD_SIZE` | 8192 bytes | Fits, with less room for new claims |
| Gateway `MAX_HEADER_TOTAL_SIZE` | 65536 bytes | Fits |

Verification cost is not the obstacle. The reasons to wait are:

- Waiting loses nothing: a recorded token has expired long before anyone could
  attack it.
- RFC 9964 standardised ML-DSA for JOSE in May 2026 [S12] and `cryptography`
  has ML-DSA in its wheels since 48.0.0 [S13], but PyJWT 2.15.1, the current
  release, does not support it, nor does its main branch [S14].
- Every API request would carry about 4 KB more.

**Trigger.** Start when a maintained JWT library ships RFC 9964 support **and**
phase 4 is done **and** the date is 2029-01-01 or later. A credible report that
RSA-2048 can soon be broken overrides all three.

### 4.1 What phase 4 must build, after #1352 and #1354 merge

- **One algorithm per key id.** Every published key carries `alg`, and its key
  type must match. The token header must name the same algorithm, and the decoder
  is given only that one. A single global list is safe with one entry and unsafe
  with two.
- **The allowed list lives in code.** Configuration may narrow it, never widen it.
- **auth-service verifies through the key set**, not `settings.JWT_ALGORITHM`.
  Otherwise changing the setting logs out every user.
- **Two keys in the JWKS**, the second for verification only at first. A
  malformed `JWT_PREVIOUS_JWKS` must stop startup; today it is ignored silently.
- **Opaque refresh tokens.** The server already finds them by SHA-256 hash, so
  they need not be JWTs, and the cookie limit disappears.

### 4.2 Rollout order, for phase 5

1. Deploy verifiers that accept both algorithms, everywhere.
2. Publish the ML-DSA key. Wait longer than the JWKS cache time (300 seconds).
3. Sign new tokens with it.
4. Wait for the longest token lifetime (7 days), then remove the RSA key.
5. Remove RS256 from the allowed list.

**Protection starts only at step 5**: until then a forged RS256 token would be
accepted. To roll back before step 4, sign with RSA again. After step 5, first
restore RS256 to the verifiers, then publish the RSA key, then sign with it.

## 5. Phases

| Phase | Work | Tracked in | When |
|---|---|---|---|
| 0 | Tests hold every TLS setting in place | #1382 | Ready for review |
| 1 | ALB with the hybrid for the API; ingress-nginx removed | #1375, #1382 | Code ready for review; applying it needs AWS access |
| 2 | Aurora PostgreSQL 18 with hybrid `ssl_groups` | #1376 | Next major database upgrade |
| 3 | Redis and Kafka | #1377 | When AWS or the chosen broker supports it |
| 4 | Token verification bound to one algorithm per key, opaque refresh tokens | #1378 | After #1354 |
| 5 | ML-DSA token signing | #1379 | On the trigger in §4 |
| 6 | Post-quantum certificates and artifact signatures | #1380 | When vendors offer them |

## 6. What we cannot control

- **Browsers and devices.** Chrome and Edge 131, Firefox 132, and Safari and iOS
  26 support the hybrid [S8]. Older clients and most older TVs do not, and their
  traffic stays recordable.
- **Public certificates**, until browsers and ACM offer a post-quantum kind.
- **CloudFront to S3, ElastiCache and MSK**, until AWS adds support.
- **Stripe's endpoints.**
- **Traffic already recorded.** Nothing done now protects it.

### Clients each policy cuts off

| Policy | Cut off |
|---|---|
| CloudFront `TLSv1.2_2021` (kept) | TLS 1.0 and 1.1. Applies only with our own certificate; with the default one CloudFront forces the `TLSv1` policy |
| ALB `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09` (chosen) | TLS 1.0 and 1.1, and TLS 1.2 clients without ECDHE with AES-GCM. Expected: Internet Explorer 11 on Windows 7/8.1, Safari 8 and older, Android 4.3 and older (**UNVERIFIED**) |
| Any policy requiring TLS 1.3 (not chosen) | Every TLS 1.2-only client, including many older TVs |

## 7. Consequences and rollback

- Hybrid key exchange adds about 1.2 KB in each direction to a new TLS
  handshake, and nothing to later traffic on the connection.
- Some old network equipment mishandles the larger first message. Browsers
  already send it by default, so our setting does not add that risk.

| Phase | Rollback |
|---|---|
| 0 | Revert the commit; no deployed resource uses it |
| 1 | Before anything is applied: revert. After: set `alb_ssl_policy` to another accepted policy; clients use it on their next connection. Removal is in the runbook |
| 2 | Restore the default `ssl_groups`; no reboot. The major version upgrade needs its own plan |
| 4 | Revert. RS256 stays the only algorithm throughout |
| 5 | The order in §4.2 |

## 8. Approvals required

| Decision | Approver | Status |
|---|---|---|
| Accept this ADR | Owner | NOT RECORDED |
| Edge for the API hostname (#1375) | Owner | Delegated on 2026-12-23: "You decide, I trust your judgment on this." Decided in §3.1 |
| Keep TLS 1.2 allowed for older devices | Owner | Approved on 2026-12-23: "Yes, keep TLS 1.2" |
| Wait with ML-DSA tokens until the trigger in §4 | Owner | NOT RECORDED |

The two answers above were passed on by the coordinating agent.

Review this record every six months, and at once if a trigger fires.

## 9. Sources

All read 2026-12-23.

| Tag | Source |
|---|---|
| S1 | NIST post-quantum FAQ: <https://csrc.nist.gov/projects/post-quantum-cryptography/faqs> |
| S2 | NIST IR 8547: <https://nvlpubs.nist.gov/nistpubs/ir/2026/NIST.IR.8547.pdf>; dates from <https://postquantum.com/security-pqc/nist-ir-8547-final/> |
| S3 | CloudFront protocols and ciphers: <https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/secure-connections-supported-viewer-protocols-ciphers.html> |
| S4 | AWS service readiness: <https://aws.amazon.com/security/post-quantum-cryptography/aws-pq-readiness-confidentiality/> |
| S5 | ALB security policies: <https://docs.aws.amazon.com/elasticloadbalancing/latest/application/describe-ssl-policies.html> |
| S6 | Cloudflare to origin: <https://developers.cloudflare.com/ssl/post-quantum-cryptography/pqc-to-origin/> |
| S7 | Aurora PostgreSQL key-exchange groups: <https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraPostgreSQL.Security.html>; announced 2026-10-29 |
| S8 | Client and library support, page dated 2026-06-24: <https://developers.cloudflare.com/ssl/post-quantum-cryptography/pqc-support/> |
| S9 | S3 endpoints, November 2025: <https://aws.amazon.com/about-aws/whats-new/2025/11/s3-post-quantum-tls-key-exchange-endpoints/> |
| S10 | ACM key algorithms: <https://docs.aws.amazon.com/sdk-for-python/v4/reference/clients/acm/operations/request_certificate/> |
| S11 | Chrome plan, 2026-02-27: <https://blog.google/security/cultivating-a-robust-and-efficient-quantum-safe-https/> |
| S12 | RFC 9964: <https://www.rfc-editor.org/info/rfc9964> |
| S13 | `cryptography` changelog: <https://cryptography.io/en/latest/changelog/> |
| S14 | PyJWT changelog: <https://pyjwt.readthedocs.io/en/stable/changelog.html> |
| S15 | EKS Auto Mode load balancing: <https://docs.aws.amazon.com/eks/latest/userguide/auto-networking.html> |
| S16 | ALB quotas: <https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-limits.html> |
| S17 | WAF body inspection: <https://docs.aws.amazon.com/waf/latest/developerguide/web-acl-setting-body-inspection-limit.html> |
| S18 | Prices: <https://aws.amazon.com/elasticloadbalancing/pricing/>, <https://aws.amazon.com/waf/pricing/>, <https://aws.amazon.com/vpc/pricing/> |
| S19 | Cloudflare client certificates with an ALB: <https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/aws-alb-integration/> |
