# XACIONA — Codex Project Context and Handoff

> **Last updated:** 2026-12-15 (Asia/Kolkata)
> **Current workstream:** PostgreSQL data migration (PG-4).
> **Current position:** PG-3.1 through PG-3.9.12 are complete. PG-4.1 passed on the user's Windows host against `xaciona_pg42_test`. PG-4.2 user migration apply and verify-only both passed: 3 users imported and reconciled; SQLite remained read-only. A combined PG-4.3–PG-4.6 migration/orchestration implementation is now present in the working tree and has passed its local synthetic tests; **next: run one combined dry-run, review its five-table inventory, then apply all remaining PG-4 account-state tables in one PostgreSQL transaction and complete the PG-4.6 application-role runtime probe.**
> **Critical scope rule:** Continue backend-only work. Keep the frontend intact; do not modify `app/static/`, HTML, CSS, browser JavaScript, templates, or frontend behavior unless explicitly requested.
> **Production cutover rule:** PostgreSQL is being validated in a separate test database. Do not switch normal XACIONA production/application traffic from SQLite to PostgreSQL until the PG-10 cutover gates are formally met.

This document is the persistent handoff for future Codex/ChatGPT sessions. Read it before changing code. It captures the project architecture, authoritative roadmap, host/test environment, completed work, acceptance evidence, known issues, safety boundaries, and the next concrete tasks.

**Evidence boundary:** PG-3.9.12 completion is user-confirmed. The user supplied successful host output for PG-4.1 (report `PG41-preflight-20261215-172809-711-82a5b672.json`) and PG-4.2 apply/verify-only (reports `PG42-users-20261215-173459-258-9633d6fd.json` and `PG42-users-20261215-173522-814-bff90422.json`). These reports remain in the user's local `%LOCALAPPDATA%` evidence directories and are not committed. The production `officechat.db`, `totp.key`, and DPAPI credentials are not included in the source bundle. PG-4.3–PG-4.6 code is not yet host-accepted; local synthetic tests do not replace execution on the user's Windows/PostgreSQL installation. This file contains no credentials or secret values.

---

## 0. Current status at a glance

| Area | Status | Notes |
|---|---|---|
| PG-3.1 to PG-3.8 | **Complete** | Driver, backend, schema, migrations, SQL compatibility, pooling, least-privilege roles, and application integration were implemented and accepted. |
| PG-3.9.1 to PG-3.9.11 | **Complete** | Live runtime acceptance passed against the isolated PostgreSQL test database. |
| PG-3.9.12 — Regression | **Complete (user-confirmed)** | Full regression was completed in the prior conversation; retain its host-generated acceptance evidence locally. |
| PG-3 | **Complete** | PostgreSQL backend/schema/runtime/regression milestone is closed. SQLite remains production/source-of-truth. |
| PG-4.1 — Read-only account preflight | **Host accepted** | User ran against the actual SQLite source and `xaciona_pg42_test`; overall and source statuses were `passed`. Report `PG41-preflight-20261215-172809-711-82a5b672.json`. |
| PG-4.2 — User/authentication credential migration | **Host accepted** | User supplied successful apply and verify-only reports. Three users migrated and reconciled; user IDs/records and bootstrap marker match; identity sequence reset; SQLite unchanged. Reports `PG42-users-20261215-173459-258-9633d6fd.json` and `PG42-users-20261215-173522-814-bff90422.json`. |
| PG-4.2 Redis ephemeral authentication | **Implemented; Redis host acceptance pending** | Optional secondary login/TOTP rate guard, brute-force cooldown, temporary OTP attempt counter and challenge metadata cache. PostgreSQL remains authoritative. |
| PG-4.3 to PG-4.6 | **Combined implementation ready; host acceptance pending** | One combined dry-run/apply/verify-only pipeline migrates join requests, settings/privacy, unexpired sessions/challenges, reconciles all data and runs an actual application-role session resolver probe. All imported tables are written atomically in one PostgreSQL transaction. |
| Frontend | **Frozen for this workstream** | Keep frontend source and behavior unchanged. |
| Production database cutover | **Not approved** | SQLite remains the production/source-of-truth database until PG-10. |

### Immediate next steps

1. Use the already accepted PG-4.1 report and PG-4.2 verify-only report shown above; rerun either prerequisite only if it is older than 24 hours, the source changes, or the target is changed.
2. Run the single combined `PG4-Run-AccountStateMigration.ps1` without `-Apply`. Review all five source table counts, especially expired-session/login-challenge exclusions, and confirm `ready_for_apply`.
3. Only after reviewing the combined dry-run, run the same command with `-Apply`. PG-4.3 through PG-4.5 inserts are one PostgreSQL transaction; if the transaction rolls back, no partial account-state batch is accepted.
4. The combined wrapper then runs PG-4.6 using `xaciona_app`: actual `auth_context_from_token` resolution for a synthetic valid session, rejection of expired and revoked sessions, application-role account reads, and cleanup verification. Retain both sanitized reports locally.
5. Run the combined command with `-VerifyOnly` and the original combined apply report after a successful apply to independently reconcile persisted rows against the original import snapshot. Do not rerun `-Apply`.
6. Redis remains optional and non-authoritative; this migration does not use Redis. Keep profile/API caching deferred to PG-8. Keep SQLite selected for normal production traffic; PG-4 does not authorize production cutover.

---

## 1. Project purpose and architecture

XACIONA is a FastAPI messaging and collaboration application. It includes account/authentication, groups and direct conversations, messages, reactions, polls, uploads/attachments, sessions, administrator operations, security controls, audit logging, and a browser UI.

The backend is Python. FastAPI composition and route registration are in `app/main.py`; domain routes are under `app/routes/`. The browser UI is served from `app/static/` and related templates/assets. **The current PostgreSQL data-migration work is backend-only; frontend files must remain untouched.**

### 1.1 Startup and request lifecycle

- `run.py` — command-line/server launcher and initial setup flow.
- `start.bat` — Windows entry point; its bootstrap path has PostgreSQL cutover guards. `start.bat --sqlite-only` explicitly chooses SQLite.
- `start.sh` — non-Windows launcher.
- `scripts/bootstrap/windows/bootstrap-xaciona.ps1` — Windows bootstrap/preparation workflow. Its PostgreSQL guard must not be removed merely because the isolated PG-3 runtime tests pass; production cutover is still reserved for PG-10.
- `app/main.py` — creates FastAPI, mounts static assets, imports/registers API routers, and composes application services.
- `app/lifecycle.py` — FastAPI lifespan: initializes DB/health, audit key and chain, rate-limit key, background maintenance/semaphores; on shutdown cancels maintenance, closes hub connections, resets resources, and closes the selected database backend/pool.
- `app/hub.py` — WebSocket connection/session hub.

### 1.2 Relevant backend modules

| Path | Responsibility |
|---|---|
| `app/db.py` | Stable database facade (`db()`, initialization, health/status, close). Keep this interface stable. |
| `app/chat_services.py` | Shared messaging/conversation services. |
| `app/auth_context.py` | Authenticated user/session resolution. |
| `app/security.py` | Password/token hashing and verification helpers. |
| `app/security_factors.py` | TOTP, recovery codes, action-scoped verification grants. |
| `app/request_security.py` | Host/origin/CSRF and first-run setup security. |
| `app/middleware.py` | Request/security middleware. |
| `app/rate_limit.py`, `app/rate_limit_helpers.py` | Persistent rate limiting and brute-force protection. |
| `app/audit.py` | Structured audit writer, HMAC chain/checkpoints, integrity and retention. |
| `app/file_policy.py` | File-name/extension policy and restricted-file preapproval. |
| `app/server_monitor.py` | Server/admin monitoring and storage metrics. |
| `app/sql.py` | Shared SQL update helpers. |
| `app/routes/account_sessions.py` | Session listing, logout, and revocation. |
| `app/routes/messages.py`, `groups.py`, `polls.py` | Messaging, groups, membership, polls and voting. |
| `app/routes/uploads.py`, `file_approvals.py` | Uploads, file access and restricted-file approvals. |
| `app/routes/security.py`, `auth.py`, `audit.py` | Authentication/security/audit APIs. |
| `app/routes/websocket.py` | WebSocket authentication and message handling. |

### 1.3 Database package

`app/database/` owns backend selection, settings, contracts, normalized errors, and backend-specific implementations.

| Path | Responsibility |
|---|---|
| `app/database/config.py` | `load_database_settings()`; reads `XACIONA_DB_*` and `DATABASE_*` aliases. Default backend remains SQLite. |
| `app/database/contracts.py` | Shared row/cursor/connection/transaction/backend contracts. |
| `app/database/errors.py` | Backend-neutral DB exceptions and driver error normalization. |
| `app/database/manager.py` | Selects/caches SQLite or PostgreSQL backend. |
| `app/database/backends/sqlite.py` | SQLite adapter, transaction behavior, WAL/foreign keys. |
| `app/database/backends/sqlite_schema.py`, `sqlite_migrations.py` | SQLite schema and forward migrations. |
| `app/database/backends/postgresql.py` | Psycopg 3 adapter, cursor/row wrappers, connection pool, PostgreSQL backend. |
| `app/database/backends/postgresql_schema.sql`, `postgresql_schema.py` | PostgreSQL DDL and schema validator. |
| `app/database/backends/postgresql_migrations.py` | Versioned, checksummed, migrator-only PG migration runner. |
| `app/database/backends/postgresql_sql.py` | Reviewed SQLite-to-PostgreSQL SQL compatibility adapter. |
| `app/database/backends/postgresql_runtime_check.py` | Live schema/transaction compatibility smoke-check CLI. |

### 1.4 Database access rule

Application routes/services must use the stable facade:

```python
from app.db import db

with db() as connection:
    row = connection.execute(
        "SELECT ... WHERE id=?", (record_id,)
    ).fetchone()
```

Do not add direct `sqlite3.connect()`, PRAGMA calls, or raw Psycopg usage in route/service code. Backend-specific behavior belongs under `app/database/backends/`. Keep SQL compatible with the common cursor/connection contracts.

### 1.5 Configuration and active backend boundary

- `app/database/config.py` defaults to SQLite (`_DEFAULT_BACKEND = "sqlite"`).
- XACIONA-prefixed variables take precedence over standard aliases. Relevant settings: `XACIONA_DB_BACKEND`, `XACIONA_DB_HOST`, `XACIONA_DB_PORT`, `XACIONA_DB_NAME`, `XACIONA_DB_USER`, `XACIONA_DB_PASSWORD`, `XACIONA_DB_POOL_MIN`, `XACIONA_DB_POOL_MAX`, `XACIONA_DB_POOL_TIMEOUT`, `XACIONA_DB_SSL_MODE`.
- Data directory resolution: `XACIONACHAT_DATA`, then `XACIONA_DATA`, then legacy `OFFICECHAT_DATA`.
- SQLite DB file is `<DATA_DIR>/officechat.db`.
- **Do not change the SQLite default or remove bootstrap/cutover guards during PG-3.** The test harness explicitly overrides process environment for the isolated PG-3.9 test database and restores it afterward.

---

## 2. PostgreSQL host, roles, and isolated PG-3.9 test environment

The following values describe the user's Windows test host and are not application secrets.

| Setting | Value |
|---|---|
| Project directory | `C:\Users\Darshvici\StudioProjects\Xaciona` |
| Shell | Windows PowerShell 5.1 |
| Python | 3.14.11 in project `.venv` |
| Psycopg | 3.3.10 |
| psycopg_pool | 3.3.4 |
| PostgreSQL | 18.7 (Windows service-managed installation) |
| Windows service | `postgresql-x64-18` |
| PostgreSQL install | `C:\Program Files\PostgreSQL\18` |
| PostgreSQL data dir | `C:\Program Files\PostgreSQL\18\data` |
| Endpoint | `127.0.0.1:5432` |
| Isolated PG-3.9 DB | `xaciona_pg39_test` |
| Schema | `xaciona` |
| Runtime role | `xaciona_app` |
| Migrator role | `xaciona_migrator` |
| Object owner role | `xaciona_owner` |
| PG-3.9 test data dir | `C:\Users\Darshvici\AppData\Local\XACIONA\PG39-TestData` |
| Acceptance pool | min 2, max 4, timeout 3 seconds |

### 2.1 Live test database facts verified by the user

- `xaciona_pg39_test` connects successfully as `xaciona_app`.
- Schema `xaciona` contains 34 base/application tables (33 application tables plus migration ledger).
- Migration ledger relation `xaciona.xaciona_schema_migrations` exists. Runtime `xaciona_app` cannot SELECT it.
- `xaciona_app` has schema USAGE but not schema CREATE.
- The earlier read-only inventory found one test administrator account.
- `security_state` has columns `key`, `value`, `updated_at`; `server_settings` has `key`, `value`, `updated_at`, `updated_by_user_id`.
- Test `audit.key` and `rate_limit.key` each exist and are 32 bytes.
- Test admin DPAPI file is `%LOCALAPPDATA%\XACIONA\PG39-TestData\pg39-admin-credential.json`. It contains DPAPI-protected password and (after PG-3.9.8) recovery-code data. Never print/decrypt these values in logs or put them in this document.
- PG-3.9 runtime scripts use Windows DPAPI CurrentUser credential loading for the existing `xaciona_app` password.
- The original project SQLite data/security keys and PostgreSQL database `xaciona` must remain untouched during PG-3.9 testing.

### 2.2 PostgreSQL service interruption noted 2026-12-13

The service `postgresql-x64-18` was found stopped. PostgreSQL log showed the previous process interrupted after a successful checkpoint; automatic crash recovery completed successfully after the service was started. `pg_isready -h 127.0.0.1 -p 5432` then reported accepting connections. The precise cause of the unexpected stop was not established. Do not interpret this as proof of corruption; do monitor Windows service events/logs if it recurs. Use the Windows service (`Start-Service`/`Get-Service`) to manage this installation, not a second independent `pg_ctl start` process.

---

## 3. Security Layers 1–10: implementation status

Security implementation and PostgreSQL data migration are separate. A layer may operate on the current backend while its persisted data still requires formal migration/reconciliation in PG-7.

| Layer | Scope | Current status | Evidence / remaining work |
|---|---|---|---|
| 1 | Upload limits, streaming validation, storage quotas | Implemented in code | `app/config.py`, `app/routes/uploads.py`, monitoring helpers, `tests/test_03_server_uploads.py`. Includes size/chunk limits, streamed byte bounds, active upload caps and storage reservations. Malware/content validation remains under Layer 7. |
| 2 | WebSocket session revocation and account session management | Implemented | `docs/security/security-layer-2.md`, `app/routes/account_sessions.py`, `app/routes/websocket.py`, session/auth helpers. |
| 3 | Persistent rate limiting and brute-force protection | Implemented | `docs/security/security-layer-3.md`, `app/rate_limit.py`, `app/rate_limit_helpers.py`. |
| 4 | Mandatory administrator 2FA and sensitive-action verification | Implemented | `docs/security/security-layer-4.md`, `app/security_factors.py`, `app/routes/security.py`. |
| 5 | First-run setup and CSRF/Host protection | Implemented | `docs/security/security-layer-5.md`, `app/request_security.py`, `app/middleware.py`, setup flows. |
| 6 | Security audit logging | Partially implemented; hardening/coverage remains | Initial HMAC audit chain, events and checkpoints operate and have PG runtime acceptance. Exhaustive event coverage, remote/immutable forwarding and operational hardening are not thereby complete. |
| 7 | File validation and malware protection | In progress; Phase 7.2 delivered | Restricted-extension metadata preapproval exists in `app/file_policy.py`, `app/routes/file_approvals.py`, `app/routes/uploads.py`. Content/signature validation, quarantine, malware scanning, archive inspection/expansion limits, secure release/download and broader avatar validation remain. Approval is not a malware verdict. |
| 8 | Database encryption and protected backups | Not complete | DPAPI-protected role/admin credential files and encrypted TOTP material do not equal full DB-at-rest encryption plus tested encrypted backup/restore. |
| 9 | Dependency pinning and automated vulnerability scanning | Not complete | Review requirements/lock files and introduce scanning workflow. |
| 10 | End-to-end encryption | Not implemented; architectural upgrade | XACIONA remains server-readable; do not describe it as E2EE. |

---

## 4. PostgreSQL PG-3.1–PG-3.8 implementation and acceptance

**All PG-3.1 through PG-3.8 subphases are accepted based on the implementation/test evidence and the user's live Windows outputs shared in the project conversation.** This does not approve production cutover.

| Subphase | Scope | Accepted evidence / boundary |
|---|---|---|
| PG-3.1 | PostgreSQL Python driver | Psycopg 3 driver installed and used from the project virtual environment; `psycopg[binary]` dependency constrained to the 3.3 line. |
| PG-3.2 | PostgreSQL backend and contracts | PostgreSQL adapter implements the shared DB contracts. Fake-driver/backend tests were run; cursor-iteration fix was required for audit legacy-digest iteration. The user's focused PostgreSQL/backend suite later reported 154 passed (one Starlette/httpx deprecation warning). |
| PG-3.3 | PostgreSQL schema | Live schema inventory validated: 34 tables including migration ledger and 28 indexes. No application rows were imported in the initial baseline test DB. |
| PG-3.4 | Versioned migration engine | Baseline migration `0001` registered; repeat status was UpToDate/no pending versions. Checksum observed: `641f6278c9d337d666b83055910b2e7ed57280c7789407b831886a274432dfeb`. This is a schema baseline only, not SQLite data migration. |
| PG-3.5 | SQL compatibility | Live smoke checks passed for advisory-lock translation of `BEGIN IMMEDIATE`, transactional temp-table cleanup, qmark parameters and generated IDs/RETURNING, executemany, `INSERT OR IGNORE` conflict behavior, ASCII NOCASE ordering, and rejection of unsafe `INSERT OR REPLACE` semantics. |
| PG-3.6 | Connection pooling | Live acceptance passed with bounded pool (min 2, max 4), max waiting 8, checkout timeout 3 seconds, concurrent reads, multiple backend PIDs, timeout behavior and shutdown. The health-check read transaction now explicitly rolls back before pool return; PG-3.9.11 observed zero `INTRANS` return warnings across three cycles. |
| PG-3.7 | Security and permissions | `xaciona_migrator` authenticated as session user and assumed `xaciona_owner` as current user. `xaciona_app` received CRUD on 33 application tables and USAGE/SELECT on 12 sequences; no TRUNCATE, no ledger SELECT, no schema CREATE, no DB CREATE/TEMP. Default privileges configured. |
| PG-3.8 | Application integration | Live read-only verifier used actual FastAPI app/route wiring against PostgreSQL: DB init/health, HTTP health 200, setup status 200 with `needs_setup=true`, role denied migration-ledger SELECT and schema DDL, poll routes registered. Full startup/lifespan tests were completed later as PG-3.9.1. |

### Important PostgreSQL design constraints

- Database and schema are separate: test DB `xaciona_pg39_test`; schema `xaciona`.
- Roles remain separate: `xaciona_owner` (NOLOGIN), `xaciona_migrator` (login; must explicitly `SET ROLE xaciona_owner`), and `xaciona_app` (runtime login).
- Runtime application role must never own schema objects, create schema objects, read the migration ledger, or run DDL/migrations. PG-4.1 also blocks `xaciona_app` if it holds PostgreSQL role memberships that could enable role assumption.
- PG-3.4 migration `0001` is a baseline registration and does not import SQLite application data.
- PostgreSQL translation for `BEGIN IMMEDIATE` is a transaction-scoped advisory lock; preserve it in sensitive read/modify/write operations.
- `INSERT OR REPLACE` must remain rejected unless an individual call site is converted to an explicit reviewed `ON CONFLICT ... DO UPDATE` with correct conflict key/update semantics.
- Preserve existing row and generated-ID behavior (`RETURNING id`/adapter `.lastrowid` where required).

---

## 5. PG-3.9 runtime acceptance — completed stages and reports

The user explicitly provided live Windows PowerShell output for each group below. The tests use the isolated DB `xaciona_pg39_test` and the `xaciona_app` runtime role. These results are not a production cutover approval and do not imply SQLite data has been migrated.

### 5.1 PG-3.9.1 — Full application startup: PASSED

- Full FastAPI lifespan started against isolated PostgreSQL.
- `/healthz` returned HTTP 200.
- `/api/setup-status` returned HTTP 200 and `needs_setup: true` at the time of the initial empty-database test.
- Database identity verified as `xaciona_app` / `xaciona_pg39_test` / schema `xaciona`.
- Audit and rate-limit integrity markers were initialized; isolated `audit.key` and `rate_limit.key` were each 32 bytes.
- Shutdown released the backend pool reference.
- Original SQLite files/keys were not accessed.
- Do not use the original `data/audit.key` with the isolated test database; keep each HMAC key paired with its own records.

### 5.2 PG-3.9.2 — Audit initialization and operations: PASSED

- Audit chain initialization and verification passed.
- Event append/retrieval, metadata redaction/source masking, concurrent appends with unique IDs, transaction rollback, simulated tamper detection and post-rollback verification passed.
- Subsequent combined 3.9.8–3.9.10 run also verified audit integrity following security and concurrency tests.

### 5.3 PG-3.9.3 — Persistent rate limiting: PASSED

- HMAC bucket identity, allow/deny behavior, throttling, raw-key non-persistence, IP masking, progressive cooldown, concurrent serialization, dashboard backend reporting, persistence across restart and cooldown escalation passed.

### 5.4 PG-3.9.4 — Administrator setup and authentication: PASSED

- Invalid setup token rejected.
- First administrator created, bootstrap marker changed from incomplete to complete, setup endpoint closed, duplicate setup rejected.
- Administrator and General group membership created.
- Mandatory 2FA gate enforced; TOTP enrollment and password-plus-TOTP authentication passed; password-only bypass rejected.
- Admin dashboard returned HTTP 200 and reported PostgreSQL storage.
- Recovery-code DPAPI backup initially failed in the first wrapper after DB-side enrollment. This was later remediated under PG-3.9.8 by generating a replacement set after fresh password+TOTP verification and storing it in the existing CurrentUser-DPAPI administrator credential file. The current backup was subsequently detected and verified; do not regenerate it unless a future explicit recovery workflow requires it.

### 5.5 PG-3.9.5 — Sessions: PASSED

Acceptance report:

`%LOCALAPPDATA%\XACIONA\PG39-TestData\reports\PG39-runtime-567-acceptance-20261213-234412.json`

Checks passed:
- Login creates persistent owner-scoped sessions (four active test sessions observed).
- Session revocation and cross-account isolation.
- Logout revokes server-side session.
- Expired sessions rejected by DB-backed authenticator.
- Session remains valid across FastAPI shutdown/restart.
- Logout after restart succeeds.

### 5.6 PG-3.9.6 — Messaging: PASSED

Same PG-3.9.5–3.9.7 report. Checks passed:
- Direct conversation creation and reuse.
- Three messages persisted through tested write/transaction/recipient visibility flows.
- Message history ordering and cursor pagination.
- Non-member conversation history access denied.

### 5.7 PG-3.9.7 — Groups and polls: PASSED

Same PG-3.9.5–3.9.7 report. Checks passed:
- Group creation, membership persistence and non-member denial.
- Membership role updates and visibility.
- Read-only authorization and membership revocation.
- Invalid poll input rejected without partial DB writes.
- Single-choice voting, vote replacement and aggregation.
- Multiple-choice vote-set persistence.
- Anonymous vote identity protection and non-member voting denial.

### 5.8 PG-3.9.8 — Security: PASSED

Acceptance report:

`%LOCALAPPDATA%\XACIONA\PG39-TestData\reports\PG39-runtime-8910-acceptance-20261214-002259-624-c0065795.json`

Checks passed:
- Existing administrator's mandatory TOTP enrollment healthy.
- Administrator recovery-code backup was initially absent because a previous wrapper failed after codes were created. The PG-3.9.8 runner performed fresh password+TOTP step-up, regenerated one replacement set of 12 one-time codes, handed them to PowerShell, and the wrapper protected them using Windows CurrentUser DPAPI. It confirmed 12 unique codes were protected. Later run confirmed the encrypted backup was present and did not rotate it again.
- Disposable-account TOTP enrollment and 12 recovery-code hashes persisted.
- Incorrect password, invalid TOTP and unsupported action scopes rejected.
- Step-up grants bound to session/action, one-use, replay protected; TOTP replay rejected.
- Recovery codes hashed, one-use and replay protected.
- Expired grants rejected.
- Mandatory administrator TOTP could not be disabled.
- Security events persisted; HMAC audit chain verified (67 events in first successful 3.9.8 run, 91 in the later combined run).

### 5.9 PG-3.9.9 — File operations: PASSED

Checks passed in the combined report:
- Upload reservation/ownership/offset checks/finalization/metadata/private file access.
- Upload cancellation removed DB reservation and temporary blob.
- Restricted upload approval was metadata-only, step-up protected, exact-match and single-use.
- Rejected restricted-file requests could not reserve or transfer bytes.

### 5.10 PG-3.9.10 — Concurrency: PASSED

Checks passed in the combined report:
- PostgreSQL advisory-lock serialization of competing pooled transactions.
- Concurrent single-choice vote replacement remained transactionally consistent: four simultaneous sessions produced exactly one final vote row.
- Concurrent upload reservations enforced per-user active-upload cap: three accepted and two rejected at configured cap 3.
- Audit-chain integrity remained valid after concurrency tests (113 events checked).

The combined PG-3.9.8–3.9.10 run reported disposable fixture cleanup and absence verification as passed.

### 5.11 PG-3.9.11 — Shutdown: PASSED

Acceptance report:

`%LOCALAPPDATA%\XACIONA\PG39-TestData\reports\PG39-runtime-911-shutdown-20261214-105347-130-081a9656.json`

The user ran `scripts/database/windows/PG39-Run-Shutdown.ps1` after the 44-test backend unit suite passed. PowerShell execution was enabled only for the current process (`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`); no persistent execution-policy change was made.

All three FastAPI lifespan startup/shutdown cycles passed. Per cycle:
- Fresh PostgreSQL pool initialized (pool size 2, idle 2, waiting 0).
- DB transaction contexts returned pool connections idle (2/2 available).
- Audit chain remained valid (113 events checked).
- In-memory WebSocket hub probe was registered and closed with code 1001; hub indexes ended empty. No real client or DB row was created by this probe.
- Maintenance task was cancelled and joined; no named maintenance task remained.
- WebSocket hub and runtime semaphores were cleaned/reset.
- PostgreSQL pool was closed (`pool.closed=True`), backend pool reference was cleared (`backend._pool=None`), and backend manager cache was empty.
- `pg_stat_activity` showed zero `xaciona_app` connections with `application_name=xaciona` after shutdown.
- Sessions, security state, audit state and rate-limit state remained unchanged across restart: sessions=5, audit_events=113, rate_limit_buckets=14.

Final check passed: no Psycopg pool `INTRANS` return warnings during startup, DB probes or shutdown. The PostgreSQL backend health check explicitly rolls back its read transaction before returning the pooled lease.

Focused backend unit tests immediately before live acceptance:

`python -m pytest -q tests/database/test_postgresql_backend.py` → **44 passed, 1 warning in 0.52s**. The warning is the existing Starlette/httpx TestClient deprecation warning.

The initial patch distributed with the PG-3.9.11 bundle did not apply because the health-check changes and tests were already present in the user's working tree. The user inspected the source and confirmed `health_check()` has explicit rollback in `finally` and tests for successful probe, failed query and rollback failure. Do not reapply or force-apply `PG39-HealthCheck-Transaction-Return-Fix.patch`.

### 5.12 PG-3.9.12 — Regression: USER-CONFIRMED COMPLETE

The user confirmed in the prior conversation that the full regression test was completed. The exact consolidated host report is not included in this source bundle; retain it locally and use it as the authoritative detailed evidence.

### 5.11 SQLite upload regression following the PG-3.9.9 SQL fix: PASSED

The targeted test command was run with the SQLite backend explicitly selected after an earlier attempt failed during fixture setup because a test process selected PostgreSQL without a configured host. The final targeted run reported:

`8 passed, 1 warning in 9.24s`

Command scope:

```powershell
python -m pytest -q tests/test_03_server_uploads.py tests/test_17_file_upload_approvals.py
```

The one warning is the existing Starlette deprecation warning from `starlette.testclient` using `httpx`; it is not a test failure. The earlier eight setup errors (`DATABASE_HOST must be configured`) were test-environment configuration errors, not eight failing application assertions.

---

## 6. PG-3.9 backend test tools and source changes

### 6.1 Acceptance harnesses added to the user's working tree

The user extracted the backend-only acceptance bundles into the project. Verify the files exist in the current checkout before reuse:

- `scripts/database/pg39_runtime_567.py`
- `scripts/database/windows/PG39-Run-RuntimeStages567.ps1`
- `docs/PG-3.9.5-3.9.7-RUNTIME-ACCEPTANCE.md`
- `scripts/database/pg39_runtime_8910.py`
- `scripts/database/windows/PG39-Run-RuntimeStages8910.ps1`
- `docs/PG-3.9.8-3.9.10-RUNTIME-ACCEPTANCE.md`

The Windows runners validate the isolated PostgreSQL database/role and use the DPAPI credential module. They create disposable test fixtures and verify cleanup. They restore prior process environment and clear sensitive in-memory references. Do not blindly rerun an acceptance runner if the previous report did not confirm cleanup.

### 6.2 PostgreSQL-portable upload reservation SQL fix

The PG-3.9.9 runtime harness found a genuine PostgreSQL incompatibility: SQLite's scalar two-argument `MAX(size-received,0)` was treated by PostgreSQL as an invalid aggregate call (`function max(bigint, integer) does not exist`). A patch was applied to:

- `app/routes/uploads.py`
- `app/server_monitor.py`
- `tests/test_03_server_uploads.py`

The expression was changed to a portable CASE form:

```sql
SUM(CASE WHEN size > received THEN size - received ELSE 0 END)
```

The regression test checks that the reservation amount tracks received bytes and that the admin dashboard reports pending upload bytes. The focused SQLite upload/approval group subsequently passed: **8 passed, 1 warning**. Live PG-3.9.9 then passed, confirming the PostgreSQL runtime path also worked.

### 6.3 Known warnings and investigation results

- Starlette emits a deprecation warning because `starlette.testclient` currently imports/uses `httpx` and advises installing `httpx2`. The PostgreSQL backend unit suite (44 passed) and SQLite upload regression suite (8 passed) each reported this warning. It is non-failing; review compatibility before changing dependencies and do not update packages blindly.
- The earlier Psycopg pool `rolling back returned connection: <... [INTRANS] ...>` messages were addressed for the health-check path by explicitly rolling back the `SELECT 1` read transaction before returning the connection. PG-3.9.11 live acceptance recorded **zero** `INTRANS` pool-return warnings across three lifecycle cycles. Continue preserving explicit transaction completion; investigate if this warning recurs from another path.
- An earlier failed runner emitted `PythonFinalizationError: cannot join thread at interpreter shutdown` while the pool was being finalized. PG-3.9.11 now verifies explicit pool closure and worker cleanup in three cycles; no such finalizer failure was reported in the accepted run.
- A `git diff --check` attempt failed only because the then-current generated `codex.md` had trailing whitespace on its metadata lines 3–6. This refreshed handoff removes trailing whitespace; rerun `git diff --check` before commit to confirm the working tree as a whole (other source files may independently contain whitespace issues).

---

## 7. PG-3.9.11 and PG-3.9.12 acceptance plan

### 7.1 PG-3.9.11 — Shutdown: ACCEPTED

All listed shutdown acceptance objectives were met in the user's live three-cycle run, documented in Section 5.11 and report `PG39-runtime-911-shutdown-20261214-105347-130-081a9656.json`. The health-check transaction was explicitly rolled back before pool return; zero `INTRANS` return warnings were observed. Pool closure, manager-cache clearing, background task cancellation, WebSocket cleanup, zero remaining application pool connections, and persistence checks all passed in each cycle.

The PostgreSQL backend unit tests passed: **44 passed, 1 warning in 0.52s**. Do not reapply the shutdown patch: its changes were already present in the user's working tree and the patch check correctly refused to apply it over modified source.

### 7.2 PG-3.9.12 — Regression: USER-CONFIRMED COMPLETE

The user confirmed that the full regression test was completed in the prior conversation. Treat PG-3.9.12 as complete for roadmap sequencing. The host-generated JSON/report output should remain in the user's local acceptance evidence directory; it was not part of the source ZIP supplied for PG-4.1 implementation. If later troubleshooting requires exact counts, request/inspect the host report rather than inventing counts.

---

## 8. Work after PG-3: PG-4 through PG-12 roadmap

These are data-migration/cutover phases, not automatically completed by PG-3 runtime operation. Tables existing in the PG schema do not prove data has been migrated.

| Phase | Priority | Required work / acceptance intent | Status |
|---|---|---|---|
| PG-4 — Authentication/account migration | Critical | PG-4.1 read-only source inventory/preflight; PG-4.2 user/account/password/TOTP credential import; PG-4.3 join requests; PG-4.4 settings/privacy; PG-4.5 durable sessions/challenges; PG-4.6 reconciliation and application-role runtime acceptance. Preserve IDs, timestamps, constraints and relationships; coordinate with PG-7. | **Accepted complete** on the isolated staging target; data reconciliation and runtime acceptance passed on 2026-12-15. Redis was not used for durable migration. |
| PG-5 — Messaging/groups/conversations migration | Critical | Migrate groups, memberships, admin state, conversations, messages, replies/forwards, reactions, stars, reports, per-user hide/delete state and blocked-user relationships. Preserve identities/read states/deletion semantics; verify history, moderation and WebSockets. | **Accepted complete** on the isolated staging target; data reconciliation and real HTTP/WebSocket runtime acceptance passed on 2026-12-15. |
| PG-6 — Files/polls/attachments migration | High | Migrate file/upload metadata and physical blobs, attachment links, restricted approvals, polls/options/votes. Verify blob existence/hash/size, safe paths, no orphaned or exposed files. | **Implemented; Windows host acceptance pending.** PG-6.1–PG-6.7 tooling includes read-only preflight, private staged filesystem copying, metadata/poll migration, reconciliation, least-privilege grants and real HTTP runtime acceptance. |
| PG-7 — Security Layers 2–6 DB migration | Critical | Migrate session revocation, persistent rate-limit buckets/events, TOTP recovery/grants, security state/settings, audit events/checkpoints/chain/alerts. Assign ownership of overlapping data with PG-4/5. Keep HMAC/encryption keys paired with corresponding rows. | Not started as a data migration. |
| PG-8 — Pooling/optimization | High | Optimize pool size/timeout, transaction lifecycle, health/recycle, query/index performance and observability under representative traffic. Pool foundation was delivered in PG-3.6; optimization/deeper lifecycle review remains. | Foundation accepted; optimization/open-transaction investigation remains. |
| PG-9 — SQLite-to-PostgreSQL migration utility | Critical | Repeatable, dry-run, auditable importer. SQLite integrity/snapshot, dependency-order copy, ID/sequence preservation, type conversion, file/key copy, row counts/checksums, resume/idempotency and rollback plan. Never modify/delete SQLite source. | Not started. |
| PG-10 — Full regression and production cutover | Critical | Full Python/UI regression, live PG integration, reconciliation, performance, backup/restore, rollback rehearsal, maintenance window, go/no-go and rollback triggers. Change production backend only after gates green. | Not started. |
| PG-11 — Backup/recovery | High | Protected scheduled backups, retention, encryption/access controls, integrity checks, restore automation/runbook and tested PITR where supported. Coordinate database backups with application keys. | Not started; restore-tested recovery is a pre-cutover requirement. |
| PG-12 — SQLite retirement (optional) | Medium | Retire SQLite-only runtime only after stable PostgreSQL production and verified backups, if no rollback/local/test mode depends on it. Preserve archive/export capability. | Not started; optional. |

PG-6 implementation and Windows operator runbook: `docs/PG-6.1-6.7-FILES-POLLS-MIGRATION.md`. The archive used for implementation contained source code only, not the production SQLite database or real blobs; do not mark PG-6 accepted until host dry-run, Apply, runtime and independent VerifyOnly reports pass.

### 8.1 PG-4 subphase sequence and Redis boundary

| Subphase | Scope | State |
|---|---|---|
| PG-4.1 | Read-only SQLite inventory, schema/integrity/FK checks, TOTP-key decryptability, account/session/challenge counts and isolated PostgreSQL readiness. | **Host accepted** against `xaciona_pg42_test`; see report filename above. |
| PG-4.2 | Migrate `users` and `security_state.bootstrap_completed`, preserving primary IDs, password hashes, TOTP ciphertext, replay counters, profile fields and avatar blobs. | **Host accepted**: 3 users applied and independently reconciled. |
| PG-4.3 | Migrate every `join_requests` row, including pending/denied/approved state, denial history, hashed request-token value and `data_purged` semantics. Never repopulate fields that SQLite already purged. | Combined implementation ready; host acceptance pending. |
| PG-4.4 | Migrate explicit `user_settings` and `privacy_exceptions` rows. Core profile/bio/avatar fields were already moved with `users` in PG-4.2; do not duplicate or synthesize missing settings. | Combined implementation ready; host acceptance pending. |
| PG-4.5 | Migrate unexpired durable sessions and unexpired login challenges. Preserve hashes, IDs, timestamps and attempt counters. Expired records are counted as intentional exclusions and remain untouched in SQLite. | Combined implementation ready; host acceptance pending. |
| PG-4.6 | Full table/user/bootstrap reconciliation, FK/orphan checks, Argon2id format check, account-query contracts, plus an application-role probe through the actual `auth_context_from_token` function (valid, expired and revoked synthetic sessions). | Combined implementation ready; host acceptance pending. The runtime probe is not a complete HTTP password/TOTP login test. |

**Combined execution:** `scripts/database/windows/PG4-Run-AccountStateMigration.ps1` performs PG-4.3–PG-4.5 as one dry-run/apply/verify-only pipeline. The Apply operation inserts all five table sets in one PostgreSQL transaction and verifies them before commit. The wrapper then launches the PG-4.6 application-role probe; probe rows are synthetic, short-lived and deleted in cleanup. PostgreSQL remains authoritative; SQLite is opened read-only.

**Redis decision:** Redis remains an optional, disposable secondary service for login/TOTP request limiting, brute-force cooldown counters, temporary OTP attempt counters and challenge metadata. It does not authorize logins independently. PG-4.3–PG-4.6 data migration does not connect to or write Redis. PostgreSQL remains authoritative for accounts, passwords, encrypted TOTP secrets, recovery codes, durable sessions/revocation, persistent rate-limit state and audit records. Profile caching, API response caching and general distributed coordination remain deferred to PG-8.

### 8.2 Data migration invariants

- SQLite remains the authoritative production/source database until PG-10 explicitly approves cutover.
- Never write to, delete, truncate, or silently mutate the SQLite source during migration/rehearsal.
- Use a consistent SQLite backup/snapshot for PG-9; retain rollback source.
- Preserve primary keys and relationships; reset identity sequences after explicit ID loads.
- Reconcile row counts, deterministic checksums, foreign keys/orphans and business invariants.
- Coordinate blob storage and key material with DB metadata.
- Migrate audit records and HMAC state alongside the matching `audit.key`. `audit.key`, `rate_limit.key`, TOTP encryption material and other keys are distinct; never substitute/regenerate keys to resolve mismatches.
- Never put DB passwords, DPAPI plaintext, TOTP seeds, recovery-code plaintext, session tokens, CSRF/setup tokens, private keys, or message/file contents in logs, reports, commits or this document.
- Rehearse on copies/disposable DBs, never on the only production copy.

---

## 9. Operational paths, commands, and reports

### 9.1 Important paths

| Path | Purpose |
|---|---|
| `scripts/database/README.md` | PostgreSQL provisioning/roles/migration documentation. |
| `scripts/database/windows/Xaciona.PostgreSQLCredentials.psm1` / `.psd1` | DPAPI-protected PostgreSQL role credentials. |
| `scripts/database/windows/Xaciona.PostgreSQLProvisioning.psm1` | Provisioning helpers. |
| `scripts/database/windows/apply-postgresql-migrations.ps1` | PG-3.4 migration runner wrapper. |
| `scripts/database/pg39_runtime_567.py` | PG-3.9.5–3.9.7 acceptance harness. |
| `scripts/database/windows/PG39-Run-RuntimeStages567.ps1` | PG-3.9.5–3.9.7 Windows runner. |
| `scripts/database/pg39_runtime_8910.py` | PG-3.9.8–3.9.10 acceptance harness. |
| `scripts/database/windows/PG39-Run-RuntimeStages8910.ps1` | PG-3.9.8–3.9.10 Windows runner. |
| `scripts/database/pg39_runtime_911.py` | PG-3.9.11 shutdown acceptance harness. |
| `scripts/database/windows/PG39-Run-Shutdown.ps1` | PG-3.9.11 Windows shutdown runner. |
| `tools/database_migration/pg4_preflight.py` | PG-4.1 read-only SQLite account inventory, TOTP key validation and optional PostgreSQL readiness. |
| `scripts/database/pg4_preflight.py` | PG-4.1 Python CLI entry point. |
| `scripts/database/windows/PG4-Run-AuthAccountPreflight.ps1` | PG-4.1 Windows runner using the existing DPAPI-protected `xaciona_app` credential. |
| `tests/database_migration/test_pg4_preflight.py` | Synthetic SQLite tests for read-only behavior, inventory, TOTP and safety conditions. |
| `tools/database_migration/pg4_accounts.py` | PG-4.2 transactional core-user and bootstrap-marker importer with dry-run/apply/verify modes. |
| `scripts/database/pg4_migrate_accounts.py` | PG-4.2 Python CLI entry point. |
| `scripts/database/windows/PG4-Run-UserCredentialMigration.ps1` | PG-4.2 Windows runner using DPAPI-protected `xaciona_migrator` credentials. |
| `app/redis_ephemeral.py` | Optional disposable Redis store for secondary authentication throttles and challenge metadata. |
| `requirements-redis.txt` | Optional Redis client dependency; not part of base runtime installation. |
| `docs/PG-4.2-USER-CREDENTIAL-MIGRATION.md` | PG-4.2 migration/security/Redis architecture and acceptance guide. |
| `tests/database_migration/test_pg4_accounts.py` | PG-4.2 synthetic migration/reconciliation/safety tests. |
| `tools/database_migration/pg4_account_state.py` | Combined PG-4.3–PG-4.6 transactional importer, digests and report generation. |
| `tools/database_migration/pg4_runtime_acceptance.py` | PG-4.6 temporary-session probe through the actual application auth-context resolver using `xaciona_app`. |
| `scripts/database/pg4_migrate_account_state.py` | Combined PG-4.3–PG-4.6 Python CLI. |
| `scripts/database/pg4_runtime_acceptance.py` | PG-4.6 runtime acceptance CLI. |
| `scripts/database/windows/PG4-Run-AccountStateMigration.ps1` | Single Windows orchestrator for PG-4.3–PG-4.6 dry-run/apply/verify-only and runtime probe. |
| `tests/database_migration/test_pg4_account_state.py` | Combined importer/preflight/expiry/security/report unit tests. |
| `docs/PG-4.3-4.6-ACCOUNT-STATE-MIGRATION.md` | PG-4.3–PG-4.6 combined migration design, safety, commands and acceptance. |
| `tests/test_redis_ephemeral.py` | Redis configuration, key privacy, ephemeral behavior and DB fallback tests. |
| `docs/PG-4.1-PREFLIGHT.md` | PG-4.1 design, security controls, execution and acceptance criteria. |
| `docs/PG-3.9.11-SHUTDOWN-ACCEPTANCE.md` | PG-3.9.11 shutdown acceptance scope. |
| `docs/PG-3.9.5-3.9.7-RUNTIME-ACCEPTANCE.md` | Acceptance scope for PG-3.9.5–3.9.7. |
| `docs/PG-3.9.8-3.9.10-RUNTIME-ACCEPTANCE.md` | Acceptance scope for PG-3.9.8–3.9.10. |
| `%LOCALAPPDATA%\XACIONA\PG39-TestData\reports` | Live PG-3.9 JSON acceptance reports. |
| `tests/test_03_server_uploads.py` | Upload/storage quota regression tests. |
| `tests/test_17_file_upload_approvals.py` | Restricted file approval tests. |

### 9.2 Latest known PG-4 host acceptance evidence (local only)

- PG-4.1 passed: `PG41-preflight-20261215-172809-711-82a5b672.json`.
- PG-4.2 apply passed (3 users): `PG42-users-20261215-173459-258-9633d6fd.json`.
- PG-4.2 verify-only passed: `PG42-users-20261215-173522-814-bff90422.json`.
- PG-4.3–PG-4.6 host acceptance is pending. Keep generated reports under `%LOCALAPPDATA%\XACIONA\PG43-46-Reports`; do not commit reports or source data.

### 9.3 Latest known PG-3 acceptance report filenames

- PG-3.9.5–3.9.7: `PG39-runtime-567-acceptance-20261213-234412.json`
- PG-3.9.8–3.9.10: `PG39-runtime-8910-acceptance-20261214-002259-624-c0065795.json`
- PG-3.9.11: `PG39-runtime-911-shutdown-20261214-105347-130-081a9656.json`
- Earlier PG-3.9.8–3.9.10 attempt that exposed the PostgreSQL `MAX()` incompatibility: `PG39-runtime-8910-acceptance-20261214-001121-847-c1f4d966.json` (failed at PG-3.9.9 before SQL fix; do not treat as final acceptance).

### 9.4 Useful Windows commands

Run from `C:\Users\Darshvici\StudioProjects\Xaciona`.

Compile app/tests:

```powershell
& ".\.venv\Scripts\python.exe" -m compileall -q app tests
```

Run database/backend test group (ensure the intended environment is selected; no implicit PostgreSQL selection with empty `DATABASE_HOST`):

```powershell
& ".\.venv\Scripts\python.exe" -m pytest -q tests/database tests/test_pg32_database_integration.py tests/test_postgresql_schema.py
```

Run upload/approval regression with SQLite explicitly selected and isolated test data where supported by the test configuration:

```powershell
$oldXaciona = $env:XACIONA_DB_BACKEND
$oldDatabase = $env:DATABASE_BACKEND
try {
    $env:XACIONA_DB_BACKEND = 'sqlite'
    $env:DATABASE_BACKEND = 'sqlite'
    & ".\.venv\Scripts\python.exe" -m pytest -q tests/test_03_server_uploads.py tests/test_17_file_upload_approvals.py
    if ($LASTEXITCODE -ne 0) { throw 'SQLite upload/approval regression failed.' }
}
finally {
    $env:XACIONA_DB_BACKEND = $oldXaciona
    $env:DATABASE_BACKEND = $oldDatabase
}
```

Check PostgreSQL Windows service/readiness:

```powershell
Get-Service -Name 'postgresql-x64-18'
& 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432
```

Do not invoke the PG-3.9 runtime scripts in parallel. They use the same isolated DB, test key directory, administrator and DPAPI file.

---

## 10. Rules for all future Codex/ChatGPT work

1. Read this file first, then inspect the current source files and `git status`. This file is a handoff, not permission to ignore the live working tree or newer reports.
2. Work on the backend only for the current PG-4 migration workstream. Keep frontend assets/templates/HTML/CSS/JavaScript and user-facing behavior unchanged.
3. Separate implementation, local tests, deployment and live acceptance. Passing syntax or mocked tests does not prove live PostgreSQL acceptance or successful source-data migration.
4. Keep production SQLite active until PG-10 cutover is explicitly accepted. `xaciona_pg39_test` is an isolated verification DB, not a replacement production DB.
5. Preserve the stable `app.db` facade and database contracts. Do not introduce direct driver connections or an ORM without an explicit architecture decision.
6. Keep `xaciona_owner`, `xaciona_migrator`, and `xaciona_app` privileges separated. Runtime role must not own schema objects or perform migrations/DDL.
7. Keep qmark parameter and generated-ID semantics; do not blindly rewrite SQL. No unsafe `INSERT OR REPLACE` translation. Preserve advisory-lock behavior for sensitive transactions.
8. Maintain SQLite compatibility for portable application SQL. Add regression coverage for both SQLite and PostgreSQL when changing shared SQL (the upload quota `CASE` expression is an example).
9. Do not suppress the pool `INTRANS` rollback warnings without understanding the source. Inspect transaction/cursor/context-manager lifetimes; ensure deterministic rollback/commit and pool close.
10. Protect secrets. Never print or commit DB passwords, DPAPI plaintext, `audit.key`, `rate_limit.key`, `totp.key` contents, TOTP seeds, recovery-code values, session tokens or sensitive message/file contents. Do not place secret material in codex.md.
11. Do not regenerate existing keys to bypass integrity checks. Keep each key paired with its DB records.
12. Verify disposable fixture cleanup from the report before rerunning acceptance harnesses. Do not drop/recreate `xaciona_pg39_test` as a shortcut.
13. Do not change the frontend as a side effect of backend tasks. A frontend test may run, but frontend modifications require explicit authorization.
14. Update this file after each accepted milestone with date, exact test command/report, pass/fail counts, warnings and remaining blockers. Keep status statements consistent throughout the file.
15. Distinguish known baseline failures from newly introduced failures; never describe a test group as passing if it only collected or started.
16. A Layer 7 approval is not malware clearance. A tamper-evident audit chain is not protection against an attacker who controls the host, DB and HMAC key. XACIONA is not currently end-to-end encrypted.

---

## 11. Further documentation to consult

Prefer current source and newest phase-specific reports over older architecture docs when descriptions conflict. Key references include:

- `docs/PG-3.2-INTEGRATION-REPORT.md`
- `docs/PG-3.3-SCHEMA-REPORT.md`
- `docs/PG-3.4-3.5-IMPLEMENTATION-REPORT.md`
- `docs/PG-3.4-3.5-APPLY-INSTRUCTIONS.md`
- `docs/PG-3.8-APPLICATION-STARTUP-ADAPTER.md`
- `docs/PG-3.9.5-3.9.7-RUNTIME-ACCEPTANCE.md`
- `docs/PG-3.9.8-3.9.10-RUNTIME-ACCEPTANCE.md`
- `docs/PG-4.1-PREFLIGHT.md` (also records the operator-required Windows ACL review for `totp.key`)
- `docs/architecture/database-backend-contracts.md`
- `docs/architecture/database-configuration.md`
- `docs/architecture/database-dependency-inventory.md`
- `scripts/database/README.md`
- `docs/security/security-layer-2.md` through `security-layer-7.md`

Older PG-1/PG-2 documents may describe historical states (for example, app role CONNECT-only or PostgreSQL unavailable). Do not apply those statements to the current host without checking the PG-3 acceptance evidence above.


## PG-6 metadata-only option

An explicit `-MetadataOnly` mode supports environments that do not require historical attachment payloads. It migrates `files` metadata and preserves PG-5 message/file references, but does not copy completed legacy file bytes. PG-6.3 is explicitly `waived_by_operator` and the overall status is `passed_with_scope_exclusions`. Active upload partials are still mandatory and hash-verified; uploads/approvals/polls and new runtime upload/download acceptance remain in scope. Existing attachments whose bytes are absent in target storage return HTTP 404.
