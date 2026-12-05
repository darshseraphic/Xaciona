# XACIONA Security Layer 3 — Persistent Rate Limiting and Brute-Force Protection

**Status:** Architecture baseline; implementation completed in this project revision  
**Priority:** Critical  
**Scope:** Authentication abuse prevention, persistent request throttling, security-event visibility, and administrator policy management  
**Implementation status:** Implemented. See [`SECURITY_LAYER_3.md`](SECURITY_LAYER_3.md) for the actual database schema, enforcement behavior, defaults, operational notes, and test coverage.

---

## 1. Executive recommendation

Implement rate limiting as a **built-in XACIONA backend security service**, backed by the existing SQLite database. Do not require Redis, a separate rate-limiting server, or an external cloud service for the normal single-server installation.

The enforcement engine should live in a dedicated module (proposed: `app/rate_limit.py`) and be called by the authentication and sensitive-operation endpoints. Its counters and temporary cooldowns must be stored in SQLite so they survive application restarts.

Expose monitoring and safe policy configuration in **Settings → Server → Security & Rate Limits**. These are server-wide controls, so they should not be placed under a user's Account settings. Account settings should remain for the user's own sessions, password, and 2FA.

Recommended ownership model:

- **Backend:** Enforces every limit. Frontend checks are never security controls.
- **SQLite:** Persists rate-limit state and security events.
- **Server → Security & Rate Limits:** Lets global administrators inspect abuse activity and tune bounded policy settings.
- **Reverse proxy / firewall:** Provides an additional perimeter layer for public deployments and volumetric attacks; it does not replace application-level limits.
- **Redis:** Optional future deployment component only if XACIONA grows into a multi-instance deployment that needs low-latency shared counters.

This design is intended to improve protection without adding a mandatory infrastructure dependency to current XACIONA installations.

## 2. Findings from the current source code

The review was performed against the latest available project archive, `XACIONA_Project_Policies.zip`, including `app/main.py`, `app/security.py`, `app/config.py`, `app/db.py`, `app/hub.py`, `tests/test_api.py`, and the README/security documentation bundled in that archive.

| Area | Current implementation | Gap to address |
|---|---|---|
| Password login | `app/main.py` keeps `_fails` in a process-memory dictionary keyed by direct client IP and normalized username. Five failed attempts trigger a 60-second lockout. | State disappears on restart and is not shared by multiple workers. It is limited to the password-login route. |
| Successful login | The matching in-memory failure key is removed after a successful password check. | There is no persistent failure history or progressive cooldown across repeated attacks. |
| 2FA login | `login_challenges.attempts` permits up to five failed codes for one challenge. The challenge expires after five minutes. | The count is attached to one challenge. A user who knows the password can obtain a fresh challenge, so failed TOTP attempts are not aggregated across all challenges for the same account. |
| Signup | `/api/signup` creates pending join requests and validates the submitted profile. | No persistent request-frequency limiter is applied before password hashing and profile-image parsing. |
| Join-request status/resubmit | `/api/join-request/status` and `/api/join-request/resubmit` validate a request-token hash. | No rate limiting is applied to repeated status polling or resubmission attempts. |
| Sensitive re-authentication | Password and TOTP checks protect operations such as password change, disabling 2FA, account deletion/deactivation, and revoking other sessions. | Failed re-authentication attempts do not use one shared persistent policy. |
| Uploads | Existing protections include per-user/server active-upload caps, an upload-chunk semaphore, chunk-size enforcement, storage quota enforcement, and stale-upload cleanup. | These are concurrency/storage controls, not a general persistent request-rate policy. They should remain in place. |
| Client IP | `_request_ip()` uses the direct network peer and does not blindly trust `X-Forwarded-For`. | This is safe against spoofed forwarding headers, but behind a reverse proxy all users may appear to have the proxy's IP unless trusted-proxy support is explicitly configured. |
| Dependencies | The project already uses SQLite and does not currently require Redis. | The first implementation can use the existing database and standard Python libraries. |

### Important existing behavior to preserve

- Unknown-user login attempts use a dummy Argon2 hash to reduce username-enumeration timing differences.
- Passwords are verified with Argon2.
- Session tokens are cryptographically random and only their hashes are stored.
- TOTP replay protection is already present and must remain intact.
- Current session, WebSocket revocation, account permissions, and upload safety controls must not be weakened.

## 3. Threats this layer should address

Layer 3 should focus on attacks and abusive request patterns that the current application can reasonably control:

1. Repeated password guessing against one account.
2. Password spraying across many accounts from one source.
3. Distributed password guessing against one account from multiple addresses.
4. Repeated TOTP guessing, including attempts spread across freshly issued login challenges.
5. Signup/join-request flooding and repeated resubmission.
6. Repeated password/TOTP verification attempts against sensitive account actions.
7. High-rate requests that repeatedly invoke expensive password hashing or other costly authentication work.
8. Excessive upload-initiation or other authenticated control requests beyond the existing active-upload limits.

### Out of scope for the application limiter alone

Application-level rate limiting is not a replacement for a firewall, reverse-proxy request limit, DDoS mitigation, or host-level resource limits. It cannot fully protect a server when its network link is saturated before traffic reaches Uvicorn. Public deployments should additionally configure their edge proxy or hosting provider.

## 4. Target architecture

```text
Browser / Client
       |
       v
Optional reverse proxy / firewall
       |  (trusted-proxy configuration required if forwarding client IP)
       v
FastAPI request middleware / route handlers
       |
       +---- Request budget check (before expensive work)
       |
       +---- Credential verification (Argon2 / TOTP)
       |          |
       |          +---- Record success or failed verification
       |
       v
RateLimitService  [app/rate_limit.py]
       |
       +---- Atomic SQLite transaction
       |          |
       |          +---- rate_limit_buckets
       |          +---- security_events
       |          +---- server_settings (policy configuration)
       |
       +---- 429 + Retry-After when a request is limited
       |
       v
Protected operation continues only if the applicable policy allows it

Global administrator
       |
       v
Settings -> Server -> Security & Rate Limits
       |
       +---- View active cooldowns and recent trigger events
       +---- Inspect aggregate counts by policy
       +---- Select a bounded protection profile / tune allowed values
       +---- Clear a temporary block when justified (audited action)
```

### Proposed module responsibilities

| Component | Responsibility |
|---|---|
| `app/rate_limit.py` | Policy definitions, key derivation, atomic bucket consumption, failure accounting, cooldown calculation, cleanup, and admin-safe summaries. |
| `app/db.py` | Non-destructive creation and indexing of rate-limit tables. |
| `app/config.py` | Safe defaults, configuration bounds, cleanup interval, and trusted-proxy configuration. |
| `app/main.py` | Apply rate-limit checks and record outcomes at the appropriate endpoints. Keep authentication decisions server-side. |
| `app/static/app.js` | Display friendly retry messages and implement the administrator interface. It must not decide whether an action is allowed. |
| `app/static/style.css` | Style the Server security panel and its responsive event tables/indicators. |
| `README.md` / `SECURITY.md` | Document limits, proxy configuration, retention, and deployment requirements. |
| `tests/test_api.py` | Verify persistence, concurrency, route coverage, and security properties. |

## 5. Persistent storage design

### 5.1 `rate_limit_buckets`

Use a compact table containing one current state row per policy/key combination. Proposed logical fields:

| Field | Purpose |
|---|---|
| `scope` | Policy identifier, such as `login_ip`, `login_pair`, `login_account`, or `totp_account`. |
| `key_hash` | HMAC-derived identifier for the relevant IP/account/token combination. Never store the raw password, session token, TOTP code, or raw composite key. |
| `tokens` / `counter` | Current token-bucket balance or failure-window count, depending on the policy implementation. |
| `updated_at` | Last state update time. |
| `window_started_at` | Start of a failure window, when applicable. |
| `consecutive_failures` | Consecutive failed verifications used for progressive delay. |
| `blocked_until` | Absolute UTC timestamp until which this key is temporarily throttled. |
| `penalty_level` | Progressive cooldown level, bounded by server-defined maximums. |

Use a composite primary key such as `(scope, key_hash)` and indexes on `updated_at` and `blocked_until`.

### 5.2 `security_events`

Record **limit-trigger events**, not every routine request. Proposed fields:

- event ID;
- timestamp;
- policy/scope;
- event type (`cooldown_started`, `cooldown_extended`, `admin_cleared`);
- pseudonymous key fingerprint;
- masked source address or a privacy-preserving source label;
- retry/cooldown duration;
- administrator actor ID for administrative clears;
- minimal structured metadata.

Do not record passwords, TOTP codes, cookie values, raw session tokens, full request bodies, or avatar/file contents. Set an explicit retention period (recommended initial default: 30 days) and purge old events automatically.

### 5.3 Key privacy and persistence

- Derive account/IP identifiers with HMAC-SHA-256 using a dedicated server-local secret, proposed path: `data/rate_limit.key`.
- Do not reuse `data/totp.key`; the TOTP encryption key has a separate purpose and must remain separate.
- Create the key with cryptographically secure randomness and restrictive filesystem permissions where supported.
- Add it to backup/restore guidance and ensure it is not committed to Git.
- A lost/replaced rate-limit key changes the derived identifiers and effectively resets existing buckets. This does not invalidate account credentials, but operators should be warned because rate-limit state will no longer match.
- Keep raw IP addresses out of the bucket table. If an administrator needs source context, show a masked address in a short-retention event record, subject to the server's privacy policy.

### 5.4 Atomic updates

SQLite is the authority for rate-limit state. Bucket checks and state changes must use short atomic transactions (for example, `BEGIN IMMEDIATE`) so concurrent attempts cannot all pass based on the same stale counter.

Never hold a database write transaction while running Argon2, reading a request body, sending a WebSocket event, or performing filesystem work. Check/charge the request budget in a short transaction, verify credentials outside it, then record the success/failure outcome in another short transaction.

## 6. Rate-limiting strategy

Use two related mechanisms rather than one counter for everything:

1. **Request budgets:** Charge every attempt before expensive work, to protect CPU and request handling.
2. **Failure budgets:** Charge only an incorrect credential/code, to protect individual accounts without unnecessarily penalizing successful users.

A token-bucket or GCRA-style limiter is preferred for request budgets because it smooths bursts. Failure budgets should use rolling time windows and bounded progressive cooldowns. The exact implementation can be selected during coding, but updates must be atomic and persistent.

### 6.1 Layered keys

For authentication, use several independent dimensions:

- **Source/IP bucket:** Limits high request volume from one client address.
- **Account bucket:** Detects a distributed attack against one username across multiple source addresses. Apply a gradual delay rather than a long hard account lockout, to reduce denial-of-service risk against a known username.
- **IP + account pair bucket:** Preserves the current behavior of detecting repeated failures for the same account from the same source.
- **Challenge bucket:** Keeps a local attempt ceiling for one 2FA challenge while also charging the account/IP-wide TOTP failure budget.

Do not use IP-only enforcement for every policy. Schools, offices, homes, mobile carriers, and VPNs may place many legitimate users behind one public address.

### 6.2 Suggested initial defaults

These are starting values for the first implementation, not immutable security constants. The administrator should be able to adjust selected values within safe server-enforced minimum and maximum bounds.

| Policy | Suggested starting limit | On threshold |
|---|---|---|
| Password-login requests per source IP | 30 attempts per 5 minutes | Temporary source cooldown; return 429 and `Retry-After`. |
| Failed password attempts per IP/account pair | 5 failures per 10 minutes | Start a 60-second cooldown; repeated windows progressively increase to 5, 15, then at most 60 minutes. |
| Failed password attempts per account across IPs | 10 failures per 15 minutes | Apply progressive response delay; do not permanently disable or hard-lock the account based only on remote failures. |
| TOTP failures per challenge | 5 failures for one challenge | Revoke that challenge and require password login again. Preserve this existing guard. |
| TOTP failures per account/IP across challenges | 5 failures per 10 minutes | Apply a persistent cooldown so creating a new challenge does not reset the aggregate budget. |
| Signup requests per source IP | 5 per 30 minutes and a daily ceiling | Reject excess requests before password hashing/avatar processing where possible. |
| Join-request resubmission per request token | 3 per 24 hours | Return 429 with a retry interval. Preserve the existing denial-count workflow. |
| Join-request status polling | 30 per minute per source/request key | Throttle excessive polling without disrupting normal status checks. |
| Failed sensitive re-authentication | 5 failures per account/source in 15 minutes | Progressive cooldown for password/TOTP confirmation attempts. |
| Upload initialization | Keep existing 3 active uploads per user and 20 server-wide; add a modest request-frequency ceiling if abuse testing warrants it. | Do not rate-limit normal chunk throughput in a way that breaks large legitimate uploads. |

**Important:** Account-level limits should be designed as adaptive delay/risk signals, not an easy way for an attacker to permanently lock a victim out. Source/IP limits should be generous enough for shared networks. Admin accounts should not be exempt from protection.

## 7. Endpoint coverage plan

| Endpoint / operation | Planned protection | Notes |
|---|---|---|
| `POST /api/login` | Pre-verification source budget; failed pair and account budgets; success accounting | Check before Argon2. Preserve dummy-hash behavior and generic invalid-credential response. |
| `POST /api/login/2fa` | Source + account + challenge budgets | Aggregate failures across newly issued challenges to close the current reset path. Preserve TOTP replay counter checks. |
| `POST /api/signup` | Source request budget; normalized-username budget where appropriate | Must also cap request-body size before JSON/profile image processing; Pydantic body parsing happens before the route function. |
| `POST /api/join-request/status` | Token/source request budget | Keep normal client polling usable. |
| `POST /api/join-request/resubmit` | Request-token + source budget | Prevent repeated abuse of a valid join-request token. |
| `POST /api/me/password` | Failed old-password verification budget | Do not count a successful change as a failure. Existing session rotation behavior remains unchanged. |
| `POST /api/me/totp/enable` | Failed code-verification budget | Preserve setup-secret lifecycle and replay protections. |
| `POST /api/me/totp/disable` | Failed password and TOTP budgets | Avoid revealing which verification factor was incorrect more than necessary. |
| `POST /api/me/delete` and `/api/me/deactivate` | Failed re-authentication budget plus modest request budget | Preserve confirmation and last-admin protections. |
| `POST /api/me/sessions/revoke-others` | Failed password/TOTP budget | Preserve current-session behavior and TOTP freshness requirement. |
| Admin password reset / account deletion / join decisions | Admin account/source operation budget | Defense in depth; should not interfere with normal administrator work. |
| `POST /api/uploads` | Existing concurrency/storage controls plus a request-frequency budget | Keep current active upload and disk-reservation enforcement. |
| WebSocket message sending | Separate message burst/anti-spam policy, if included | This is a distinct abuse-control feature; it should not be conflated with login brute-force counters. A future iteration may add per-user/per-group message throughput limits. |

### Request-body consideration

A route dependency may run only after FastAPI has parsed the JSON body. Therefore, the `/api/signup` protection must have a lightweight pre-body request-size/frequency guard in middleware or an upstream proxy as well as route-level account-aware checks. A very large request should be rejected before the application buffers and decodes a large avatar payload.

## 8. Administrator management: where it belongs

Add a server-wide panel at:

**Settings → Server → Security & Rate Limits**

Do not put these controls in Account. They govern the entire XACIONA server, not one person's account.

### 8.1 Dashboard content

Recommended initial dashboard:

- Protection status: active / degraded.
- Active temporary cooldown count.
- Login failures in the last hour and 24 hours.
- 2FA failures in the last hour and 24 hours.
- Signup/join-request throttles in the last 24 hours.
- Recent rate-limit trigger events.
- Policy name, threshold, current cooldown, and next reset time.
- Database state/last cleanup time.

Use aggregate counts and masked identifiers by default. Do not expose raw session tokens or secrets. If source addresses are displayed, mask them and restrict access to global administrators.

### 8.2 Configuration controls

Recommended admin controls:

- Protection profile: **Balanced** or **Strict**.
- Editable per-policy threshold and time window within hard-coded minimum/maximum bounds.
- Toggle only for optional non-authentication policies, if needed.
- Critical login and 2FA protections must not be completely disableable from the UI.
- A `Restore defaults` action.
- A manually clear temporary cooldown action with administrator re-authentication and an audit event.

The server enforces bounds in the backend even if someone edits browser requests. Do not allow an administrator to set limits to zero or an effectively unlimited value.

For the first release, I recommend shipping safe fixed defaults plus a read-only dashboard, then adding carefully bounded policy editing after the enforcement engine has been validated. This reduces the risk of misconfiguration while still making security activity visible.

### 8.3 Who can manage it?

- Only global server administrators.
- Group administrators cannot configure server-wide rate limits.
- Ordinary users cannot inspect global abuse events or clear cooldowns.
- Users receive understandable retry messages but no internal bucket keys or private server telemetry.

## 9. Deployment model and external dependencies

| Deployment | How Layer 3 operates | Additional requirement |
|---|---|---|
| Local single-device install | Rate state persists in the local SQLite database. | No additional service. |
| Private LAN server | All clients share the same SQLite-backed limits. | Configure correct network/proxy topology. |
| One public server / one Uvicorn process | Same built-in service and database. | Put a reverse proxy/firewall in front for public exposure. |
| One host with multiple Uvicorn workers | Workers can share the SQLite file and state, but write contention increases. | Load-test before enabling multiple workers; use short transactions and a busy timeout. |
| Multiple application hosts / replicas | Separate local SQLite databases would not share counters. | Use a shared Redis or PostgreSQL-backed limiter in a future distributed deployment. |

### Reverse proxy handling

Current XACIONA behavior uses the direct peer address and does not trust `X-Forwarded-For`. Keep that safe default.

Add an explicit trusted-proxy configuration such as `XACIONA_TRUSTED_PROXY_CIDRS`. Only when the direct peer belongs to a configured trusted proxy network should the application interpret forwarded client-address headers. Validate the chain and select the first untrusted client hop. Never accept arbitrary client-supplied `X-Forwarded-For` values.

### External packages

No mandatory new package is required for the first SQLite-backed implementation. The standard library, FastAPI, and the existing SQLite database are sufficient. Redis should remain an optional later deployment choice, not a new requirement for every XACIONA user.

## 10. User experience and response behavior

- Use HTTP `429 Too Many Requests` for a rate-limited operation.
- Include the standard `Retry-After` response header with the number of seconds until retry is allowed.
- Return a clear generic message such as: `Too many attempts. Try again in a little while.`
- Do not reveal whether a username exists, whether an account is under attack, or the exact internal policy key.
- Keep invalid username/password responses indistinguishable.
- The login UI should display the retry message and avoid submitting again until the retry time has passed.
- 2FA UI should explain that the challenge expired or was temporarily limited and require the user to restart sign-in when appropriate.
- The signup UI should display a simple cooldown message without losing the user's profile text where feasible.
- Ensure the rate-limit error is not shown as an application crash or generic `Not Found` error.

## 11. Failure modes and operational safety

Recommended behavior:

- **Database unavailable:** Authentication should fail closed rather than silently bypassing rate limits. Return a generic temporary service error; log the server-side cause without exposing it to the client.
- **Rate-limit table migration fails:** Application startup should report a clear migration error. Do not start with rate limiting silently disabled.
- **Rate-limit key missing:** Generate a key only when no existing key is expected; record a security event/warning that bucket fingerprints are reset. Never overwrite an existing unreadable key automatically without warning.
- **Clock changes:** Store epoch timestamps and clamp refill calculations so a backwards clock adjustment cannot grant unlimited tokens.
- **SQLite contention:** Keep transactions short, add an appropriate busy timeout, and avoid writing a row on every ordinary request if it is not a charged policy event.
- **Cleanup:** Periodically delete expired buckets and security events past retention. Use bounded batches so cleanup does not hold a large write lock.
- **Admin misconfiguration:** Validate every policy server-side and preserve hard minimum protections for authentication routes.

## 12. What this can affect

| Area | Potential impact | Mitigation |
|---|---|---|
| Login | Users may temporarily see 429 after repeated mistakes. | Progressive cooldown, clear retry timer, sensible defaults. |
| Shared office/home IP | Many users share one IP budget. | Use a generous source budget and combine it with account/pair limits. |
| 2FA | Repeated wrong codes can require a fresh password login. | Explain the reset path and provide enough time-window tolerance for clock drift. |
| Signup | Repeated registration requests are delayed. | Keep a separate per-IP daily ceiling and do not conflate it with existing pending requests. |
| Password/2FA management | Repeated failed re-authentication temporarily blocks further attempts. | Keep the cooldown bounded and require successful verification to reset only appropriate buckets. |
| Uploads | Very aggressive upload-initiation limits could interrupt legitimate file sharing. | Preserve existing concurrency limits; choose a separate, modest start-upload request budget. |
| Admin work | False positives could delay an administrator during an incident. | Provide an audited cooldown-clear action and ensure admins are also protected from brute force. |
| Database | More short write transactions and small state tables. | Compact bucket rows, indexes, batched cleanup, WAL/busy timeout testing as appropriate. |

## 13. Implementation sequence

### Phase 1 — Database and policy foundation

1. Add `rate_limit_buckets` and `security_events` tables using non-destructive migrations.
2. Add indexes and cleanup/retention handling.
3. Add dedicated HMAC key creation and persistence.
4. Add safe default policy definitions and hard bounds.
5. Add unit tests for key normalization, token refill/failure-window math, cooldowns, and clock behavior.

### Phase 2 — Rate-limit service

1. Implement atomic request-budget consumption.
2. Implement failed-verification recording and success resets.
3. Add standardized 429 responses with `Retry-After`.
4. Ensure no rate-limit transaction remains open during Argon2/TOTP verification.
5. Test concurrent requests against the same bucket.

### Phase 3 — Authentication hardening

1. Replace the in-memory `_fails` dictionary in `/api/login`.
2. Add persistent account/IP/pair request and failure budgets.
3. Aggregate 2FA failures across all login challenges for an account/source.
4. Preserve per-challenge five-attempt protection and TOTP replay protection.
5. Test the fresh-challenge bypass scenario explicitly.

### Phase 4 — Public and sensitive endpoints

1. Add pre-body IP request controls for signup and body-size guardrails.
2. Rate-limit join-request status and resubmission.
3. Add failed re-authentication budgets for password, 2FA, deletion, deactivation, and session revocation actions.
4. Add suitable budgets to sensitive administrator operations.
5. Preserve upload concurrency/storage controls and add only a modest upload-initiation budget if tests support it.

### Phase 5 — Server security dashboard

1. Add **Server → Security & Rate Limits** for global admins.
2. Display aggregate counts and recent trigger events.
3. Show masked source/account identifiers and temporary cooldowns.
4. Initially ship read-only monitoring and fixed safe defaults.
5. Add bounded profile/policy editing and audited manual cooldown clearing after the engine is stable.

### Phase 6 — Documentation and release

1. Update README and SECURITY documentation.
2. Document new environment variables, proxy trust, key backup, retention, and operational implications.
3. Provide a migration/backup warning.
4. Run the full existing test suite and all new rate-limit tests.
5. Package the complete updated XACIONA project without overwriting the user's `data/` directory.

## 14. Acceptance tests

Layer 3 should not be considered complete until the following pass:

### Persistence and concurrency

- A rate-limit bucket remains active after an application restart using the same database and key.
- Two concurrent attempts cannot both pass by racing the same final token/attempt slot.
- Expired buckets recover according to their policy windows.
- Cleanup removes stale bucket/event records without deleting active cooldowns.
- A missing/corrupt rate-limit key produces a clear operational warning and does not silently disable enforcement.

### Password login

- The current five-failure behavior remains effective but survives restart.
- A new client IP cannot bypass the account-level adaptive failure policy.
- Case/whitespace normalization does not create a new account bucket for the same username.
- Unknown and existing usernames have the same invalid-credential response shape.
- Successful login resets the intended failure bucket without clearing unrelated source-abuse history.
- The login request budget is checked before Argon2 verification.

### Two-factor authentication

- Five failures invalidate one challenge.
- Requesting a new challenge does not reset the account-wide TOTP failure budget.
- TOTP replay protection remains unchanged.
- Successful verification resets only the relevant failure state.

### Signup and join requests

- Signup floods are limited persistently.
- Oversized signup bodies are rejected before large profile-image processing.
- Status polling remains usable at the normal client polling interval.
- Repeated resubmission is throttled without changing the existing denial-count semantics.

### Sensitive endpoints and authorization

- Failed password/TOTP re-authentication is throttled.
- Rate-limit summaries and management APIs are global-admin-only.
- A normal member cannot read or modify policies, events, or another user's limiter state.
- Admin cooldown clearing requires re-authentication and creates an audit event.

### Client and deployment behavior

- 429 responses include a correct `Retry-After` header.
- UI displays the retry state without losing form contents.
- Direct client-supplied forwarded headers cannot spoof the rate-limit source IP.
- A configured trusted proxy is handled correctly.
- Normal users behind one office NAT can log in without hitting an overly strict shared-IP threshold.
- Existing session management, messaging, uploads, and 2FA tests continue to pass.

## 15. Decisions recommended before implementation

The following architecture decisions are recommended:

1. **Storage:** SQLite-backed persistent limiter for the default XACIONA deployment.
2. **Module:** Dedicated `app/rate_limit.py`; do not scatter counter logic across route handlers.
3. **Placement:** Enforcement in the backend; visibility/configuration under **Settings → Server → Security & Rate Limits**.
4. **Default administration:** Start with fixed safe defaults and a read-only dashboard; enable bounded admin tuning after the core service passes tests.
5. **Account lockout strategy:** Avoid permanent account lockouts. Use account-wide adaptive delay together with source/IP and IP+account budgets to reduce lockout-denial attacks.
6. **External infrastructure:** No required Redis dependency. Document reverse-proxy/firewall controls for public exposure and a future Redis option for multi-instance deployments.
7. **Scope:** Include login, 2FA, signup/join requests, sensitive re-authentication, and a careful upload-initiation policy. Keep WebSocket message-spam controls as a separately configurable anti-spam policy rather than mixing them into password brute-force logic.

---

## Final status

**Architecture plan complete. Implementation has not started.**

The recommended direction is a persistent, backend-enforced SQLite rate-limit service with a server-admin monitoring/configuration panel. This is the simplest design that fits XACIONA's current architecture while leaving a clear path to Redis or another shared store if the product later becomes a multi-instance service.
