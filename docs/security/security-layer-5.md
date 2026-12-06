# Security Layer 5 — First-Run, Host, Origin and CSRF Protection

**Status:** Implemented  
**Scope:** HTTP Host validation, same-origin request checks, session-bound CSRF protection, first-run administrator bootstrap protection, and WebSocket origin checks.

## 1. Security objectives

Security Layer 5 adds protections at the application boundary. The controls are automatic for normal users and are enforced by the backend, not by frontend visibility or client-side conventions.

The implementation:

- rejects HTTP and WebSocket requests with an unapproved or malformed `Host` header;
- validates `Origin` or, when `Origin` is absent, `Referer` on unsafe HTTP requests;
- requires authenticated browser writes to present a per-session CSRF cookie and matching request header;
- requires same-origin `Origin` on WebSocket handshakes and verifies the session's CSRF cookie;
- protects the API first-administrator setup endpoint with a one-time installation state and an optional high-entropy operator token;
- keeps the terminal first-run setup in `run.py` as the default installation flow;
- preserves pre-Layer-5 sessions through an additive migration and one-time CSRF bootstrap.

No additional runtime dependency or external security service is required.

## 2. Request validation order

### HTTP requests

1. `AllowedHostMiddleware` validates the request's single `Host` header before routing. Invalid, duplicate, malformed, or unapproved hosts receive HTTP 400. It does not trust `X-Forwarded-Host`.
2. The request security middleware examines unsafe methods (`POST`, `PUT`, `PATCH`, and `DELETE`).
3. If `Origin` is present, exactly one valid origin must match the effective request scheme, hostname, and port. `Origin: null`, duplicate values, malformed values, foreign origins, and scheme/port mismatches are rejected.
4. If `Origin` is absent, a single same-origin `Referer` is accepted. Unauthenticated unsafe requests without either header are rejected.
5. If a valid authenticated session cookie is present, the request must also present the session's CSRF value in both the `oc_csrf` cookie and `X-Xaciona-CSRF` header. The cookie and header must match each other, and the SHA-256 digest must match that session row's stored verifier. Comparisons use constant-time comparison.
6. Existing administrator 2FA enforcement and persistent rate-limit controls continue to run.
7. FastAPI dependencies and route handlers apply their existing authentication, authorization, and step-up checks.

Safe methods (`GET`, `HEAD`, and `OPTIONS`) do not require a CSRF header. State-changing behavior must not be implemented through safe methods.

For non-browser authenticated API clients, a valid session cookie plus the matching CSRF cookie/header pair is accepted even when `Origin` and `Referer` are omitted. Browser requests should send `Origin` automatically. Unauthenticated state-changing requests must supply a same-origin `Origin` or `Referer`.

### WebSocket requests

The `/ws` handshake must:

- use an approved `Host`;
- include exactly one valid, same-origin `Origin` header;
- present a valid `oc_session` cookie;
- present an `oc_csrf` cookie whose digest matches the authenticated session's stored CSRF verifier;
- pass existing session, account-active, and mandatory administrator-2FA checks.

The WebSocket's origin and CSRF checks are in addition to the existing session revocation and periodic session revalidation behavior from Security Layer 2.

## 3. Host allowlist configuration

The application reads `XACIONA_ALLOWED_HOSTS` when the ASGI application is constructed.

Default entries:

```text
localhost,127.0.0.1,::1,xaciona.local
```

The standard `run.py` launcher detects the LAN IP address and adds it to the allowlist before Uvicorn imports `app.main`. This supports the standard local hostname and LAN-IP connection paths without asking users to edit configuration.

For a custom domain or a direct ASGI deployment, configure the exact hostnames/IP addresses that users will put in the browser address bar. Entries are comma-separated hostnames or IP addresses, without schemes or ports:

```text
XACIONA_ALLOWED_HOSTS=localhost,127.0.0.1,::1,xaciona.local,chat.company.example
```

A narrowly scoped wildcard subdomain such as `*.company.example` is supported. A global `*` wildcard is rejected. Do not add domains that are not controlled by the deployment. Hostname validation is performed against the `Host` header; forwarded host headers are not used to expand the allowlist.

If a custom host is missing, requests receive HTTP 400 with `Invalid host header`. Add the correct hostname to `XACIONA_ALLOWED_HOSTS` and restart XACIONA. The default launcher continues to print the local, LAN, `.local`, and readiness URLs.

## 4. CSRF token lifecycle

### Cookie model

| Cookie/header | Purpose | Browser access |
|---|---|---|
| `oc_session` | Authentication session token | HttpOnly; not readable by JavaScript |
| `oc_csrf` | Random synchronizer token bound to one session | Readable by same-origin JavaScript; SameSite Strict; Secure on HTTPS |
| `X-Xaciona-CSRF` | Request header carrying the same value as `oc_csrf` | Set automatically by the frontend API helper for unsafe API requests |

The CSRF value is not an authentication credential and cannot authenticate a user by itself. The session cookie remains HttpOnly. The database stores only the SHA-256 hash of the CSRF token in `sessions.csrf_token_hash`; raw CSRF values are not persisted in the database or security audit logs.

Tokens are generated from cryptographically secure randomness. Each login/session creation gets its own CSRF token. Password changes and session rotations replace both the session token and CSRF token. Logout, session revocation, deactivation, and account deletion clear the current browser's CSRF cookie where the response is available; the database session row is authoritative for subsequent requests.

### Legacy session migration

The `sessions.csrf_token_hash` column is added with a non-destructive migration. Existing session token hashes, identifiers, and expiry values are retained. A pre-Layer-5 session with a NULL CSRF verifier can initialize one verifier through authenticated `GET /api/me/security/csrf`.

Initialization is atomic. If another tab initializes the same session first, a tab without the new cookie receives HTTP 409 and must refresh/retry. Once a verifier exists, a missing or mismatched CSRF cookie does not silently rotate it; the user must sign in again if the cookie has been lost or corrupted.

### Frontend behavior

`app-foundation.js` reads the `oc_csrf` cookie and attaches `X-Xaciona-CSRF` to same-origin unsafe `/api/` requests. `startApp()` initializes/verifies the CSRF session before it starts ordinary authenticated application activity. Users do not need to copy or manage CSRF values manually.

## 5. First-run administrator bootstrap

### Default installation path

The supported default remains:

```text
python run.py
```

On a fresh database, the launcher prompts for the first administrator in the server terminal and writes `bootstrap_completed=1` to `security_state`. Normal deployments do not need to set `XACIONA_SETUP_TOKEN`.

### Optional API bootstrap path

`POST /api/setup` is disabled unless an operator explicitly sets `XACIONA_SETUP_TOKEN` to a random secret containing at least 32 bytes. A short value causes a fail-closed HTTP 503 configuration error. The request must also include the `X-Xaciona-Setup-Token` header. The comparison is constant-time.

By default, API bootstrap is restricted to loopback clients. Remote API bootstrap requires an additional explicit setting:

```text
XACIONA_SETUP_ALLOW_REMOTE=true
```

Remote access should be enabled only temporarily on a trusted management network, with a unique high-entropy setup token delivered through a secure operator channel. Disable remote access and remove the setup token after the first administrator is created. The normal browser UI does not expose or store this operator secret.

For an operator-managed API bootstrap, send a same-origin `Origin` header as well as the setup token. For the default HTTPS launcher, the request must target an allowed local host, for example `https://localhost:8484`, and include `Origin: https://localhost:8484`. Use a trusted TLS certificate for remote management. Do not put the setup token in frontend JavaScript, a committed file, or a public issue.

Successful setup atomically creates the administrator and `General` group, stores `bootstrap_completed=1`, and creates a session with a CSRF verifier. The marker is one-way: once set, deleting all user rows does not reopen first-run setup. Existing installations containing any account are marked complete during database initialization or setup-status evaluation.

`GET /api/setup-status` reports only whether setup is required and remains available during mandatory administrator 2FA enrollment so the initial setup state can be checked.

## 6. Reverse proxies and HTTPS

For direct deployments, the standard launcher configures Uvicorn's trusted forwarded-header peers narrowly and the scheme is taken from the direct connection. Behind a reverse proxy:

- set `XACIONA_TRUSTED_PROXY_CIDRS` to the exact proxy IPs/CIDRs you operate;
- make the proxy overwrite, not blindly append or pass through, forwarded client-address and scheme headers;
- preserve the original `Host` header so it matches `XACIONA_ALLOWED_HOSTS`;
- configure TLS at the proxy and ensure Uvicorn trusts forwarded scheme information only from the configured proxy peers;
- use the public HTTPS hostname in the browser so session and CSRF cookies receive the Secure attribute.

Do not set trusted proxy CIDRs to `0.0.0.0/0`, `::/0`, or other broad networks. Do not rely on an untrusted client-supplied `X-Forwarded-Host` value. Incorrect proxy scheme configuration can cause cookie Secure behavior and same-origin comparisons to fail; verify the deployment's forwarded scheme and Host handling before exposing it to users.

## 7. Files changed and added

### Added

- `app/request_security.py` — host parsing/allowlisting, origin validation, CSRF token helpers, and first-run token policy.
- `app/routes/security.py` — authenticated CSRF session bootstrap endpoint.
- `tests/test_08_host_csrf.py` — host, origin, CSRF lifecycle, rotation, and WebSocket regression tests.
- `tests/test_09_first_run_setup.py` — API bootstrap secret, one-way state, and loopback policy tests.
- `docs/security/security-layer-5.md` — this implementation and operations reference.

### Modified

- `app/main.py` — registers Host middleware, CSRF constants, security router, and 2FA enrollment allowlist status endpoint.
- `app/middleware.py` — same-origin checks and session-bound CSRF enforcement.
- `app/db.py` — additive session CSRF-hash migration and one-way installation-state table.
- `app/auth_context.py` — includes the CSRF verifier hash in internal session context.
- `app/security_factors.py` — creates and rotates CSRF tokens with sessions.
- `app/routes/auth.py` — protected first-run setup and cleanup of both auth/security cookies.
- `app/routes/account_lifecycle.py` — rotates CSRF on password change and clears it on account deactivation/deletion.
- `app/routes/account_sessions.py` — clears the CSRF cookie when the current session is revoked.
- `app/routes/websocket.py` — validates allowed Host, same-origin Origin, session, and CSRF cookie.
- `app/static/app-foundation.js` and `app/static/app-shell.js` — automatically initialize and send CSRF headers.
- `app/static/index.html` — updates asset cache versions.
- `run.py` — adds detected LAN IP to the Host allowlist before importing the ASGI app and preserves narrow trusted-proxy configuration.
- `README.md`, `SECURITY.md`, and `tests/conftest.py` — deployment, security, and regression-test documentation/configuration.

## 8. Verification

The Layer 5 regression suite covers:

- accepted and rejected Host values, duplicate Host headers, and static/API Host enforcement;
- foreign, null, missing, and same-origin Origin/Referer behavior;
- session-cookie/CSRF-cookie/header matching and rejection of missing or mismatched tokens;
- authenticated non-browser requests using the explicit synchronizer token pair;
- one-time bootstrap of a legacy session's CSRF verifier;
- CSRF rotation after password changes;
- WebSocket Host, Origin, session and CSRF requirements;
- setup-token absence, invalid token, successful setup, closed repeat setup, and one-way bootstrap state;
- minimum setup-token length and loopback-only remote setup policy.

Run the test suite from the repository root:

```sh
python -m py_compile run.py app/*.py app/routes/*.py tests/*.py
pytest -q
```

Check frontend syntax with Node.js:

```sh
for f in app/static/*.js; do node --check "$f" || exit 1; done
```

## 9. Operational limitations

- Host allowlisting is configured when the application is constructed; restart XACIONA after changing `XACIONA_ALLOWED_HOSTS`.
- The standard launcher automatically adds its detected LAN IP. Direct ASGI/containers must configure required hosts explicitly.
- The optional API bootstrap path is intended for controlled operator automation, not an ordinary public registration page.
- CSRF protections do not replace authentication, authorization, HTTPS, rate limiting, or secure host/network configuration. CSRF also does not mitigate cross-site scripting (XSS); continue escaping untrusted content and keep the Content Security Policy restrictive.
- This layer does not provide a WAF or DDoS protection. Public deployments still require suitable reverse-proxy, firewall, and upstream controls.
- Keep the server, TLS keys, database, and backup locations protected. XACIONA remains server-readable and is not an end-to-end encrypted messenger.
