# XACIONA Security Layer 4 — Architecture and Implementation Plan

**Title:** Mandatory Administrator Two-Factor Authentication and Sensitive-Action Verification  
**Priority:** High  
**Status:** Implemented in this project revision; see [`SECURITY_LAYER_4.md`](SECURITY_LAYER_4.md) for the implementation reference.  
**Baseline reviewed:** Latest available XACIONA project archive containing Security Layers 2 and 3, `CONTRIBUTING.md`, `LICENSE.md`, and `SECURITY.md`.

---

## 1. Executive summary

Security Layer 4 will make authenticator-app 2FA mandatory for every global server administrator and require fresh identity verification before high-impact operations.

The controls will be implemented primarily in XACIONA's backend. The UI will guide administrators through enrollment and verification, but it will never be the security boundary. HTTP endpoints and WebSocket connections must independently enforce the rules.

Recommended placement:

- **Settings → Account:** Personal 2FA enrollment, recovery codes, and account security status.
- **Settings → Admin Management / Server:** The administrator's sensitive operations invoke step-up verification before they are submitted. A read-only 2FA status may be shown in account management, but an administrator must not be able to manage another person's authenticator secret or recovery codes.
- **Backend:** Mandatory admin 2FA gate, verification grants, recovery-code validation, replay protection, and audit events.

This layer does not require a separate service. It will use XACIONA's existing FastAPI backend, SQLite database, encrypted TOTP secrets, session system, and Security Layer 3 rate limiter.

## 2. Current implementation findings

The following points were checked against the current source (`app/main.py`, `app/db.py`, `app/security.py`, `app/rate_limit.py`, `app/static/app.js`, and `README.md`).

### 2.1 Existing 2FA behavior

- `users` already has `totp_enabled`, `totp_secret_enc`, `totp_pending_secret_enc`, and `totp_last_counter` columns.
- TOTP secrets are encrypted using the server-local `data/totp.key` Fernet key.
- Six-digit, 30-second TOTP verification is implemented, and `totp_last_counter` prevents reuse of an already accepted time-step.
- Login only asks for 2FA when `totp_enabled` is true. An administrator with 2FA disabled currently receives a normal session after password verification.
- `/api/me/totp/setup` currently requires an authenticated session but does not ask for the current password before creating a pending secret.
- `/api/me/totp/enable` requires a valid code from the pending secret.
- `/api/me/totp/disable` requires the account password and a valid authenticator code.
- There is no recovery-code table or recovery-code login path.

### 2.2 Existing administrator authorization

- The `admin_user` dependency checks `is_admin` and applies the Security Layer 3 administrator request budget.
- Global administrator routes include join-request decisions, account management/deletion, server settings, user creation/updates, and server group creation/deletion.
- Group-level member management is separately permissioned using group membership roles; it is not identical to global server administration.
- The permanent account-delete route currently asks for the administrator password and asks for a TOTP code only when 2FA is enabled.
- Other global administrator write routes generally do not require a fresh password or authenticator code.

### 2.3 Existing personal sensitive actions

- Password change, account deletion, and account deactivation already require the current password.
- Sign-out-all-other-sessions requires the password and a fresh TOTP code when 2FA is enabled.
- Disabling 2FA requires both password and TOTP.
- Account deletion and deactivation do not currently require a TOTP code when the account has 2FA enabled.
- Password change does not currently require a TOTP code when the account has 2FA enabled.
- Security Layer 3 already provides persistent, account-aware failed-verification throttling and source request limits that can be reused.

These are the baseline gaps Layer 4 will address.

## 3. Goals and non-goals

### Goals

1. Every global administrator must have authenticator-app 2FA enabled before using normal XACIONA functionality or privileged APIs.
2. Existing administrator accounts without 2FA must be forced through enrollment after upgrade.
3. The first administrator must be able to complete enrollment during initial setup without opening a temporary security bypass.
4. Administrator actions with material security, account, or server impact must require fresh password + TOTP verification.
5. TOTP codes must remain non-replayable, and verification grants must be short-lived, session-bound, action-scoped, and single-use.
6. Users who have enabled 2FA must also be asked for a fresh TOTP code for their own high-impact account actions.
7. Administrators must not be able to disable 2FA while they retain global administrator privileges.
8. Provide one-time recovery codes to reduce the risk of permanently losing access if an authenticator device is lost.
9. Preserve existing accounts, sessions where safe, messages, files, group memberships, rate-limit records, and configuration through non-destructive migration.
10. Test backend authorization independently of frontend visibility.

### Non-goals

- Replacing TOTP with hardware security keys or passkeys in this layer.
- Building an external identity provider or SSO integration.
- Making 2FA mandatory for ordinary members. Members may continue to opt in.
- Treating group administrators as global server administrators. Group-role permissions remain distinct unless an operation is performed through a global-admin-only endpoint.
- Creating a distributed authentication service. The implementation remains for the current single-process SQLite deployment.

## 4. Mandatory administrator 2FA design

### 4.1 Enforcement rule

A user with `is_admin = 1` and `totp_enabled = 0` is in **administrator enrollment-required state**. This state is derived from existing database fields, so no separate user flag is needed.

The server will allow only a small enrollment/recovery allowlist while this state is active:

- `GET /api/me` (returns the minimum data needed to render the forced-enrollment screen; no unrelated private data).
- `POST /api/me/totp/setup` (requires the current password).
- `POST /api/me/totp/enable` (requires the pending-secret TOTP code).
- recovery-code acknowledgement/download UI support where required.
- `POST /api/logout`.
- health/readiness and static application assets.

All other authenticated HTTP APIs will return a stable machine-readable response, for example:

```json
{
  "detail": "Administrator two-factor authentication is required.",
  "code": "ADMIN_2FA_REQUIRED"
}
```

The exact response contract will be documented and handled consistently by the frontend.

WebSocket connections for an administrator without 2FA will be rejected. If an already-open admin connection becomes enrollment-required because of promotion or an administrative state change, it will be disconnected and must reconnect after enrollment.

### 4.2 Login and bootstrap lifecycle

- An administrator who already has 2FA follows the existing password → TOTP login flow.
- An administrator without 2FA may receive a restricted enrollment session after password verification. This session cannot read conversations, receive live events, call admin APIs, or use normal application features.
- The first administrator created by `/api/setup` is also placed into this restricted state. The bootstrap flow must immediately guide the creator through enrollment.
- The setup endpoint must verify the current password before generating a pending authenticator secret. This prevents a stale or hijacked session alone from binding a new authenticator to the administrator account.
- After successful enrollment, rotate the current session token, revoke all other sessions for that account, close existing sockets, and reload the account state. This prevents pre-enrollment sessions from surviving as trusted sessions.
- All existing administrators without 2FA will be gated on their next HTTP request/WebSocket reconnect after the upgrade. They will not be silently grandfathered in.

### 4.3 Promotion and administrator creation

- Promotion to global administrator should require that the target account has already enabled 2FA. The UI should explain that the member must enable 2FA in Account settings first.
- Creating a new account directly as an administrator should be disallowed in the initial release. Create it as a member, have that person enroll 2FA, then promote them.
- First-run bootstrap is the only automatic initial-admin exception, and it is restricted to enrollment-only access until setup completes.
- Demotion of a global administrator removes the mandatory-admin gate for that account, but does not automatically disable their TOTP. The former administrator may disable it later through the normal member flow after reauthentication.
- Any role promotion/demotion must revoke or refresh sessions and sockets so permissions cannot remain stale.

### 4.4 Disabling administrator 2FA

The `/api/me/totp/disable` endpoint must reject requests while `is_admin = 1`, even if the caller submits a correct password and code. The response should explain that the account must first be demoted by another authorized global administrator.

This prevents a UI-only lock from being bypassed with a direct API request.

## 5. Sensitive-action verification design

### 5.1 Recommended approach: short-lived, action-scoped verification grants

Rather than adding password and TOTP fields independently to every administrator request body, add a shared step-up verification flow.

1. The user starts a sensitive action in the UI.
2. A shared **Confirm your identity** dialog asks for the current password and a fresh six-digit TOTP code. For eligible recovery scenarios, it may accept one unused recovery code instead of TOTP.
3. The browser requests a step-up grant for a specific action scope.
4. The backend validates the password, validates and consumes the current TOTP time-step (or one recovery code), and issues a cryptographically random grant.
5. Only the grant hash is persisted. The raw grant is returned once to the browser.
6. The browser submits the grant with the requested sensitive operation.
7. The backend verifies that the grant belongs to the same user and session, matches the exact action scope, has not expired, and has not been consumed.
8. The operation consumes the grant atomically in the same database transaction as the sensitive change.

Suggested grant lifetime: **2 minutes**. Grants are single-use and cannot be used for a different target account, server setting, group, or action.

### 5.2 Grant storage

Add a `security_verification_grants` table with fields similar to:

| Field | Purpose |
|---|---|
| `token_hash` | Hash of the random grant token; never store the raw token. |
| `user_id` | Administrator or account owner who passed verification. |
| `session_id` | Session to which the grant is bound. |
| `action_scope` | Exact operation and target identifier. |
| `issued_at` | Grant creation timestamp. |
| `expires_at` | Short expiration timestamp. |
| `consumed_at` | Null until the operation consumes the grant. |

Add indexes for `user_id`, `session_id`, and `expires_at`. Expired and consumed grants should be cleaned periodically.

### 5.3 Grant endpoint and enforcement

Proposed endpoint:

- `POST /api/me/security/verify`

Example request fields:

- `password`
- `code`
- `action_scope`

The backend must not accept arbitrary wildcard scopes. It must validate the requested scope against a server-side allowlist and verify the caller has permission to perform that operation before issuing a grant.

Sensitive endpoints must receive the grant in a dedicated header, for example `X-Xaciona-Step-Up`, or a clearly defined request field. The grant must be consumed with an atomic conditional update so two concurrent requests cannot both use it.

Do not put password, TOTP code, or the raw grant in URL query strings, browser storage, logs, or audit events.

### 5.4 Administrator operations requiring step-up

The initial allowlist should cover global-admin write operations with material impact:

| Operation | Example action scope | Why it requires verification |
|---|---|---|
| Approve or deny a join request | `admin.join_request.decide:<request_id>` | Controls account admission. |
| Create a server account | `admin.account.create` | Creates a server identity. |
| Change account role/status/password | `admin.account.update:<user_id>` | Can grant privilege, disable access, or reset credentials. |
| Permanently delete an account | `admin.account.delete:<user_id>` | Destructive account and data operation. |
| Change server storage settings | `admin.server.settings.update` | Changes a server-wide resource policy. |
| Create a server group | `admin.group.create` | Creates server-managed collaboration space. |
| Delete a server group | `admin.group.delete:<group_id>` | Destructive operation affecting group content/access. |

Global-admin endpoints for reading account or server information remain protected by the mandatory 2FA gate but do not need a new challenge for every read.

Group-role operations are separate. A regular group administrator is not automatically subject to global-admin step-up rules solely because they manage a group. Their existing group permissions continue to apply. If a global-admin-only endpoint is used, the global administrator step-up rules apply.

### 5.5 Personal account operations

For every member who has enabled TOTP, require both the current password and a fresh non-replayed TOTP code for:

- password change;
- permanent account deletion;
- account deactivation;
- signing out all other sessions;
- disabling TOTP;
- regenerating recovery codes.

Current password checks remain in place. TOTP adds another factor; it does not replace password confirmation.

For ordinary members who have not enabled TOTP, existing password reauthentication remains available. Global administrators cannot be in this state after enforcement.

## 6. Recovery codes and account recovery

Mandatory 2FA introduces a lockout risk if an administrator loses their authenticator device. Recovery codes should be included in the same release.

### 6.1 Recovery-code policy

- Generate **10 one-time recovery codes** when an account enables TOTP.
- Use cryptographically random values with sufficient entropy (at least 128 bits per code).
- Display the codes only once after successful enrollment; allow a user to download or copy them.
- Store only hashes of codes in the database. Never store plaintext recovery codes.
- A code can be consumed once only, atomically.
- Login may accept either a current TOTP code or one unused recovery code.
- Step-up verification may also accept one unused recovery code, subject to the same single-use rule and strict audit logging.
- Show the number of unused recovery codes in Account settings, never the code values.
- Regeneration requires current password plus a fresh TOTP code (not an old recovery code); regeneration invalidates all previous codes.

### 6.2 Recovery if all codes are lost

Document an offline recovery procedure that requires direct server filesystem access and an explicit administrator action. It should:

- verify that the operator controls the server;
- identify the target account unambiguously;
- require an explicit confirmation phrase;
- write an audit event;
- revoke all sessions and login challenges for that account;
- clear the old TOTP secret and recovery codes;
- place the account into enrollment-required state;
- never silently disable mandatory 2FA for an administrator.

The exact command should be designed and reviewed before implementation. Avoid a remotely accessible unauthenticated reset endpoint.

## 7. Database and migration plan

Existing TOTP user columns and the existing `totp.key` encryption mechanism should be reused.

Proposed additive schema:

### `totp_recovery_codes`

- `id INTEGER PRIMARY KEY`
- `user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE`
- `code_hash TEXT NOT NULL UNIQUE`
- `created_at INTEGER NOT NULL`
- `used_at INTEGER`

Add an index on `(user_id, used_at)`.

### `security_verification_grants`

- `token_hash TEXT PRIMARY KEY`
- `user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE`
- `session_id TEXT NOT NULL`
- `action_scope TEXT NOT NULL`
- `issued_at INTEGER NOT NULL`
- `expires_at INTEGER NOT NULL`
- `consumed_at INTEGER`

Add indexes on `(user_id, session_id)`, `expires_at`, and `consumed_at` as appropriate.

### Audit events

The Layer 3 `security_events` table primarily records rate-limiting events. Do not overload its semantics. Add a distinct `security_audit_events` table for important authentication and privileged-action outcomes, with no secrets or raw tokens. Suggested data:

- timestamp;
- actor user ID (nullable for some pre-auth events);
- target user ID (nullable);
- event type;
- action scope;
- result (`success`, `failure`, `denied`, `revoked`);
- safe source fingerprint / masked network hint;
- short non-sensitive metadata JSON.

Audit events should include administrator 2FA enrollment/disable attempts, successful step-up verification, failed step-up verification, recovery-code use/regeneration, role promotion/demotion, and sensitive admin changes. Never log passwords, TOTP codes, recovery codes, raw grant tokens, session cookies, or TOTP seeds.

All schema changes must be additive and non-destructive. Existing users and content must be preserved.

## 8. Frontend and user experience

### 8.1 Account settings

Add or update the 2FA panel under **Settings → Account**:

- For members: existing optional setup/manage behavior plus recovery-code management.
- For administrators with 2FA enabled: show **Required for administrator accounts** and do not show a disable action.
- For administrators without 2FA: show a mandatory enrollment screen, not an optional dismissible prompt.
- Show remaining recovery-code count and a regenerate action.

### 8.2 Forced enrollment screen

The enrollment screen should explain why access is restricted, show a QR code and manual key, request the current password before generating the pending secret, and require a fresh authenticator code to finish.

After enrollment, show the one-time recovery codes with a clear warning to save them. Do not show them again after leaving that screen.

### 8.3 Sensitive-action dialog

Create one reusable, accessible dialog:

**Confirm your identity**
- Action description (for example, “Permanently delete this account”).
- Current password field.
- Six-digit authenticator code field.
- A recovery-code alternative where supported.
- Clear errors for expired, already-used, or rate-limited verification.
- Cancel and confirm buttons.

The dialog must be keyboard accessible, responsive, and consistent with XACIONA's existing modal design. It must not close or fail silently when verification is required.

## 9. Rate limiting and abuse resistance

Reuse Security Layer 3's persistent limiter and failed-verification helpers.

Add or confirm limits for:

- admin step-up grant issuance;
- TOTP enrollment and confirmation;
- recovery-code login attempts;
- recovery-code regeneration;
- offline recovery command usage (audit/operational control rather than HTTP throttling).

A failed verification must not issue a grant. A valid TOTP counter must be consumed exactly once. A grant must be consumed atomically. Rate-limiter storage failures must fail closed for sensitive actions.

## 10. Operational impact and compatibility

| Area | Expected impact |
|---|---|
| Existing administrators without 2FA | They will be restricted to enrollment/logout until 2FA is enabled. Plan an upgrade notice. |
| Existing admins with 2FA | Normal login continues; sensitive writes require step-up verification. |
| Ordinary members without 2FA | Existing login remains unchanged; password confirmation remains for account actions. |
| Ordinary members with 2FA | They must provide a fresh TOTP for high-impact personal account actions. |
| Group administrators | Group-level permissions remain distinct from global server administration. |
| Existing sessions | Admin sessions without TOTP become restricted. Successful enrollment rotates the current session and revokes the others. |
| WebSockets | Admins without TOTP cannot connect or receive live messages. |
| Performance | A small additional SQLite write occurs on step-up verification, grant consumption, and audit logging. Keep transactions short. |
| Deployment | No Redis or external service is required. SQLite and the existing local TOTP key remain in use. |

### Deployment warning

Before deploying, notify all current administrators that authenticator-app access and saved recovery codes will be required. Each administrator should have an authenticator app ready. The first server administrator should complete enrollment immediately after upgrading. Back up `data/officechat.db`, `data/totp.key`, and `data/rate_limit.key` securely before migration.

## 11. API design summary

Proposed additions / changes (exact route names may be adjusted during implementation while preserving these semantics):

| Route | Purpose |
|---|---|
| `POST /api/me/totp/setup` | Require current password; create pending TOTP secret. |
| `POST /api/me/totp/enable` | Verify enrollment code, enable TOTP, generate recovery codes, rotate session. |
| `POST /api/login/2fa` | Accept a TOTP code or one-time recovery code. |
| `POST /api/me/security/verify` | Verify password + TOTP/recovery code and issue an action-scoped grant. |
| `GET /api/me/security/status` | Return 2FA required/enabled state and recovery-code count (never code values). |
| `POST /api/me/totp/recovery-codes/regenerate` | Step-up protected recovery-code regeneration. |
| `POST /api/me/totp/disable` | Reject while the account is a global administrator; otherwise retain strong verification. |

Sensitive admin write endpoints will require the one-time grant in a header. The backend will independently map each endpoint to its expected action scope.

## 12. Implementation sequence

1. **Database layer:** Add additive migration for recovery codes, verification grants, and audit events.
2. **Verification service:** Build TOTP/recovery-code verification, atomic TOTP-counter update, grant issuance, grant validation/consumption, and audit helpers.
3. **Mandatory admin gate:** Restrict HTTP APIs and WebSockets for admins without 2FA; implement bootstrap and existing-admin enrollment behavior.
4. **TOTP lifecycle:** Require password for setup; generate recovery codes at enrollment; add one-time login recovery; prevent admin 2FA disable.
5. **Sensitive action integration:** Protect the listed admin routes and personal high-impact routes; reuse Layer 3 throttling.
6. **Frontend:** Forced admin enrollment, recovery-code display/management, and reusable sensitive-action confirmation dialog.
7. **Documentation:** Update README, SECURITY, and Layer 4 implementation documentation with enrollment, recovery, backup, and operational impact.
8. **Validation:** Run migration tests, API authorization tests, WebSocket tests, frontend checks, full test suite, and ZIP integrity check.

## 13. Acceptance and security test plan

### Mandatory administrator 2FA

- [ ] Existing admin with 2FA enabled can sign in normally.
- [ ] Existing admin without 2FA can access only the enrollment allowlist and logout.
- [ ] First-run admin is forced to enroll before using normal features.
- [ ] Admin without TOTP cannot call any admin read/write API outside the allowlist.
- [ ] Admin without TOTP cannot establish or retain a WebSocket connection.
- [ ] Password is required to start/rebind TOTP enrollment.
- [ ] Enrollment requires a valid, non-replayed TOTP code.
- [ ] Successful enrollment rotates the current session and revokes other sessions.
- [ ] Admin cannot disable TOTP through the UI or direct API.
- [ ] Promotion to admin is denied unless the target has enabled TOTP.
- [ ] Creating a new admin directly is denied; create as member and promote after enrollment.
- [ ] Demotion updates active sessions and WebSocket permissions.

### Recovery codes

- [ ] Exactly ten codes are generated at enrollment.
- [ ] Plaintext codes are shown only once.
- [ ] Only hashes are stored.
- [ ] Each code works once at login and cannot be reused.
- [ ] Code consumption is atomic under concurrent requests.
- [ ] Recovery-code counts update accurately.
- [ ] Regeneration invalidates all prior codes and requires password + fresh TOTP.
- [ ] Recovery-code attempts are persistently rate-limited.

### Sensitive actions

- [ ] Valid verification grant is bound to user and current session.
- [ ] Grant is bound to the exact action scope and target.
- [ ] Grant expires after the configured short TTL.
- [ ] Grant can be consumed exactly once, including under concurrent requests.
- [ ] Wrong password or TOTP issues no grant.
- [ ] A grant for one action cannot authorize another action or target.
- [ ] Every listed admin write endpoint rejects missing, invalid, expired, mismatched, or already-consumed grants.
- [ ] User with enabled TOTP must provide a fresh TOTP for password change, account deletion, deactivation, and sign-out-all.
- [ ] Rate limiting returns HTTP 429 with `Retry-After`; limiter failure fails closed for sensitive operations.

### Regression and compatibility

- [ ] Ordinary member password-only login remains unchanged when member TOTP is disabled.
- [ ] Ordinary member TOTP login remains functional.
- [ ] Existing data, users, groups, messages, files, sessions, and Layer 3 rate-limit records survive migration.
- [ ] Existing admin account enrollment works without resetting accounts or deleting content.
- [ ] Existing session management and WebSocket revocation tests continue to pass.
- [ ] No secrets appear in API responses, logs, or audit events.
- [ ] Mobile and desktop enrollment and verification UI work correctly.

## 14. Decisions to keep fixed during implementation

- Mandatory 2FA applies to **global server administrators**, not ordinary group administrators.
- A global administrator cannot disable 2FA while retaining global administrator status.
- A target must enable 2FA before being promoted to global administrator.
- Direct creation of a new global administrator is disallowed; create the account as a member, let it enroll, then promote it.
- Existing administrators without 2FA are restricted to enrollment/logout after upgrade.
- Sensitive grants are short-lived, action-scoped, session-bound, and single-use.
- TOTP and recovery-code checks are performed server-side and persisted atomically.
- The system remains embedded in XACIONA's backend and SQLite deployment; no separate service is required.

---

**Planning conclusion:** Layer 4 should be implemented as a backend-enforced administrator 2FA gate plus a reusable, one-time step-up verification service. The Account interface handles enrollment and recovery; Server/Admin interfaces invoke confirmation before privileged mutations. This provides consistent enforcement without scattering password/TOTP logic across every route or trusting the browser UI.
