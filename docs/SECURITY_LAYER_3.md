# XACIONA Security Layer 3

## Persistent rate limiting and brute-force protection

**Implementation status:** Implemented in this project revision  
**Priority:** Critical  
**Administration:** Settings → Server → Security & Rate Limits  
**Enforcement:** Built into the FastAPI backend; SQLite is the persistent state store.

## 1. Overview

Layer 3 replaces the process-memory password-login failure counter with a persistent rate-limiting service. It adds request budgets, failed-verification budgets, bounded progressive cooldowns, privacy-preserving security events, and a global-administrator monitoring panel.

No Redis service or additional runtime dependency is required for the supported single-process XACIONA deployment. The frontend is an observability interface only. All enforcement is performed by the backend.

The first release intentionally exposes fixed, read-only policy defaults. It does not let an administrator disable core authentication protections, edit thresholds, or manually clear cooldowns. Bounded policy editing can be added after operating experience and load testing.

## 2. Architecture

```text
Browser / API client
        |
        v
Optional reverse proxy / firewall
        |  trusted forwarding only when explicitly configured
        v
FastAPI security middleware and route handlers
        |
        +-- Request-budget checks before request parsing / expensive work
        |
        +-- Password / TOTP / sensitive-operation verification
        |       +-- Failed-verification counters
        |       +-- Success clears the relevant failure state
        |
        v
app/rate_limit.py
        |
        +-- Atomic SQLite transactions (BEGIN IMMEDIATE)
        +-- HMAC-SHA-256 identifiers
        +-- Progressive cooldown calculations
        +-- Security-event retention and cleanup
        |
        v
rate_limit_buckets / security_events / server_settings
        |
        v
Settings -> Server -> Security & Rate Limits (global-admin read-only view)
```

### Component responsibilities

| Component | Responsibility |
|---|---|
| `app/rate_limit.py` | Policy defaults, HMAC fingerprints, request token buckets, failed-verification windows, cooldowns, key integrity, cleanup, and dashboard summaries. |
| `app/db.py` | Creates the rate-limit tables and indexes through the normal non-destructive schema initialization. |
| `app/config.py` | Provides the optional trusted-proxy CIDR configuration. |
| `app/middleware.py` | Applies inexpensive source-level request budgets before body parsing and records consistent HTTP 429/503 behavior. |
| `app/routes/auth.py` and account routes | Enforce account-aware failed-credential rules and protected-operation budgets. |
| `app/routes/admin_server.py` | Exposes the administrator-only security summary endpoint. |
| `app/static/app-server-settings.js` | Displays policy defaults, event counts, active cooldowns, and recent security events. It does not grant or deny requests. |
| `app/static/style-panels.css` | Responsive styling for the Server security panel. |
| `tests/test_05_rate_limits.py` and `tests/test_07_security_hygiene.py` | Tests persistence, concurrency, cooldown behavior, route coverage, privacy, trusted proxies, and administrator access. |

## 3. Persistent database state

### `rate_limit_buckets`

One current row is stored per policy scope and HMAC-derived key. Fields include `scope`, `key_hash`, `tokens`, `updated_at`, `window_started_at`, `counter`, `consecutive_failures`, `blocked_until`, and `penalty_level`.

Request-budget rows and failed-verification rows use separate policy scopes, so their counters do not overwrite one another.

### `security_events`

Only security-relevant trigger events are recorded; routine successful requests are not logged. Event types currently include request throttling and cooldown starts. Each event records the policy, timestamp, a shortened pseudonymous fingerprint, a masked source hint, retry duration, and minimal structured metadata.

The table does not record passwords, TOTP codes, cookies, raw session tokens, request bodies, or full IP addresses. IPv4 source hints are masked to a /24-style value; IPv6 hints are masked to /64. Non-IP test/local labels are reduced to `local/unknown`.

## 4. HMAC key protection and backup

XACIONA creates a dedicated 32-byte secret at:

```text
data/rate_limit.key
```

This key is separate from `data/totp.key`. It is used to derive HMAC fingerprints so raw account/IP/token keys do not need to be stored in the rate-limit tables.

On POSIX systems, XACIONA attempts to restrict the file to owner read/write permissions (`0600`). On Windows, protect it using the data directory's NTFS ACLs.

A keyed integrity marker is stored in `server_settings`. If the key file is missing while persistent state exists, or if a replacement key does not match the database marker, startup fails rather than silently resetting the rate-limit identity state.

**Back up `data/rate_limit.key` together with `data/officechat.db`.** Restore both from the same backup generation. Do not commit the key to Git, send it in support tickets, or share it with users. The project `.gitignore` excludes the `data/` directory.

## 5. Enforcement policies

The first-release defaults are fixed in the backend and displayed read-only in the Server security panel.

### Request budgets

| Operation | Limit | Key scope |
|---|---:|---|
| First-run administrator setup | 5 per 15 minutes | Source address; setup remains one-time only |
| Password login requests | 30 per 5 minutes | Source address |
| 2FA verification requests | 30 per 5 minutes | Source address |
| Public signup | 5 per 30 minutes and 20 per 24 hours | Source address; actual streamed body capped at 42 MiB |
| Join-request status polling | 30 per minute | Source address, plus 60 per minute per request token |
| Join-request resubmission | 10 per 30 minutes | Source address, plus 3 per 24 hours per request token |
| Sensitive account operations | 20 per 15 minutes | Source address, including individual session revocation |
| Sensitive administrative operations | 30 per 15 minutes | Authenticated administrator and source address |
| Upload initialization | 10 per minute | Authenticated user ID |

Signup body handling counts actual streamed bytes rather than relying only on the optional `Content-Length` header. The complete JSON request may not exceed 42 MiB (sufficient for a 30 MiB base64 profile image plus request overhead), and at most three signup bodies are buffered concurrently. Oversized chunked requests are rejected with HTTP 413 before Pydantic/JSON and image validation run.

Upload chunk throughput is not rate-limited by this layer. Existing upload protections remain in force, including the 8 MiB chunk cap, per-user and server-wide active-upload limits, storage quota reservations, and physical disk free-space checks.

### Failed-verification budgets

| Operation | Threshold | Behavior |
|---|---:|---|
| Password failures for one source/account pair | 5 per 10 minutes | Starts a 60-second pair cooldown. Repeated cooldown windows progress through 5, 15, then at most 60 minutes. |
| Password failures for one account across sources | 10 per 15 minutes | Applies a cross-source failed-attempt cooldown. Incorrect credentials are throttled, but valid credentials can still complete sign-in from another source. |
| TOTP failures for one login challenge | 5 failures | The challenge is invalidated and the user must start a fresh password login. |
| TOTP failures for one source/account across challenges | 5 per 10 minutes | Starts a persistent pair cooldown across newly created challenges. |
| TOTP failures for one account across sources | 10 per 15 minutes | Incorrect codes are throttled across sources; a valid fresh code can still complete sign-in from another source. |
| Sensitive-operation re-authentication failures per user/source | 5 per 15 minutes | Progressive cooldown. |
| Sensitive-operation re-authentication failures per account | 10 per 15 minutes | Progressive account-level cooldown for sensitive actions. |

Cooldown stages are bounded at 60 seconds, 5 minutes, 15 minutes, and a maximum of 60 minutes. Successful verification clears the relevant failure buckets. Request-abuse token buckets are separate and are not erased by a successful login.

For password and TOTP login, source/account-pair cooldowns are checked before credential verification. The account-wide risk bucket is checked after a failed credential/code, rather than hard-blocking all sign-ins before verification. This is deliberate: a distributed attacker should not be able to prevent an account owner with the correct password and authenticator code from signing in from another network. The source/account-pair policy still throttles repeated guessing from that same source.

## 6. HTTP behavior

Rate-limited requests return HTTP `429 Too Many Requests`, a `Retry-After` header containing the number of seconds until retry, a generic response message that does not reveal whether a username or account exists, and `Cache-Control: no-store` where the middleware returns the response.

If the persistent rate-limit store fails on a middleware-protected request, the request fails closed with HTTP `503`; it is not silently allowed through. Startup also fails if the HMAC key is missing or mismatched with persistent rate-limit state.

## 7. Reverse-proxy client addresses

By default, XACIONA trusts the direct network peer and ignores `X-Forwarded-For`. This prevents a direct client from spoofing its source address through a forged forwarding header.

If the application is behind a reverse proxy, configure the exact proxy network CIDRs in the environment variable:

```text
XACIONA_TRUSTED_PROXY_CIDRS=127.0.0.1/32,10.0.0.0/24
```

Use only the actual addresses or narrow CIDR ranges of proxies that you administer. Do not add the whole internet or broad public ranges. The proxy must overwrite/append forwarding headers correctly and must not allow direct untrusted access to the application port. After configuration, XACIONA walks the forwarding chain from the trusted application-facing proxy toward the first untrusted client hop.

For public deployments, also use reverse-proxy/firewall rate controls, connection/request-size limits, and upstream DDoS protection. Application rate limiting cannot protect a network link that is saturated before traffic reaches XACIONA.

## 8. Administrator monitoring

Global administrators can open **Settings → Server → Security & Rate Limits**. The panel refreshes automatically and displays protection status and SQLite state-store type, active temporary cooldown count, security-event counts during the previous hour and 24 hours, fixed enforced policies, active cooldowns with pseudonymous fingerprints and retry time, recent throttling/cooldown events with masked source hints, last cleanup time, and retention information.

The API endpoint is `GET /api/admin/server/security`. It requires global-administrator authorization and returns `Cache-Control: no-store`. Regular users cannot access the summary. This first release is intentionally read-only: it does not expose raw IP/account keys, policy editing, disable switches, or manual cooldown clearing.

## 9. Retention and cleanup

- Expired request/failure bucket rows are eligible for removal after 7 days, except active cooldowns.
- Security events are retained for 30 days.
- Cleanup runs as a background task shortly after startup and then as part of the hourly maintenance loop; it does not block the initial HTTP listener startup.
- Each cleanup pass deletes at most 2,000 stale buckets and 2,000 old events, then continues on a later pass. This bounds SQLite write-lock duration on larger installations.

## 10. Operational effects and limitations

- Users who repeatedly enter an incorrect password or authenticator code may receive a temporary 429 response with a retry timer.
- Shared office, school, household, carrier, and VPN egress addresses share source-level request budgets. The defaults are deliberately more generous than the per-account failure budgets; monitor false positives before changing edge/proxy policy.
- SQLite writes are performed for rate-limited requests and failed verifications. The database uses the application's existing WAL/timeout configuration and short atomic transactions.
- The supported deployment remains one Uvicorn process using one SQLite database. SQLite provides persistent local state, not a distributed multi-host rate limiter.
- A reverse proxy or firewall remains necessary for high-volume network attacks and public deployment.
- The dashboard is operational visibility, not an intrusion detection system or a substitute for host monitoring.

## 11. Tests

The automated suite covers persistent request budgets, atomic concurrent consumption, token refill, progressive cooldowns, bounded cleanup, HMAC key persistence and replacement detection, source-address masking, distributed account failure behavior, TOTP failures across fresh challenges, valid-credential recovery, first-run setup throttling, signup and join-request throttling, streaming signup body limits even without `Content-Length`, individual session-revocation request limits, sensitive-operation re-authentication, admin route throttling, trusted-proxy handling, and administrator-only dashboard access.

Run checks from the project root:

```bash
python -m py_compile app/*.py app/routes/*.py tools/*.py
for file in app/static/app-*.js; do node --check "$file"; done
PYTHONPATH=. python -m pytest -q
```
