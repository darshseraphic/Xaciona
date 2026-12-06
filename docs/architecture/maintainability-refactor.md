# XACIONA Maintainability and Security Refactor

## Scope

This refactor addresses the maintainability and security findings reported against the XACIONA codebase. It changes code organization and removes repeated implementation patterns without intentionally changing user-facing application behavior.

## Backend structure

`app/main.py` is now a FastAPI composition root rather than a monolithic endpoint module. HTTP handlers are grouped under `app/routes/` by domain. Reusable account context, privacy, chat, rate-limit, security-factor, server-monitoring, and lifecycle behavior lives in focused modules under `app/`.

The extracted route modules are:

- `auth.py`
- `account_sessions.py`
- `account_profile.py`
- `account_lifecycle.py`
- `admin_accounts.py`
- `admin_join_requests.py`
- `admin_server.py`
- `groups.py`
- `messages.py`
- `uploads.py`
- `websocket.py`

The composition root retains selected imports as compatibility exports used by router modules. New endpoint implementations should be added to the relevant router, not back into `main.py`.

## Repeated logic consolidated

- `app/hub.py` now uses one shared disconnect routine for per-session and per-user WebSocket revocation.
- `app/rate_limit_helpers.py` uses one parameterized account-failure policy builder for related TOTP and reauthentication rules.
- `app/sql.py` centralizes safe dynamic row updates behind explicit table/column allowlists. All data values remain parameter-bound.
- Existing shared authentication, chat serialization, privacy, recovery-code and step-up helpers are kept in service modules and reused by route modules.

The reported 64 similar-code findings were similarity alerts, not 64 duplicated function declarations. An AST check of the application found no repeated top-level Python function definitions after extraction. Similarity heuristics may still flag structurally comparable route handlers; those are intentionally separate because they enforce different authorization, resource and response contracts. The repeated primitives were consolidated without forcing unrelated endpoints into one generic handler.

## Security hardening

- Removed the fixed dummy Argon2 placeholder and generate a random dummy hash at process start. This preserves the expensive verification path for unknown usernames without shipping a reusable literal placeholder credential.
- Replaced migration-time dynamic `ALTER TABLE` f-strings with static SQL statements selected from code-owned migration definitions.
- Replaced variable-length `IN (...)` SQL construction with bound parameters and `executemany` operations.
- Added `app/sql.py` for allowlisted SQL identifiers and bound values in dynamic updates.
- Added regression checks for SQL injection payloads, unsafe SQL construction, the dummy password-hash path, and WebSocket session-scoped disconnect behavior.

The source scan found no hardcoded credential assignments matching common secret variable names and no f-string arguments passed directly to SQLite `execute`, `executemany`, or `executescript`. This is a targeted static check, not a substitute for a full security audit or dependency scan.

## Frontend structure

The former monolithic `app/static/app.js` is split into ordered classic scripts:

1. `app-foundation.js`
2. `app-dialogs.js`
3. `app-auth.js`
4. `app-shell.js`
5. `app-server-settings.js`
6. `app-user-settings.js`
7. `app-conversation.js`
8. `app-message-rendering.js`
9. `app-message-actions.js`
10. `app-members.js`
11. `app-uploads.js`
12. `app-live.js`
13. `app-admin-dialogs.js`

They remain classic scripts (not ES modules) because the existing client is intentionally built around shared global lexical state. Keep the order in `app/static/index.html`; do not add `async` or reorder the scripts without converting the application to an explicit module system.

The monolithic CSS was split into base, theme, settings, security and panel stylesheets. `index.html` links them directly in cascade order so the browser fetches them in parallel; `style.css` remains a compatibility entry point for older references.

## Test organization

The prior concentrated API test module has been split into focused suites:

- `test_01_accounts.py`
- `test_02_messaging.py`
- `test_03_server_uploads.py`
- `test_04_sessions.py`
- `test_05_rate_limits.py`
- `test_06_admin_2fa.py`
- `test_07_security_hygiene.py`

Shared fixtures and helpers are in `conftest.py` and `helpers.py`. The hygiene suite checks safe SQL binding, absence of f-string SQL execution, module line-count limits, and WebSocket session isolation.

## Validation

Run from the project root:

```bash
python -m py_compile app/*.py app/routes/*.py tools/*.py
node --check app/static/app-foundation.js
node --check app/static/app-dialogs.js
node --check app/static/app-auth.js
node --check app/static/app-shell.js
node --check app/static/app-server-settings.js
node --check app/static/app-user-settings.js
node --check app/static/app-conversation.js
node --check app/static/app-message-rendering.js
node --check app/static/app-message-actions.js
node --check app/static/app-members.js
node --check app/static/app-uploads.js
node --check app/static/app-live.js
node --check app/static/app-admin-dialogs.js
PYTHONPATH=. pytest -q
```

At the time of this refactor, the full suite passes with 68 tests. A passing suite validates the covered regression cases. It does not imply that every possible duplicated code block identified by a third-party similarity scanner is eliminated, nor does it replace manual review, dependency scanning, or penetration testing.


## Frontend loading optimization

The active HTML shell now references the five split CSS files as direct stylesheet links in their original cascade order. This removes the nested `@import` discovery round-trip and allows concurrent stylesheet downloads. The theme initializer runs after the stylesheet requests have started. Application scripts use `defer`, so the browser fetches them in parallel and executes them in document order, preserving the global dependency chain. Versioned static assets receive an immutable one-year cache policy; update the `v=` query string whenever a shipped asset changes.
