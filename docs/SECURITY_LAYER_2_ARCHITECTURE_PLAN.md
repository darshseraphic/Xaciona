# XACIONA Security Layer 2 — WebSocket Session Revocation and Session Management

**Status:** Architecture and implementation plan only  
**Scope:** WebSocket session validity, session revocation, and user-facing active-session management  
**Priority:** Critical  
**Code changes in this document:** None

## 1. Executive summary

Layer 2 will make the database-backed login session the single authority for both HTTP requests and WebSocket connections. Revoking a session must stop that session from receiving live events or sending messages. Logout, password changes, administrator resets, account deactivation, and account deletion must revoke the appropriate sessions and close the matching WebSocket connections.

The Account settings page will also gain an **Active Sessions** section. A user will be able to identify their signed-in browsers/devices, see when each session was created and last used, and sign out individual sessions or all other sessions.

The implementation will preserve XACIONA's existing cookie authentication model. Raw session tokens will continue to exist only in HttpOnly cookies; the database and APIs will never expose them.

## 2. Findings from the current source

The review is based on `XACIONA_Enterprise_Storage_Input_Fix.zip`, the latest project archive available for this planning task.

| Area | Current implementation | Gap to address |
|---|---|---|
| Session database | `sessions` stores `token_hash`, `user_id`, `created_at`, and `expires_at`. | No public session identifier, device metadata, or last-activity timestamp for a session-management screen. |
| Session creation | `_start_session()` generates a random token, stores its SHA-256 hash, and sets an HttpOnly, SameSite=Strict cookie. | Session creation does not record a device/browser label or last-used metadata. |
| WebSocket authentication | `/ws` validates the cookie when the socket connects. | Connection registration is keyed only by user ID, not by the exact session that authenticated it. |
| WebSocket message sends | The `send` path calls `user_from_token()` again. | This is good defense for send events, but it does not cover all socket activity. |
| WebSocket heartbeat | A `ping` currently receives a `pong` without checking whether its session still exists or has expired. | An idle or revoked socket may remain connected. |
| Outgoing live events | `Hub` broadcasts to all sockets registered for a user. | A stale socket can continue receiving pushed events until it is explicitly closed. |
| Hub registry | `Hub.conns` maps `user_id` to a set of WebSockets. `kick()` closes every socket for a user. | It cannot close one session while keeping that user's other sessions connected. |
| Logout | `/api/logout` deletes the current session row and clears the cookie. | It does not call the Hub to close the matching WebSocket immediately. |
| Password change | The current session is kept and other session rows are deleted. | Other session WebSockets are not individually closed; the Hub cannot target them. |
| Admin password reset / deactivation | Relevant session rows are deleted and `hub.kick(user_id)` is called. | This closes all of that user's sockets, but the system has no session-level targeting or session list. |
| Account deactivation / deletion | Session rows are deleted and the user's sockets are kicked. | This should be unified through one revocation service to avoid lifecycle gaps. |
| Session management UI | Account settings currently provide logout, password, deactivation, and deletion controls. | There is no list of active sessions or remote sign-out control. |

### Main security issue

A WebSocket authenticated by a session can remain in the in-memory Hub after the corresponding database session row is deleted. Some account-management paths explicitly kick the user, but ordinary logout does not. Also, the Hub cannot distinguish one browser session from another. The new design addresses revocation by exact session ID and makes every WebSocket periodically revalidate its session.

## 3. Security goals

1. **Immediate local revocation:** When XACIONA revokes a session in the running server process, all WebSockets authenticated by that session close immediately.
2. **Database is authoritative:** A missing, expired, or revoked database session must never be accepted for a new HTTP request or WebSocket connection.
3. **No post-revocation live access:** A revoked socket must not send messages, receive private live events, or remain counted as online.
4. **Session-level control:** Revoking one browser/device must not sign out the user's other sessions.
5. **User control:** Each user can view and revoke only their own sessions.
6. **Safe password changes:** Password changes invalidate old sessions and rotate the current session token.
7. **Administrator control:** Admin password resets and account deactivation revoke every session for the affected account.
8. **Privacy:** Raw session tokens are never returned by an API or stored in the database. Session metadata is visible only to the account owner.
9. **Backward compatibility:** Existing databases are migrated without deleting valid accounts, messages, files, or active session rows unnecessarily.
10. **Testability:** Revocation behavior is tested across multiple browser sessions and multiple WebSockets per session.

## 4. Proposed architecture

### 4.1 Database: session metadata and identifiers

Keep the existing `sessions` table and add the following fields through a forward-only migration:

| Field | Purpose |
|---|---|
| `session_id` | Random opaque identifier used by the session-management API. It is not an authentication credential. |
| `last_seen_at` | Timestamp of the last authenticated activity, updated with throttling. |
| `user_agent` | Truncated browser/device user-agent string used to create a readable device label. |
| `ip_address` | Optional source IP captured from the direct client connection or a specifically trusted proxy. Visible only to the owning user. |

Implementation requirements:

- Continue storing only `token_hash`; never store the raw cookie token.
- Generate `session_id` using a cryptographically secure random value.
- Add a unique index for `session_id` and an index on `(user_id, expires_at)`.
- Existing session rows receive a new `session_id`; their current expiry and token hash remain intact.
- Initialize `last_seen_at` from `created_at` for migrated rows.
- Limit user-agent length and sanitize control characters before storing or displaying it.
- Do not perform IP geolocation. IP metadata is informational and is not treated as proof of device identity.
- Delete expired session rows during normal cleanup.

### 4.2 Session service: one place for all revocation

Introduce a small session-management service/module responsible for:

- Creating sessions and setting the cookie.
- Resolving a cookie to a valid session and its user.
- Listing active sessions for the current user.
- Revoking one session.
- Revoking all sessions for a user.
- Revoking all sessions except the current one.
- Rotating the current session after a password change.
- Updating `last_seen_at` at a bounded interval.

All existing routes that directly delete from `sessions` should call this service instead. The service must collect the relevant session IDs before deleting rows so matching WebSockets can be closed.

### 4.3 WebSocket registry: bind every socket to a session

Refactor the in-memory Hub so each connection is associated with both:

- `user_id` — needed for user presence and broadcasts.
- `session_id` (and the token hash internally) — needed for exact session revocation and validation.

The Hub should provide operations equivalent to:

- `add(user_id, session_id, websocket)`
- `remove(user_id, session_id, websocket)`
- `kick_session(session_id)`
- `kick_user(user_id)`
- `send_to_users(user_ids, payload)`

When one session is revoked, only its sockets are closed. Other sessions for that user remain connected. Presence changes to offline only when the user has no remaining live sockets.

When a socket is accepted, the server will:

1. Resolve the session cookie from the database.
2. Reject missing, expired, or inactive sessions before accepting.
3. Accept and register the connection with the resolved `session_id`.
4. Recheck the session after registration to close the small race where revocation could occur between initial validation and Hub registration.
5. Remove the exact socket/session binding in `finally`, regardless of how the connection ends.

### 4.4 WebSocket heartbeat and revalidation

The current browser sends a ping every 25 seconds. Keep the heartbeat but make it security-relevant.

Server behavior:

- On every `ping`, check that the session row still exists, has not expired, and belongs to an active user before sending `pong`.
- Continue revalidating before processing every state-changing WebSocket event, including message sends.
- Add a server-side idle timeout/wakeup so a socket is revalidated even when a browser is backgrounded and does not send pings.
- Close the socket with a policy/authorization close code when the session is invalid.
- Remove the connection from the Hub immediately after invalidation.

Browser behavior:

- Track the last `pong` time.
- If the socket stops responding, close it and follow the existing reconnect path.
- If reconnect or the `/api/me` check returns 401, clear authenticated client state and show the sign-in screen instead of retrying forever.
- A revoked session must not silently reconnect using the old cookie.

### 4.5 Session-management API

Add owner-scoped endpoints:

| Endpoint | Purpose |
|---|---|
| `GET /api/me/sessions` | List the current user's unexpired sessions, including a current-session flag. |
| `DELETE /api/me/sessions/{session_id}` | Revoke one session belonging to the current user. |
| `POST /api/me/sessions/revoke-others` | Revoke every session except the session used by the current request. |

Response fields should be limited to:

- `session_id`
- readable device/browser label
- operating-system/browser summary where determinable
- source IP, if enabled
- `created_at`
- `last_seen_at`
- `expires_at`
- `is_current`

Never return `token_hash`, cookie values, or internal authentication material. Return `Cache-Control: no-store` for session-management responses.

Authorization rules:

- A user can only list or revoke rows whose `user_id` equals their own ID.
- A foreign or unknown `session_id` returns a non-revealing 404 response.
- Session IDs are random identifiers, not bearer tokens.
- Bulk revoke requires current-password confirmation; when TOTP is enabled, require a fresh authenticator code as well.
- Revoking the current session clears its cookie and signs that browser out.

### 4.6 Account settings UI

Add an **Active Sessions** panel in Account settings.

Each session entry should show:

- Device/browser label.
- Current device badge when applicable.
- Created date/time.
- Last active date/time.
- Expiration date/time.
- IP address when the server is configured to retain it.
- A **Sign out** action for that session.

Add a **Sign out all other devices** action. It must request password confirmation and, where enabled, TOTP verification.

UI behavior:

- Refresh the session list after revocation.
- If the user revokes the current session, sign out immediately.
- If another session is revoked, leave the current page and current WebSocket connected.
- Make the session list responsive on phone screens; use cards rather than a wide desktop-only table.
- Show a clear empty state when no other sessions exist.

Do not make this a global admin-facing list in this layer. Users manage their own sessions; existing administrator account controls remain the path for force-revoking another user's sessions.

## 5. Session lifecycle behavior

| Event | Required session behavior | WebSocket behavior |
|---|---|---|
| First-run setup / login / successful 2FA | Create session with hash, opaque ID, timestamps, and metadata. | New socket authenticates against that session. |
| Logout | Delete only the current session. | Immediately close sockets bound to that session. |
| Sign out one device | Delete only the selected owner's session. | Immediately close only sockets bound to that session. |
| Sign out all other devices | Delete all of the user's sessions except the current one. | Close sockets for every deleted session; current socket stays connected. |
| Password change | Revoke all previous sessions and create a fresh session for the current browser with a rotated cookie. | Close all old sockets; current browser reconnects with the new cookie. |
| Administrator resets password | Revoke every session for the target user. | Close all of the target user's sockets. |
| Administrator deactivates account | Revoke every session for the target user. | Close all of the target user's sockets. |
| User deactivates account | Revoke every session for that user. | Close all of that user's sockets. |
| Account deletion | Delete session rows through FK cascade or explicit revocation. | Close all of that user's sockets. |
| Session expiry | Session becomes invalid at `expires_at`. | Close on the next heartbeat or server-side revalidation timeout. |
| User role/account-state change | Re-read current user state before privileged actions. | Refresh or close sockets as appropriate; do not retain stale authorization state. |

## 6. Presence and multiple devices

A user may have several browser sessions and several WebSockets in one session. Presence must therefore be calculated from the set of valid connections, not from a single boolean.

- Revoking one session does not show the user as offline if another valid session remains connected.
- Closing one tab does not show the user as offline if another tab/device remains connected.
- A revoked or expired session must be removed from online presence.
- Existing privacy settings continue to control who can see a user's activity.

## 7. Deployment and scaling assumption

The current Hub is process-local. The initial Layer 2 implementation should preserve the current single-Uvicorn-process deployment model used by the XACIONA launcher.

To prevent stale sockets if a deployment is later run with multiple worker processes, each worker must periodically revalidate its WebSocket sessions against SQLite. That provides bounded detection if a revoke action occurs in a different worker. Truly immediate cross-worker revocation and presence synchronization would require a shared event bus such as Redis Pub/Sub or another supported broker; that is not required for the first implementation unless multi-worker hosting is an immediate requirement.

The README should document the supported worker model. Do not claim cross-worker instantaneous revocation unless a shared notification mechanism is implemented and tested.

## 8. Migration and backward compatibility

- Use forward-only SQLite migrations; do not drop or rebuild the `sessions` table.
- Preserve every still-valid existing `token_hash` and `expires_at` value.
- Generate opaque `session_id` values for current sessions.
- Backfill `last_seen_at` from `created_at`.
- Treat old rows with missing user-agent/IP metadata as **Unknown device** rather than deleting them.
- Keep cookie name, cookie security flags, Argon2 password hashes, TOTP secrets, and the existing 14-day lifetime unchanged in this layer.
- If a migration fails, application startup must fail with a clear error rather than silently starting with partial session state.

## 9. Test and acceptance plan

### Database and API tests

1. Existing database migration adds session metadata while preserving valid sessions.
2. New login creates a unique session ID and stores only a token hash.
3. `GET /api/me/sessions` returns only the caller's sessions and never exposes token hashes.
4. A user cannot list or revoke another user's session.
5. Revoking one session deletes only that session.
6. Bulk revoke keeps the current session and deletes other sessions only after successful reauthentication.
7. Expired sessions are not listed as active and cannot authenticate.

### WebSocket tests

8. A valid session can connect and send a message.
9. Logging out closes its WebSocket immediately.
10. Revoking a remote session closes only that session's sockets.
11. Another session belonging to the same user remains connected after a single-session revoke.
12. Password change rotates the current session, closes old sockets, and allows the current browser to reconnect.
13. Administrator password reset closes all target-user sockets.
14. Administrator deactivation closes all target-user sockets.
15. Account deactivation and deletion close all affected sockets.
16. A revoked socket cannot send messages after revocation.
17. A revoked socket cannot receive subsequent private live events.
18. An idle socket is closed after its session expires or is revoked, even if no message is sent.
19. Multiple valid sessions preserve online presence until the last connection closes.
20. Reconnection with a revoked cookie results in sign-out, not an endless reconnect loop.

### UI checks

21. Active Sessions appears in Account settings on desktop and mobile.
22. Current device is clearly marked.
23. Signing out another session refreshes the list without signing out the current browser.
24. Signing out the current session returns the browser to the sign-in screen.
25. Device metadata is escaped and cannot inject HTML into the page.

### Completion criteria

Layer 2 is complete only when all acceptance tests pass, existing tests remain green, migrations are verified against a copy of an existing database, and manual two-browser testing confirms immediate revocation and correct presence behavior.

## 10. Implementation sequence

1. **Schema migration:** Add session ID and activity/device metadata, indexes, and migration tests.
2. **Session service:** Centralize session creation, resolution, listing, revocation, and rotation.
3. **Hub refactor:** Bind sockets to exact session IDs; add per-session and per-user kick operations.
4. **WebSocket enforcement:** Revalidate pings, sends, and idle sockets; harden reconnect handling.
5. **Lifecycle integration:** Wire logout, password change, admin reset, account deactivation, and deletion through the session service.
6. **Session API:** Implement owner-scoped list and revoke endpoints with reauthentication for bulk revoke.
7. **Account UI:** Add Active Sessions and sign-out controls.
8. **Verification:** Run existing and new automated tests, migration tests, and two-browser manual checks.
9. **Documentation:** Update README with session metadata, session lifetime, revocation behavior, privacy, and deployment worker assumptions.

## 11. Out of scope for Layer 2

- Changing password hashing or the existing Argon2 parameters.
- Changing the 14-day session lifetime.
- Reworking login brute-force protection.
- Adding Redis or a distributed event bus unless multi-worker deployment is required now.
- End-to-end encryption.
- Broad audit-log functionality beyond any minimal event needed to test session revocation.
- CSRF/Host-header work assigned to a separate security layer.

## 12. Expected result

After implementation, every active browser/device session will be individually identifiable to its owner and revocable. A revoked session will lose HTTP and WebSocket access; its live connection will close, it will stop receiving private events, and it will no longer contribute to online presence. Password changes and administrator security actions will reliably invalidate the appropriate sessions without unnecessarily signing out unrelated active devices.
