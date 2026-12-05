# XACIONA Security Layer 2

## WebSocket session revocation and account session management

**Implementation status:** Implemented in this project revision  
**Primary UI location:** Settings → Account → Active Sessions  
**Priority:** Critical

## Product placement

Active browser/device sessions belong in **Account**, because they are credentials and access paths owned by the signed-in user. The user can inspect their own sessions, sign out one device, or sign out every other device.

The **Server** section remains focused on infrastructure administration: storage capacity, host performance, traffic, and server-wide operational status. It should not display a user's personal session inventory in this layer. Existing administrator actions in Admin Management—password reset and account deactivation—already revoke all sessions belonging to the affected user. A broader administrator-facing security console can be considered separately if a deployment later requires central session oversight or audit workflows.

## Security model

The database `sessions` row is authoritative for both HTTP authentication and WebSocket access. A browser's cookie contains a random authentication token; only its SHA-256 hash is stored in SQLite. The session-management identifier (`session_id`) is a separate opaque identifier and is not accepted as an authentication credential.

The `sessions` table now includes:

| Column | Purpose |
|---|---|
| `token_hash` | SHA-256 hash of the HttpOnly cookie token; never returned by APIs. |
| `user_id` | Account owner. |
| `created_at` | Session creation timestamp. |
| `expires_at` | Server-enforced expiry timestamp. |
| `session_id` | Random opaque identifier used by the owner-scoped management API. |
| `last_seen_at` | Last authenticated activity, updated no more frequently than every 45 seconds. |
| `user_agent` | Sanitized and truncated user-agent value captured at sign-in. |
| `ip_address` | Direct peer IP captured at sign-in; forwarded headers are not trusted by default. |

The database migration is forward-only. It adds the metadata columns and generates session IDs for legacy rows while preserving their existing token hashes, owners, creation times, and expiry times.

## Account interface

The Active Sessions panel is located under **Settings → Account**. It displays:

- A readable browser/operating-system label derived from the user-agent string.
- The source IP address captured at sign-in, or an unavailable indicator.
- Session creation time.
- Last authenticated activity.
- Expiry time.
- A Current device badge for the session used by the current request.
- An individual Sign out action for other sessions.
- A Sign out all other devices action.

The panel uses responsive cards on narrow screens. A manual Refresh action reloads the inventory. It does not expose raw user-agent strings, cookie values, token hashes, or other users' session information.

### Privacy notes

- IP addresses are shown only to the account owner who owns the session list.
- The source address is captured from the direct network peer. When a reverse proxy is used, this may be the proxy address. `X-Forwarded-For` is intentionally not trusted unless a deployment explicitly configures trusted proxies.
- Device labels are best-effort labels derived from a client-supplied user-agent. They are informational and not proof of device identity.
- Session-list and session-revocation responses use `Cache-Control: no-store`.

## API

| Method and route | Behavior |
|---|---|
| `GET /api/me/sessions` | Returns the current account's unexpired sessions, with an `is_current` flag. |
| `DELETE /api/me/sessions/{session_id}` | Revokes one session owned by the current account. A foreign or unknown ID returns the same non-revealing 404 response. Revoking the current session also clears its cookie. |
| `POST /api/me/sessions/revoke-others` | Requires the current password and, when TOTP is enabled, a fresh non-replayed six-digit authenticator code. Revokes all other sessions while preserving the current session. |

The server never accepts a session ID as a login credential. Each API operation verifies the session owner against the authenticated account.

## WebSocket lifecycle

`app/hub.py` indexes every WebSocket by both account ID and session ID. This allows the application to close one device's connections without affecting the user's other devices.

On connection:

1. The cookie is resolved against an unexpired database session and an active account.
2. The WebSocket is accepted and registered against the resolved `user_id` and `session_id`.
3. The server revalidates the session after registration to close the registration/revocation race.

During the connection:

- Every inbound event is preceded by a session lookup.
- Message sends perform an additional exact check of `session_id`, `token_hash`, `user_id`, and expiry immediately before the database write.
- Heartbeat pings receive a pong only while the session is valid.
- A server-side receive timeout revalidates idle sockets every 20 seconds, including when a mobile browser suspends its own JavaScript timers.
- Missing, expired, inactive, or rotated sessions are closed with a policy close code.
- Every socket is removed from both Hub indexes when it ends.

Online presence is based on all live sockets for an account. Revoking one session leaves the user online while another valid session remains connected.

## Session lifecycle actions

| Event | Database behavior | Live connection behavior |
|---|---|---|
| Normal logout | Delete current session row. | Immediately close sockets bound to that session. |
| Sign out one remote device | Delete only the selected owned session. | Close only sockets bound to that session. |
| Sign out all other devices | Delete all rows except the current session. | Close every revoked session; preserve current sockets. |
| Password change | Replace current token hash, renew the current session expiry for the normal 14-day period, delete all other sessions, and remove outstanding login challenges. | Close remote sessions immediately; close all sockets using the old current token after the rotated cookie response is sent. |
| Administrator password reset | Delete all sessions for the target account. | Close every socket for that account. |
| Account deactivation | Delete all sessions for the account. | Close every socket for that account. |
| Account deletion | Delete all sessions for the account. | Close every socket for that account. |
| Expiry | Expired rows are cleaned at startup and during the hourly cleanup cycle. | New connections are rejected; live sockets are closed on the next inbound event or server-side revalidation, bounded by the 20-second revalidation interval. |

## Deployment assumptions and limits

- The supported XACIONA launcher starts one Uvicorn application process. In that deployment, Hub revocation is immediate within the process.
- The Hub indexes are process-local. If operators deliberately run multiple worker processes against the same database, workers that did not receive the in-process kick will detect the removed/expired session on their next database revalidation (up to approximately 20 seconds). Immediate cross-worker notification would require a shared event bus and is not claimed by this implementation.
- Multiple machines sharing the SQLite database are not a supported high-availability topology.
- The unchanged session lifetime is 14 days. This layer does not add idle expiry or change Argon2 settings.

## Automated verification

`tests/test_04_sessions.py` covers:

- Forward migration of legacy session rows without changing valid token hashes or expiry.
- Owner-scoped session listing and non-revealing cross-account revocation behavior.
- Individual remote-session revocation and preservation of the current device.
- Bulk revocation with password confirmation and TOTP enforcement/replay rejection.
- Password-change session token rotation and remote-session invalidation.
- Immediate WebSocket closure on logout and session-level isolation across multiple devices.
- WebSocket rejection of expired sessions, including idle sockets that receive no client heartbeat.
- Periodic expired-session cleanup.

Run the complete test suite from the project root:

```bash
python -m py_compile app/*.py app/routes/*.py tools/*.py
for file in app/static/app-*.js; do node --check "$file"; done
PYTHONPATH=. pytest -q
```
