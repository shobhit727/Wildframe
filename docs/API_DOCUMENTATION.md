# 📋 API Documentation

**Last Updated**: December 25, 2026

> Only the auth section and the notes here are written by hand. The route tables
> list what each service registers on `main` (25 December 2026). Request and
> response shapes are in each service's `openapi.json`:
>
> ```bash
> curl -sk https://localhost:8001/openapi.json   # auth-service; host ports are in infrastructure/caddy/Caddyfile
> ```
>
> Port 8000 is the api-gateway: `/{service}/...` is forwarded to the service.

## Overview

Read this for the auth flow and the JWT claims; get request and response shapes
from `openapi.json`.


## Quick Links

- [Base URLs](#base-urls)
- [Authentication](#authentication)
- [Status Codes](#status-codes)
- [Services](#services)

---

## Base URLs

| Environment | URL |
|-------------|-----|
| **Development** | `https://localhost:8000` |
| **Staging** | `https://staging-api.wildframe.com` |
| **Production** | `https://api.wildframe.com` |

---

## Authentication

### JWT Token Flow

```
1. User calls POST /auth/login with credentials
2. Without MFA: service returns { access_token, refresh_token }
   With MFA enabled: service returns 200 { requires_mfa: true, mfa_challenge, expires_in }
3. MFA login: POST /auth/mfa/login-verify with { mfa_challenge, code } → tokens
4. Client includes access_token in Authorization header:
   Authorization: Bearer <access_token>
5. When token expires, use refresh_token to get new one
6. Invalid/expired tokens return 401 Unauthorized
```

### Token Headers

All authenticated endpoints require:

```http
Authorization: Bearer eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...
```

Token lifetime (auth-service defaults):
- **Access Token**: 15 minutes
- **Refresh Token**: 7 days
- **MFA challenge**: 5 minutes
- **Token Blacklist**: tokens remain blacklisted after logout
- **Email verification**: signed JWT of type `email_verification` issued by `/auth/resend-verification` (not in production); POST `/auth/verify-email` with the token

> Note: routes are mounted under `/api/v1` on each service and reachable
> through the gateway at `/{service}/api/v1/...` (e.g.
> `https://localhost:8000/auth/api/v1/auth/login`).

> Note: auth-issued access tokens carry the audience claim
> `aud: "wildframe-api"`. Every backend service that verifies them decodes
> with `audience="wildframe-api"` (from `settings.JWT_AUDIENCE`); a decode
> that omits the audience fails with an invalid audience error. The
> api-gateway is a transparent proxy — it rate-limits proxied requests but
> does not reject them itself; each service enforces its own auth boundary.

---

## Rate Limiting

The api-gateway enforces per-client rate limits on proxied requests:

- **Key**: client address (IPv6 by /64), account (`sub`) and `X-Device-Id`.
- **Behavior**: when the limit is exceeded the gateway returns:

```http
HTTP/1.1 429 Too Many Requests
Retry-After: <seconds>
Content-Type: application/json

{"detail": "Rate limit exceeded"}
```

- Auth endpoints additionally rate-limit failed login attempts (5 per 5 min
  per account/IP).

---

## Status Codes

| Code | Meaning | Retry? |
|------|---------|--------|
| **200** | OK - Request succeeded | No |
| **201** | Created - Resource created | No |
| **204** | No Content - Success with no body | No |
| **400** | Bad Request - Invalid parameters | No |
| **401** | Unauthorized - Missing/invalid token | Yes (after refresh) |
| **403** | Forbidden - User lacks permission | No |
| **404** | Not Found - Resource doesn't exist | No |
| **409** | Conflict - Resource already exists | No |
| **422** | Unprocessable Entity - Validation failed | No |
| **429** | Too Many Requests - Rate limited | Yes (exponential backoff) |
| **500** | Server Error - Internal error | Yes (exponential backoff) |
| **503** | Service Unavailable - Maintenance/down | Yes (after delay) |

---

## Services

### 1. Auth Service (Host port 8001)

#### Register User

```http
POST /auth/register
Content-Type: application/json

{
  "email": "user@example.com",
  "password": "SecurePass123!",
  "first_name": "John",
  "last_name": "Doe"
}
```

**Response** (201 Created), the new account is signed in:
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "refresh_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer",
  "expires_in": 900
}
```

**Errors**:
- `400`: Password too weak (< 8 chars, no uppercase/number)
- `409`: Email already registered

#### Verify Email

```http
POST /auth/verify-email
Content-Type: application/json

{"token": "<email_verification_token>"}
```

**Response** (200 OK): `{"message": "Email verified successfully"}`
**Errors**: `400` invalid or expired verification token.

#### Login

```http
POST /auth/login
Content-Type: application/json

{
  "email": "user@example.com",
  "password": "SecurePass123!"
}
```

**Response** (200 OK):
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "refresh_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer",
  "expires_in": 900
}
```

**MFA-enabled account** (200 OK, no tokens yet):
```json
{
  "requires_mfa": true,
  "mfa_challenge": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "expires_in": 300
}
```
Then complete with `POST /auth/mfa/login-verify` `{"mfa_challenge": "...", "code": "123456"}` → same token response as above.

**Errors**:
- `401`: Invalid email or password
- `429`: Too many failed attempts (rate limited 5 attempts/5min)

#### Refresh Token

```http
POST /auth/refresh
Content-Type: application/json

{
  "refresh_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

**Response** (200 OK):
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "refresh_token": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer",
  "expires_in": 900
}
```

**Errors**:
- `401`: Invalid or expired refresh token

#### Logout

```http
POST /auth/logout
Authorization: Bearer <access_token>
```

A JSON body with `refresh_token` may be sent too; every credential supplied is
revoked and repeating the call succeeds.

**Response** (204 No Content):
```
(empty body)
```

The whole session ends: every access and refresh token of that sign-in stops
working on every service at once. `503` means the shared
revocation list could not be written; send the request again. While that list is
unreachable, authenticated requests answer `503` ([ADR-0004](adr/0004-logout-revokes-at-once.md)).

#### All auth-service routes

Paths are under `/api/v1` (through the gateway: `/auth/api/v1/...`). "Signed in"
means a bearer access token.

| Method | Path | Who | What |
|---|---|---|---|
| POST | `/auth/register` | anyone | create an account and sign in |
| POST | `/auth/login` | anyone | sign in |
| POST | `/auth/mfa/login-verify` | holder of an MFA challenge | finish a two-step sign-in |
| POST | `/auth/refresh` | holder of a refresh token | new tokens |
| POST | `/auth/logout` | holder of a token | end the session |
| GET | `/auth/me` | signed in | own account |
| POST | `/auth/change-password` | signed in | `{current_password, new_password}`; answers 204 and ends the account's sessions, so sign in again |
| POST | `/auth/verify-email` | holder of a verification token | mark the address verified |
| POST | `/auth/resend-verification` | anyone | `{email}`; no mail is sent yet, so production answers 503; elsewhere the token is in the answer |
| POST | `/auth/mfa/setup` | signed in | get the secret for an authenticator app |
| POST | `/auth/mfa/verify` | signed in | `{code}`; switch two-step sign-in on |
| POST | `/auth/mfa/disable` | signed in | `{code}`; switch it off |
| POST | `/auth/step-up` | admin | `{password, mfa_code}` (`mfa_code` required when two-step sign-in is on); a short-lived token for sensitive actions |
| POST | `/privacy/notices` | admin | create a privacy notice |
| GET | `/privacy/notices` | anyone | list notices |
| GET | `/privacy/notices/current` | anyone | current notice per jurisdiction |
| GET | `/privacy/notices/{version}/{jurisdiction}/{language}` | anyone | one notice |
| PATCH | `/privacy/notices/{version}/{jurisdiction}/{language}` | admin | change a notice |
| POST | `/privacy/notices/{version}/{jurisdiction}/{language}/set-current` | admin | make it current |
| POST | `/privacy/notices/{version}/{jurisdiction}/{language}/deprecate` | admin | retire it |
| POST | `/privacy/consent` | signed in | record consent (own, or any user's as admin) |
| GET | `/privacy/consent?user_id=` | that user or admin | consent records |
| GET | `/privacy/consent/active?user_id=` | that user or admin | consent that is in force |
| GET | `/privacy/consent/{user_id}/{consent_type}/{jurisdiction}` | that user or admin | one record |
| PATCH | `/privacy/consent/{user_id}/{consent_type}/{jurisdiction}` | that user or admin | change it |
| POST | `/privacy/consent/{user_id}/{consent_type}/{jurisdiction}/grant` | that user or admin | grant again |
| GET | `/privacy/preferences` | signed in | data for the privacy preference page |

Also: `GET /.well-known/jwks.json` (public keys), `GET /health`, `GET /ready`,
`GET /metrics` (token required).

Sessions (#1404): each sign-in is one session, and its tokens carry its id
(`sid`). Logout ends that session; changing the password ends the account's
sessions.

### API gateway: its own routes

These are answered by the gateway itself; everything else is passed on to a
service.

| Method | Path | Who | What |
|---|---|---|---|
| GET | `/health` | anyone | the gateway is up |
| GET | `/ready` | anyone | the gateway can serve |
| GET | `/metrics` | metrics token in production | Prometheus metrics |
| GET | `/gateway/health` | anyone | liveness |
| GET | `/gateway/ready` | anyone | readiness, checks Redis |
| GET | `/gateway/services` | admin | list of services behind the gateway |

---

### user-service

| Method | Path |
|---|---|
| POST | `/api/v1/profiles` |
| GET | `/api/v1/profiles/{user_id}` |
| PATCH | `/api/v1/profiles/{user_id}` |
| GET | `/api/v1/profiles/{user_id}/complete` |
| POST | `/api/v1/profiles/{user_id}/onboarding/complete` |
| POST | `/api/v1/devices` |
| GET | `/api/v1/devices/{user_id}` |
| PATCH | `/api/v1/devices/{device_id}` |
| DELETE | `/api/v1/devices/{device_id}` |
| POST | `/api/v1/devices/{device_id}/deactivate` |
| GET | `/api/v1/preferences/{user_id}` |
| PATCH | `/api/v1/preferences/{user_id}` |

### content-service

| Method | Path |
|---|---|
| POST | `/api/v1/genres` |
| GET | `/api/v1/genres` |
| GET | `/api/v1/genres/{genre_id}` |
| PUT | `/api/v1/genres/{genre_id}` |
| DELETE | `/api/v1/genres/{genre_id}` |
| POST | `/api/v1/content` |
| GET | `/api/v1/content` |
| GET | `/api/v1/content/trending` |
| GET | `/api/v1/content/{content_id}` |
| PUT | `/api/v1/content/{content_id}` |
| DELETE | `/api/v1/content/{content_id}` |
| POST | `/api/v1/content/{content_id}/publish` |
| POST | `/api/v1/content/{content_id}/seasons` |
| GET | `/api/v1/content/{content_id}/seasons` |
| GET | `/api/v1/content/{content_id}/seasons/{season_id}` |
| PUT | `/api/v1/content/{content_id}/seasons/{season_id}` |
| DELETE | `/api/v1/content/{content_id}/seasons/{season_id}` |
| POST | `/api/v1/content/{content_id}/seasons/{season_id}/episodes` |
| GET | `/api/v1/content/{content_id}/seasons/{season_id}/episodes` |
| GET | `/api/v1/content/{content_id}/seasons/{season_id}/episodes/{episode_id}` |
| PUT | `/api/v1/content/{content_id}/seasons/{season_id}/episodes/{episode_id}` |
| DELETE | `/api/v1/content/{content_id}/seasons/{season_id}/episodes/{episode_id}` |
| PUT | `/api/v1/episodes/{episode_id}/availability` |
| GET | `/api/v1/episodes/{episode_id}/playable` |
| POST | `/api/v1/content/{content_id}/ratings` |
| GET | `/api/v1/content/{content_id}/ratings` |
| POST | `/api/v1/content/{content_id}/recommendations` |
| GET | `/api/v1/content/{content_id}/recommendations` |
| POST | `/api/v1/content/{content_id}/cast` |
| GET | `/api/v1/content/{content_id}/cast` |
| POST | `/api/v1/reindex` |

> Creating a genre that already exists returns `409`.

#### Removed content

When an admin marks content `removed` (`POST /content/flag` or `/content/resolve`
on admin-service), the title is archived: users can no longer list, search or play
it. Database rows and stored files are kept.

#### Ratings (stars only)

```http
POST /content/{content_id}/ratings      {"rating": 8}      (Bearer token)
GET  /content/{content_id}/ratings
```

`rating` is 0 to 10 (half stars out of five). Answers hold `id`, `rating` and
`created_at`: no text and no author. Text sent with a rating is ignored; text
stored before this stays in the database and is not returned.

### streaming-service

| Method | Path |
|---|---|
| POST | `/api/v1/playback-sessions` |
| GET | `/api/v1/playback-sessions/{session_id}` |
| PATCH | `/api/v1/playback-sessions/{session_id}` |
| GET | `/api/v1/users/{user_id}/playback-sessions` |
| POST | `/api/v1/playback-sessions/{session_id}/end` |
| POST | `/api/v1/manifests` |
| GET | `/api/v1/manifests/{manifest_id}` |
| GET | `/api/v1/episodes/{episode_id}/manifest` |
| POST | `/api/v1/transcoding-jobs` |
| GET | `/api/v1/transcoding-jobs/pending` |
| GET | `/api/v1/transcoding-jobs/{job_id}` |
| PATCH | `/api/v1/transcoding-jobs/{job_id}/progress` |
| POST | `/api/v1/quality-profiles` |
| GET | `/api/v1/quality-profiles` |
| GET | `/api/v1/quality-profiles/{profile_id}` |
| POST | `/api/v1/cdn-regions` |
| GET | `/api/v1/cdn-regions` |
| GET | `/api/v1/cdn-regions/{region_id}` |
| POST | `/api/v1/download-sessions` |
| GET | `/api/v1/download-sessions/{download_id}` |
| GET | `/api/v1/users/{user_id}/downloads` |
| PATCH | `/api/v1/download-sessions/{download_id}/progress` |
| POST | `/api/v1/playback-sessions/signed-url` |

> 🔒 **Auth (Aug 9, 2026)**: every streaming endpoint requires a Bearer token —
> playback sessions, manifests, transcoding jobs, quality profiles, CDN
> regions, and download sessions. Without a token → `401`. User-scoped reads
> (`/users/{user_id}/playback-sessions`, `/users/{user_id}/downloads`) are
> owner-only → `403` for other users. Session `user_id` in request bodies is
> ignored — the JWT claim always wins. `POST /playback-sessions/{id}/end`
> returns `403` to non-owners without touching the session.

### search-service

| Method | Path |
|---|---|
| GET | `/api/v1/search/query` |
| GET | `/api/v1/search/trending` |
| POST | `/api/v1/search/reindex` |
| DELETE | `/api/v1/search/content/{content_id}` |
| DELETE | `/api/v1/search/index/{index_name}` |

### recommendation-service

| Method | Path |
|---|---|
| GET | `/api/v1/recommendations/for-user/{user_id}` |
| PUT | `/api/v1/recommendations/preferences/{user_id}` |

### billing-service

| Method | Path |
|---|---|
| GET | `/api/v1/billing/subscription/{user_id}` |
| POST | `/api/v1/billing/subscribe/{user_id}` |
| POST | `/api/v1/billing/cancel/{user_id}` |
| POST | `/api/v1/billing/purchase` |
| GET | `/api/v1/billing/floor/{region_code}` |
| GET | `/api/v1/billing/floors` |
| GET | `/api/v1/billing/pool` |
| POST | `/api/v1/billing/milestones` |
| POST | `/api/v1/billing/milestones/{milestone_id}/release` |
| POST | `/api/v1/billing/milestones/{milestone_id}/kill` |
| GET | `/api/v1/billing/payouts/{creator_id}` |
| GET | `/api/v1/billing/creator-share` |

Stripe calls `POST /api/v1/billing/webhooks/stripe` (not listed in the schema).

### analytics-service

| Method | Path |
|---|---|
| POST | `/api/v1/analytics/events` |
| GET | `/api/v1/analytics/user-events/{user_id}` |
| POST | `/api/v1/analytics/view-events` |
| GET | `/api/v1/analytics/creators/{creator_id}` |
| GET | `/api/v1/analytics/content/{content_id}` |

### notification-service

| Method | Path |
|---|---|
| POST | `/api/v1/notifications/send` |
| GET | `/api/v1/notifications/unread/{user_id}` |
| GET | `/api/v1/notifications/unread-count/{user_id}` |
| GET | `/api/v1/notifications/preferences` |
| PUT | `/api/v1/notifications/preferences` |
| POST | `/api/v1/notifications/{notification_id}/read` |
| POST | `/api/v1/notifications/{notification_id}/retry` |
| DELETE | `/api/v1/notifications/{notification_id}` |

### admin-service

| Method | Path |
|---|---|
| POST | `/api/v1/admin/users/moderate` |
| GET | `/api/v1/admin/users/moderation/{user_id}` |
| GET | `/api/v1/admin/users/moderated` |
| POST | `/api/v1/admin/content/flag` |
| POST | `/api/v1/admin/content/resolve` |
| GET | `/api/v1/admin/content/flagged` |
| POST | `/api/v1/admin/alerts` |
| GET | `/api/v1/admin/alerts` |
| GET | `/api/v1/admin/alerts/critical` |
| POST | `/api/v1/admin/alerts/{alert_id}/acknowledge` |
| POST | `/api/v1/admin/config` |
| GET | `/api/v1/admin/config` |
| GET | `/api/v1/admin/config/{key}` |
| GET | `/api/v1/admin/audit` |
| GET | `/api/v1/admin/audit/admin/{admin_id}` |
| GET | `/api/v1/admin/audit/resource/{resource_type}/{resource_id}` |
| GET | `/api/v1/admin/stats` |

### media-pipeline

| Method | Path |
|---|---|
| POST | `/api/v1/pipeline/jobs/{upload_session_id}/start` |
| GET | `/api/v1/pipeline/jobs/{job_id}` |
| POST | `/media/transcode` |
| GET | `/media/job-status/{content_id}` |

### creators-service

| Method | Path |
|---|---|
| POST | `/api/v1/creators/onboard` |
| GET | `/api/v1/creators/me/access` |
| GET | `/api/v1/creators/me` |
| PUT | `/api/v1/creators/me` |
| GET | `/api/v1/creators/me/floor` |
| GET | `/api/v1/creators/me/balance` |
| GET | `/api/v1/creators/me/ledger` |
| POST | `/api/v1/admin/creators/{creator_id}/payouts` |
| POST | `/api/v1/admin/creators/{creator_id}/milestones` |
| POST | `/api/v1/admin/creators/{creator_id}/milestones/{mid}/tranches` |
| POST | `/api/v1/admin/creators/{creator_id}/milestones/{mid}/release` |
| POST | `/api/v1/admin/creators/{creator_id}/milestones/{mid}/kill` |
| POST | `/api/v1/admin/creators/invitations` |
| POST | `/api/v1/admin/creators/invitations/{user_id}/suspend` |
| POST | `/api/v1/admin/creators/invitations/{user_id}/end` |
| GET | `/api/v1/admin/creators/uninvited` |

### moderation-service

| Method | Path |
|---|---|
| POST | `/api/v1/moderation/flags` |
| GET | `/api/v1/moderation/queue` |
| POST | `/api/v1/moderation/decisions` |
| GET | `/api/v1/moderation/strikes/{creator_id}` |
| GET | `/api/v1/moderation/health` |

### uploads-service

| Method | Path |
|---|---|
| POST | `/api/v1/uploads/sessions` |
| GET | `/api/v1/uploads/sessions/{session_id}` |
| POST | `/api/v1/uploads/sessions/{session_id}/chunks` |
| POST | `/api/v1/uploads/sessions/{session_id}/complete` |
| POST | `/api/v1/uploads/sessions/{session_id}/abort` |

---

## Creators, uploads and moderation decisions

Content comes only from studios and professional creators under contract
([ADR-0017](adr/0017-contracted-creators-only.md)). All routes need a Bearer
access token; the ones under `/admin` need the admin role. The creator access
routes also check the admin role version and auth version, and granting or
ending needs a step-up token (`X-Admin-Reauth`, from `POST /auth/step-up`).

| Service | Route | Notes |
|---|---|---|
| creators | `GET /api/v1/creators/me/access` | `{"allowed": bool, "status": "active" \| "suspended" \| "ended" \| "not_invited"}` |
| creators | `POST /api/v1/creators/onboard` | `403` without an active invitation |
| creators | `POST /api/v1/admin/creators/invitations` | `{"user_id", "contract_reference"}`; also restores a stopped account; step-up |
| creators | `POST /api/v1/admin/creators/invitations/{user_id}/suspend` | `{"reason"}`; any account, invited or not; stops new uploads and payout accrual, keeps what was accrued; no step-up |
| creators | `POST /api/v1/admin/creators/invitations/{user_id}/end` | `{"reason"}`; stops new uploads; step-up |
| creators | `GET /api/v1/admin/creators/uninvited` | creators who cannot upload until invited |
| uploads | `POST /api/v1/uploads/sessions`, `.../{id}/complete` | `403` without an active contract, `503` if it cannot be checked |
| moderation | `POST /api/v1/moderation/decisions` | `reject` archives the title and, at the strike threshold, suspends the creator; `502` if either fails, and nothing is recorded |

Suspending or ending never changes published titles.

---

## Billing: subscription and cancellation

The caller may only use their own `user_id`. Rules: [billing-state.md](billing-state.md).

| Route | Answer |
|---|---|
| `GET /api/v1/billing/subscription/{user_id}` | `tier`, `monthly_price`, `is_active`, `cancel_at_period_end`, `access_ends_at`, `billed_after_cancel`; `404` if none |
| `POST /api/v1/billing/subscribe/{user_id}` | `status`: `checkout_required` (with `checkout_url`), `resumed` or `subscribed`; `409` if already subscribed |
| `POST /api/v1/billing/cancel/{user_id}` | `status`: `cancellation_pending`, `cancelled` or `not_subscribed`; `502` means it was not cancelled |

---

## Error Response Format

All error responses follow this format:

```json
{
  "error": {
    "code": "INVALID_EMAIL",
    "message": "Email format is invalid",
    "details": {
      "field": "email",
      "constraint": "email_format"
    }
  },
  "request_id": "req-12345678",
  "timestamp": "2026-05-28T15:30:00Z"
}
```

### Common Error Codes

| Code | Status | Meaning |
|------|--------|---------|
| `UNAUTHORIZED` | 401 | Missing or invalid authentication token |
| `FORBIDDEN` | 403 | User lacks permission for this resource (e.g. billing payouts for another creator, streaming session owner checks) |
| `NOT_FOUND` | 404 | Resource does not exist |
| `VALIDATION_ERROR` | 422 | Request validation failed |
| `DUPLICATE_RESOURCE` | 409 | Resource already exists (unique constraint) — e.g. duplicate genre |
| `RATE_LIMITED` | 429 | Too many requests, wait before retrying (enforced by the api-gateway) |
| `INTERNAL_ERROR` | 500 | Unexpected server error |
| `SERVICE_UNAVAILABLE` | 503 | Service temporarily unavailable |

---

## Webhooks (Future)

Wildframe will support webhooks for:
- User subscription changes
- Content added/updated
- Account events
- Billing notifications

(Currently in planning phase)

---

## See Also

- [Development](DEVELOPMENT.md)
- [Running the tests](../HOW_TO_RUN_TESTS.md)

## Account deletion and data export

Routes under `/api/v1/auth/account/`; see [the runbook](runbooks/account-deletion.md).
