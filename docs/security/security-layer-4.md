# XACIONA Security Layer 4

## Mandatory administrator two-factor authentication and sensitive-action verification

**Status:** Implemented in this project revision  
**Storage:** Existing SQLite database; no additional service is required.

Security Layer 4 makes authenticator-app TOTP mandatory for every global server administrator and adds short-lived, action-scoped identity verification before sensitive operations. Enforcement lives in the backend. Hiding a control in the browser is not considered authorization.

## 1. Administrator 2FA requirement

A global administrator is considered enrolled only when both `totp_enabled` is true and an encrypted `totp_secret_enc` value exists. An account with the administrator role that does not meet both conditions is placed in an enrollment-required state.

Until enrollment is complete, the HTTP security middleware allows only the minimum routes required to identify the account, check security status, start/complete TOTP enrollment, and log out. Other authenticated API calls return HTTP 403 with `code: ADMIN_2FA_REQUIRED`. WebSocket connections for such accounts are rejected; already-connected sockets revalidate their account state and close if the administrator becomes unenrolled.

The first administrator created through first-run setup is enrolled through the same restricted process. Existing administrators without 2FA are not grandfathered in: after upgrade, they must sign in with their password and complete enrollment before normal use.

### Enrolling an administrator

1. Sign in with the administrator's password.
2. XACIONA displays the mandatory full-screen enrollment interface.
3. Enter the current account password to start or rebind authenticator setup.
4. Scan the QR code or enter the manual secret in a TOTP-compatible authenticator.
5. Enter the current six-digit code.
6. XACIONA enables TOTP, generates twelve recovery codes, rotates the current session token, revokes other sessions, and closes old WebSocket connections.
7. Save or download the recovery codes before continuing. They are shown only once.

The setup secret, QR payload, login responses, and one-time recovery-code response use `Cache-Control: no-store` and `Pragma: no-cache` where returned. Do not share screenshots of the QR code or manual secret.

## 2. Login and recovery codes

Accounts with TOTP enabled must complete password login followed by either a current authenticator code or a recovery code. Recovery codes contain 128 bits of cryptographically random entropy. Twelve are generated when TOTP is enabled.

Only SHA-256 hashes of normalized recovery codes are stored in SQLite. A code is consumed using a conditional update inside a write transaction, so a code can succeed only once even if two requests race. Recovery-code login attempts use the persistent failed-verification budgets from Security Layer 3.

The Account security panel shows the number of unused recovery codes but never retrieves their values. Personal password changes require a current TOTP code (a recovery code is not an alternative). Personal account deletion and administrator-initiated account deletion require both a fresh TOTP code and one unused recovery code; the recovery code is consumed when the target-scoped grant is issued. Regeneration replaces all outstanding recovery codes, and requires current password plus a fresh authenticator code. A recovery code cannot authorize recovery-code regeneration.

## 3. Promotion and disabling rules

- A new administrator account must first be created as a regular member.
- The member must enable TOTP before a global administrator can promote the account.
- Direct API creation of a new global administrator is rejected.
- A global administrator cannot disable TOTP while retaining the global administrator role. Another administrator must first demote the account.
- Demotion clears sessions, pending login challenges, and outstanding step-up grants and closes the account's active WebSockets. Existing TOTP enrollment is retained; the former administrator may disable it later through the ordinary member flow after fresh verification.
- Group-level administrator roles are not the same as global server administrator status and do not independently trigger mandatory global-admin 2FA.

## 4. Sensitive-action verification grants

The shared `POST /api/me/security/verify` endpoint validates the current password and applies an operation-specific factor policy. For eligible ordinary-member actions, a fresh authenticator code or one unused recovery code may be accepted; ordinary members without TOTP can still use password-only verification for actions whose policy permits it. The password-change scope explicitly requires TOTP, and both personal and administrator-initiated account deletion require TOTP plus one unused recovery code.

A successful verification returns a cryptographically random grant. Only its token hash is stored. Each grant is bound to:

- the authenticated user;
- the exact active session ID;
- one exact operation and, where applicable, target ID;
- a two-minute expiry;
- one successful consumption.

Sensitive endpoints require the raw grant in the `X-Xaciona-Step-Up` request header. The backend checks the session, owner, scope, expiry, and unused state, then consumes it atomically. A grant cannot be replayed, transferred to another session, or substituted for a different action. The raw grant is held in browser memory only; it is not written to local storage, URLs, or audit records.

### Protected administrator operations

| Operation | Required scope |
|---|---|
| Approve or deny a join request | `admin.join_request.decide:<request_id>` |
| Create an account | `admin.account.create` |
| Update account role, status, display name, or password | `admin.account.update:<user_id>` |
| Permanently delete an account | `admin.account.delete:<user_id>` |
| Change server storage configuration | `admin.server.settings.update` |
| Create a server-managed group | `admin.group.create` |
| Delete a server-managed group | `admin.group.delete:<group_id>` |

Administrator read-only endpoints remain protected by the mandatory 2FA gate and normal role checks but do not prompt for step-up on every read.

### Protected personal account operations

| Operation | Required scope |
|---|---|
| Change password | `account.password.change` |
| Delete own account | `account.delete` |
| Deactivate own account | `account.deactivate` |
| Sign out all other sessions | `account.sessions.revoke_others` |
| Disable personal TOTP (not available to global admins) | `account.totp.disable` |
| Regenerate recovery codes | `account.totp.recovery.regenerate` |

For a member with TOTP enabled, these actions require both password and a fresh TOTP or an eligible unused recovery code. Recovery-code regeneration specifically requires a fresh authenticator code. For a member without TOTP, password-only step-up remains available.

A grant is consumed when the protected route checks it. If subsequent business validation fails (for example, a requested change is invalid), the user must request a new grant before retrying. This prevents one successful verification from authorizing repeated attempts.

## 5. Database records and audit trail

The implementation uses additive schema creation/migrations for:

- `totp_recovery_codes`: one-time recovery-code hashes and use timestamps;
- `security_verification_grants`: hashed grant tokens, owner/session/scope bindings, expiry, and consumption timestamp;
- `security_audit_events`: security and privileged-action outcomes.

Audit records include event time, actor and optional target IDs, event type, scope, result, masked source hint, and small non-sensitive metadata. Passwords, TOTP values, recovery-code plaintext, authenticator seeds, cookies, session tokens, and raw step-up grants must never be logged. Unused recovery-code hashes are retained until replaced or the account is removed; used codes and expired/consumed grants are pruned by maintenance. Security audit events are retained for up to 365 days by current maintenance policy.

The separate Layer 3 `security_events` table remains dedicated to rate-limit events and has its own shorter retention policy.

## 6. Offline administrator recovery

There is intentionally no remote unauthenticated 2FA-reset endpoint. If an administrator has lost both their authenticator and every unused recovery code, an operator with direct access to the server filesystem and database can run the local recovery helper.

1. Stop the XACIONA server.
2. Make a protected backup of `data/officechat.db`, `data/totp.key`, and `data/rate_limit.key`.
3. Open a local terminal in the project root using the same Python environment and `XACIONACHAT_DATA` setting as the server.
4. Run:

   ```sh
   python tools/recover_admin_2fa.py --username <username>
   ```

5. Type the exact phrase printed by the tool, `RESET ADMIN 2FA FOR @<username>`.
6. Restart XACIONA. The administrator remains a global administrator, but all sessions are revoked and the account is restricted to password login followed by mandatory authenticator enrollment.

The helper clears that account's TOTP seed, pending seed, recovery codes, login challenges, sessions, and outstanding step-up grants. It preserves the account, administrator role, messages, groups, files, server settings, `totp.key`, and `rate_limit.key`. It writes a local audit event. The script must be run interactively on the host and should never be exposed as a web endpoint.

## 7. Backup and deployment notes

- Back up `data/officechat.db`, `data/totp.key`, and `data/rate_limit.key` together, with appropriate access controls.
- Losing `totp.key` makes existing encrypted TOTP seeds unusable. Losing `rate_limit.key` causes Layer 3 integrity checks to fail closed.
- Keep the database and keys out of Git and support archives.
- The implementation uses SQLite and the existing single-process deployment model. No Redis or external authentication service is required.
- Administrators without 2FA will be restricted after upgrading. Notify administrators before deployment and have authenticator apps ready.

## 8. Verification and limitations

Automated tests cover mandatory enrollment, admin access restrictions, recovery-code generation and single-use behavior, step-up scope/session/expiry enforcement, admin promotion requirements, and regression behavior. Passing automated tests is not a penetration test or a guarantee that a deployment is secure. Keep the host, TLS certificates, reverse proxy, filesystem permissions, backups, and dependencies protected, and arrange an independent security assessment before public or sensitive production deployment.
