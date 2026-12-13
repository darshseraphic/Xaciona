# XACIONA — Codex Project Context

> **Purpose:** Persistent project handoff for Codex and future ChatGPT coding sessions. Read this file before changing code. It records the architecture found in the supplied repository snapshot, the PostgreSQL migration plan, the current evidence-based status, and the rules that must be preserved.
>
> **Last repository review:** 2026-12-12  
> **Repository snapshot reviewed:** `xiacona.zip` (5391 archive entries; generated `.venv`, Git and pytest-cache content excluded from source review).  
> **Important boundary:** This file describes the source snapshot and its checked-in documentation/reports. It does **not** prove the state of a live Windows host or PostgreSQL database. The archive does not contain the live `data/` database, Windows DPAPI credential files, or a live PostgreSQL connection result.

---

## 1. Project purpose and current architecture

XACIONA is a FastAPI-based messaging and collaboration application. It includes user accounts and authentication, groups and direct conversations, messages, reactions, polls, attachments/uploads, account/session controls, administrator settings, security controls, an audit console, and a browser-based UI.

The backend is Python. The application UI is served from `app/static/` and consists of HTML, CSS, and JavaScript assets. The server is composed in `app/main.py`; domain API routes are split into `app/routes/`. The application has a backend-neutral database boundary, but **SQLite is still the active application database in this snapshot**.

### 1.1 Startup and request lifecycle

- `run.py` — command-line/server launcher, initial database setup, and first-run setup flow.
- `start.bat` — Windows entry point. Normal startup invokes the PowerShell bootstrap/preparation workflow. `start.bat --sqlite-only` explicitly skips PostgreSQL preparation and sets `XACIONA_DB_BACKEND=sqlite`.
- `start.sh` — non-Windows shell launcher.
- `scripts/bootstrap/windows/bootstrap-xaciona.ps1` — prepares Python/venv/dependencies and rejects PostgreSQL as the application backend until PG-3.6 through PG-3.9 and PG-10 acceptance are complete.
- `app/main.py` — creates the FastAPI app, mounts `/static`, imports and registers the API routers, and composes shared application helpers.
- `app/lifecycle.py` — FastAPI lifespan. Initializes the selected DB and health check; initializes audit/rate-limit key state; starts maintenance; closes sockets and backend resources at shutdown.
- `app/hub.py` — WebSocket connection/session hub.

### 1.2 Application modules

| Path | Responsibility |
|---|---|
| `app/config.py` | Application limits and resolved DB/data-directory settings. |
| `app/db.py` | **Stable database facade** used by application code (`db()`, `init_db()`, health/status/close helpers). Keep this interface stable. |
| `app/chat_services.py` | Shared messaging/conversation services used by routes. |
| `app/auth_context.py` | Resolves authenticated user/session context and request identity. |
| `app/security.py` | Password/token hashing and verification helpers. |
| `app/security_factors.py` | TOTP, recovery codes, and action-scoped verification grants. |
| `app/request_security.py` | Host/origin/CSRF and first-run setup security primitives. |
| `app/middleware.py` | Request/security middleware integration. |
| `app/rate_limit.py`, `app/rate_limit_helpers.py` | Persistent rate limiting and brute-force protection. |
| `app/audit.py` | Central structured audit writer, HMAC chain/checkpoints, integrity and retention helpers. |
| `app/file_policy.py` | File-name/extension policy for Layer 7 approval workflow. |
| `app/privacy.py` | Privacy/account-data helpers. |
| `app/server_monitor.py` | Server/admin monitoring and storage metrics. |
| `app/sql.py` | Shared SQL update helper(s); retain backend-neutral connection use. |
| `app/routes/` | API routers (see below). |
| `app/static/` | Browser HTML/CSS/JavaScript assets. |

Route map:

- `auth.py` — login, registration/join requests, account authentication.
- `security.py` — TOTP and security verification flows.
- `account_sessions.py` — active sessions and revocation.
- `account_profile.py`, `account_lifecycle.py` — profile and account lifecycle actions.
- `admin_accounts.py`, `admin_join_requests.py`, `admin_server.py` — administrative account, join-request, and server operations.
- `groups.py` — groups, membership, and group administration.
- `messages.py` — messaging and conversation operations.
- `polls.py` — poll creation/voting/results.
- `uploads.py` — upload preflight/start/chunk/finalize/download and cleanup.
- `file_approvals.py` — restricted file pre-approval workflow (Layer 7.2).
- `websocket.py` — WebSocket authentication and messaging connection handling.
- `audit.py` — administrator audit and personal security activity API.

### 1.3 Database package

`app/database/` owns database configuration, contracts, error normalization, backend selection, and backend-specific implementations.

| Path | Responsibility |
|---|---|
| `app/database/config.py` | Parses `XACIONA_DB_*` settings (with `DATABASE_*` aliases), data directory, DB name/host/user, SSL mode, and pool-size configuration. Default backend is `sqlite`. |
| `app/database/contracts.py` | Structural protocols for row, cursor, connection, transaction, migration status, and backend. |
| `app/database/errors.py` | Backend-neutral database exceptions and driver-error normalization. |
| `app/database/manager.py` | Caches/selects `SQLiteBackend` or `PostgreSQLBackend`. |
| `app/database/backends/sqlite.py` | Active SQLite connection/transaction adapter; foreign keys and WAL behavior. |
| `app/database/backends/sqlite_schema.py` | SQLite schema definition. |
| `app/database/backends/sqlite_migrations.py` | Existing SQLite forward migrations and migration ledger. |
| `app/database/backends/postgresql.py` | Psycopg 3 PostgreSQL connection/cursor/row adapter and backend. |
| `app/database/backends/postgresql_schema.sql` | PostgreSQL DDL for the XACIONA schema. |
| `app/database/backends/postgresql_schema.py` | Required table/column/index inventory and read-only schema validator. |
| `app/database/backends/postgresql_migrations.py` | PG-3.4 versioned migration registry/runner. |
| `app/database/backends/postgresql_sql.py` | Reviewed SQLite-to-PostgreSQL SQL compatibility translation. |
| `app/database/backends/postgresql_runtime_check.py` | Live PG schema and transactional compatibility smoke-check CLI. |

The application has no ORM and no general-purpose repository layer. Most SQL remains inline in routes/services and is executed through the shared database facade.

### 1.4 Database access rule

Application services/routes should use:

```python
from app.db import db

with db() as connection:
    row = connection.execute("SELECT ... WHERE id=?", (record_id,)).fetchone()
```

Do not introduce new direct `sqlite3.connect()` calls, PRAGMA usage, or PostgreSQL driver calls in route/service code. Backend-specific behavior belongs under `app/database/backends/`. Keep application SQL and call sites compatible with the common `DatabaseConnection`/cursor/row contracts.

### 1.5 Configuration and active backend

- `app/database/config.py` sets `_DEFAULT_BACKEND = "sqlite"`.
- XACIONA-prefixed settings take precedence over standard aliases: `XACIONA_DB_BACKEND`, `XACIONA_DB_HOST`, `XACIONA_DB_PORT`, `XACIONA_DB_NAME`, `XACIONA_DB_USER`, `XACIONA_DB_PASSWORD`, `XACIONA_DB_POOL_MIN`, `XACIONA_DB_POOL_MAX`, and `XACIONA_DB_SSL_MODE`.
- `XACIONACHAT_DATA` is preferred for data storage; `XACIONA_DATA` remains supported; `OFFICECHAT_DATA` remains as a deprecated compatibility fallback.
- SQLite file path resolves to `<DATA_DIR>/officechat.db`.
- `scripts/bootstrap/windows/bootstrap-xaciona.ps1` explicitly refuses `XACIONA_DB_BACKEND=postgresql` before PG-3.6–PG-3.9 and PG-10 acceptance.
- **Do not switch production application traffic to PostgreSQL yet.** Keep SQLite active until all explicit cutover gates below are satisfied.

---

## 2. Security Layers 1–10: implementation status

Security implementation and database migration are separate concerns. A layer may be implemented against SQLite while its persisted state still needs to be migrated to PostgreSQL later (especially PG-7).

| Layer | Scope | Status in this repository snapshot | Evidence / remaining work |
|---|---|---|---|
| 1 | Upload limits, streaming validation, storage quotas | **Implemented in code** | `app/config.py`, `app/routes/uploads.py`, server/storage helpers, and `tests/test_03_server_uploads.py`. Includes file-size/chunk limits, streamed byte bounds, active-upload limits, server storage quota and reserve handling. No standalone `security-layer-1.md` was present in `docs/`. |
| 2 | WebSocket session revocation and account session management | **Implemented** | `docs/security/security-layer-2.md`; `app/routes/account_sessions.py`, `app/routes/websocket.py`, session/auth helpers, and `tests/test_04_sessions.py`. Session state remains persisted in the selected DB (currently SQLite). |
| 3 | Persistent rate limiting and brute-force protection | **Implemented** | `docs/security/security-layer-3.md`; `app/rate_limit.py`, `app/rate_limit_helpers.py`, rate-limit tables and `tests/test_05_rate_limits.py`. Persistent state currently resides in SQLite. |
| 4 | Mandatory administrator 2FA and sensitive-action verification | **Implemented** | `docs/security/security-layer-4.md`; `app/security_factors.py`, `app/routes/security.py`, account/auth flows, and `tests/test_06_admin_2fa.py`. TOTP/recovery/grant state must be preserved in the DB migration. |
| 5 | First-run setup and CSRF/Host protection | **Implemented** | `docs/security/security-layer-5.md`; `app/request_security.py`, `app/middleware.py`, `run.py`, WebSocket checks, and `tests/test_08_host_csrf.py` / `tests/test_09_first_run_setup.py`. |
| 6 | Security audit logging | **Partially implemented; hardening/coverage still in progress** | `docs/security/security-layer-6.md` explicitly says initial implementation delivered, coverage expansion and operational hardening remain. `app/audit.py`, `app/routes/audit.py`, audit tables, HMAC key/checkpoints/alerts. Missing exhaustive event coverage and remote/immutable forwarding; do not call the layer fully complete yet. |
| 7 | File validation and malware protection | **In progress; only Phase 7.2 delivered** | `docs/security/security-layer-7.md`, `app/file_policy.py`, `app/routes/file_approvals.py`, `app/routes/uploads.py`, `app/static/app-uploads.js`, `tests/test_17_file_upload_approvals.py`. 7.2 adds metadata-only preflight and administrator approval for restricted extensions. Actual signature/content validation (7.3), quarantine (7.4), malware scanning (7.5), archive inspection/expansion limits (7.6), and secure release/download plus broader avatar validation (7.7) remain. Approval is not a malware verdict. |
| 8 | Database encryption and protected backups | **Not implemented as a complete layer** | Existing key protection and encrypted TOTP secret handling do not equal database-at-rest encryption plus tested protected backup/restore. Planned work. |
| 9 | Dependency pinning and automated vulnerability scanning | **Not complete** | `requirements.txt` contains version ranges (for example, Psycopg is constrained to `>=3.3.10,<3.4`, not an exact lock); no complete automated dependency vulnerability scanning workflow was identified in the reviewed tree. |
| 10 | End-to-end encryption | **Not implemented; major architectural upgrade** | Layer 6 documentation explicitly notes that XACIONA remains server-readable and is not an end-to-end encrypted messenger. |

**Security target:** Finish Layers 1–7. Layers 1–5 have implementation documentation/status as delivered, Layer 6 still needs coverage/hardening, and Layer 7 still needs content validation/quarantine/scanning. Separately migrate all relevant persisted state to PostgreSQL and prove the same security behavior after the DB cutover.

---

## 3. PostgreSQL migration: current evidence-based status

The PG-3 subphases are the current critical workstream. The code has made substantial progress, but **PG-3 is not complete**. In particular, connection pooling, application-role grants, full application integration, and live runtime acceptance remain gates.

### 3.1 PG-3.1–PG-3.9 status

| Subphase | Required outcome | Status | Evidence and precise boundary |
|---|---|---|---|
| PG-3.1 | PostgreSQL Python driver | **Implemented** | `requirements.txt` includes `psycopg[binary]>=3.3.10,<3.4`; `app/database/backends/postgresql.py` lazy-loads Psycopg 3. SQLite startup does not require importing the driver. |
| PG-3.2 | PostgreSQL backend implementing existing DB contracts | **Implemented in source; offline tested** | `PostgreSQLBackend`, row/cursor wrappers, connection/transaction lifecycle, health/error handling and manager selection exist. `docs/PG-3.2-INTEGRATION-REPORT.md` describes this scope. `tests/test_pg32_database_integration.py` provides fake-driver/offline contract tests; it is not proof of live DB connectivity. |
| PG-3.3 | PostgreSQL schema for XACIONA | **DDL and validation implemented; prior deployment is reported, but revalidate live** | `postgresql_schema.sql` and `postgresql_schema.py` define and validate 33 application tables plus `xaciona_schema_migrations` (34 total) and 28 required indexes per the PG-3.3 report. `docs/PG-3.3-SCHEMA-REPORT.md` records a matching deployed-schema checksum from the prior workflow, but this archive contains no fresh live database output. Re-run schema validation on the actual host. |
| PG-3.4 | Versioned PostgreSQL migration engine | **Implementation delivered; live baseline application not evidenced** | `postgresql_migrations.py` implements a migrator-only, forward-only, checksummed runner. Its current registry has migration `0001`, `postgresql_pg33_application_schema_baseline`; this validates the PG-3.3 schema and records the baseline. It does **not** copy SQLite application data. `docs/PG-3.4-3.5-IMPLEMENTATION-REPORT.md` explicitly says the runner had not yet been executed against the live Windows PostgreSQL service from the build environment. |
| PG-3.5 | SQL compatibility | **Source implementation delivered; real PostgreSQL smoke result still needs confirmation** | `postgresql_sql.py` handles reviewed qmark binds, `BEGIN IMMEDIATE` via a transaction advisory lock, `INSERT OR IGNORE`, ASCII `COLLATE NOCASE`, and generated IDs through `RETURNING id`; unsafe `INSERT OR REPLACE` is rejected. Shared inserts are adapted for SQLite by `sqlite.py`. Offline tests pass. The live smoke CLI exists at `postgresql_runtime_check.py`; no successful live result is included in this archive. |
| PG-3.6 | Connection pooling | **Not implemented** | PostgreSQL currently opens a physical connection for each transaction and closes it. `PostgreSQLBackend.close()` is a no-op. Pool min/max settings exist in config but no `psycopg_pool` lifecycle is wired in. |
| PG-3.7 | Security and permissions | **Partially scaffolded; not complete** | PG-2 provisions role separation: `xaciona_owner` (NOLOGIN), `xaciona_migrator` (login, can explicitly `SET ROLE xaciona_owner`), and `xaciona_app` (login). The PG-2 documentation says `xaciona_app` currently receives database `CONNECT` only, with no schema/table/sequence privileges. PG-3.4 runner enforces migrator-only DDL. PG-3.7 must grant and test only the required application privileges while keeping DDL/migration privileges separated. |
| PG-3.8 | Application integration | **Partial / cutover blocked** | The stable `app.db` facade and database manager can select PostgreSQL, and the adapter implements the connection contract. However, the runtime application role does not yet have schema/table privileges, the Windows bootstrap rejects selecting PostgreSQL, and full XACIONA service execution against PostgreSQL has not been accepted. |
| PG-3.9 | Runtime verification | **Test tooling exists; live acceptance not evidenced** | `postgresql_runtime_check.py` can check schema and run transactional compatibility smoke tests. Real PostgreSQL multi-connection/concurrency and full service checks remain unverified in this snapshot. |

### 3.2 Important PostgreSQL design facts

- The PostgreSQL schema is named `xaciona`; the database is `xaciona` in the current provisioning design.
- The owner/migrator/application identities are intentionally distinct:
  - `xaciona_owner`: non-login database/schema owner.
  - `xaciona_migrator`: login used only for DDL/migrations; it must explicitly `SET ROLE xaciona_owner`.
  - `xaciona_app`: runtime application login; it must not own schema objects or run migrations.
- The migration runner checks `session_user = xaciona_migrator`, then assumes `xaciona_owner` inside the migration transaction. Do not weaken this boundary.
- PG-3.4 migration `0001` is a **baseline ledger registration**, not a SQLite-to-PostgreSQL data import and not a rerun of all schema DDL.
- PG-3.5 compatibility deliberately refuses automatic `INSERT OR REPLACE`; each such use needs an explicit, reviewed `ON CONFLICT ... DO UPDATE` with the intended conflict key and update columns.
- `BEGIN IMMEDIATE` had SQLite database-wide writer-reservation semantics. Its PostgreSQL translation is a specific transaction-scoped advisory lock. Do not mechanically replace it with plain `BEGIN` or remove it from sensitive read/modify/write flows. PG-3.9 must exercise concurrency-critical flows with multiple real connections.
- SQLite `NOCASE` behavior is ASCII-oriented in this application. Avoid broad case-folding rewrites that change semantics.
- The PostgreSQL row/cursor wrappers preserve existing named and positional row access and generated-ID call-site behavior.
- The current PG schema maps legacy integer IDs to `BIGINT GENERATED BY DEFAULT AS IDENTITY`, epoch timestamps to integer values, BLOBs to `BYTEA`, and keeps audit JSON-like payloads as `TEXT` per the PG-3.3 report.

### 3.3 PG-3 completion checklist

Do not mark PG-3 complete until all of the following have evidence:

1. PG-3.3 schema validator returns `Valid` on the intended PostgreSQL database: no missing tables, columns, or indexes.
2. PG-3.4 migration runner records version `0001` once and returns `UpToDate`/no pending migrations on a repeat run. The expected baseline checksum in the supplied PG-3.4 docs is `641f6278c9d337d666b83055910b2e7ed57280c7789407b831886a274432dfeb`; confirm the current source's checksum before comparing.
3. PG-3.5 live compatibility smoke passes for qmark parameters, `executemany`, `RETURNING id`/`.lastrowid`, `INSERT OR IGNORE`, ASCII `COLLATE NOCASE`, rejection of `INSERT OR REPLACE`, and transaction cleanup.
4. PG-3.6 adds a real bounded Psycopg pool, with timeout/retry/shutdown behavior and safe pool use across the FastAPI lifespan.
5. PG-3.7 grants `xaciona_app` the minimum schema/table/sequence privileges needed for normal runtime, verifies denied DDL/migration actions, and verifies `xaciona_migrator` can migrate only through the approved owner-role assumption.
6. PG-3.8 runs all XACIONA services/routes on PostgreSQL using the runtime application role. Remove/fix any remaining direct SQLite assumptions in runtime paths.
7. PG-3.9 runs live PostgreSQL integration tests, especially concurrency and transaction cases: rate-limit buckets, TOTP replay prevention, one-use verification grants, first-run bootstrap, polls/voting, audit-chain append, session revocation and uploads/approvals.
8. The app remains on SQLite until PG-10 cutover acceptance, backup/restore and rollback rehearsal are complete.

**Credential safety:** Use the existing Windows DPAPI credential modules/wrappers for `xaciona_app` and `xaciona_migrator`. Never put passwords in command lines, plaintext SQL files, logs, screenshots, Codex prompts, or this document.

---

## 4. Work after PG-3: PG-4 through PG-12 roadmap

These phases are planned unless marked otherwise. Do not claim they are done merely because their tables already exist in the PG-3.3 schema. A table definition is not migrated data and is not proof of runtime integration.

| Phase | Priority | Required work / acceptance intent | Current status in snapshot |
|---|---|---|---|
| PG-4 — Authentication and account management migration | Critical | Migrate account/authentication domain records without changing identity semantics: users, join requests, login challenges, account state/profile fields, password hashes, TOTP enrollment fields as assigned, and session/account lifecycle data. Preserve IDs, constraints, timestamps and relationships; reconcile overlapping security data with PG-7 so every row is copied exactly once. Validate login, logout, password changes/resets, account disable/deactivate/delete, recovery and admin flows on PostgreSQL. | **Not started as a data migration.** |
| PG-5 — Messaging, groups and conversation migration | Critical | Migrate groups, memberships, group-admin state, conversation user state, membership events, messages, replies/forwards, reactions, stars, reports, per-user hides/deletions and blocked-user relationships. Preserve message/group/user IDs, foreign keys, read/unread/favorite/archive/pin state and deletion/expiry semantics. Verify DM/group authorization, history, moderation and WebSocket behavior. | **Not started as a data migration.** |
| PG-6 — File management, polls and attachment migration | High | Migrate upload/file metadata and physical file references safely, attachment relationships, restricted-upload approval records, polls/options/votes and relevant file state. Verify every referenced blob exists and hashes/sizes match; ensure paths are safe and no attachment is orphaned or exposed. Test upload/download, quota, approval, media library and poll behavior. | **Not started as a data migration.** |
| PG-7 — Security Layers 2–6 database migration | Critical | Migrate and validate persisted security state not already transferred by PG-4/PG-5: session-revocation state, persistent rate-limit buckets/events, TOTP recovery records and verification grants, security state/settings, and central audit events/checkpoints/chain state/alerts as applicable. Define ownership for cross-cutting rows (e.g. sessions/TOTP fields) so PG-4 and PG-7 do not duplicate or omit records. Verify session revocation, rate-limit continuity, 2FA enforcement, one-use grants, audit-chain integrity and retention after migration. Keep signing/HMAC keys and database records paired. | **Not started as a PostgreSQL data migration.** Security layers are implemented/partially implemented against SQLite as documented above. |
| PG-8 — Connection pooling and database optimization | High | Tune and validate the PG-3.6 pool under representative concurrent traffic. Add sensible pool sizing, connection checkout timeout, health/recycle handling, transaction lifecycle guarantees, query/index analysis and observability. Do not hide transaction leaks or stale connections. | **Not started.** Initial pool implementation belongs to PG-3.6. |
| PG-9 — SQLite-to-PostgreSQL migration utility | Critical | Build a repeatable, dry-run-capable and auditable importer. Validate SQLite integrity and source counts; take a consistent source snapshot; migrate in dependency order; preserve primary keys; handle identity sequences; transform types safely; copy/verify blobs and keys; record counts/checksums; support safe resume/idempotence or an explicit restart strategy; never delete or mutate the SQLite source. Provide a complete migration report and failure/rollback behavior. | **Not started.** PG-3.4 is not this utility. |
| PG-10 — Full regression testing and production cutover | Critical | Run the entire Python and UI suite, live PostgreSQL integration, security and concurrency tests, data reconciliation, performance checks, backup/restore test, rollback rehearsal and controlled maintenance-window cutover. Define a go/no-go checklist and rollback trigger. Switch `XACIONA_DB_BACKEND` only here, after every previous gate is green. | **Not started.** |
| PG-11 — PostgreSQL backup and recovery management | High | Implement protected scheduled backups, retention, encryption/access control, integrity checks, restore automation/runbook and tested point-in-time recovery where supported. Back up and restore database plus separately stored application keys/secrets as a coordinated set. Test recovery, not just backup creation. | **Not started.** Must be ready and restore-tested before irreversible production cutover even though it is listed after PG-10 in the roadmap. |
| PG-12 — SQLite legacy-mode retirement (optional) | Medium | After a stable PostgreSQL production period and verified backups, remove SQLite-only runtime paths only when no supported rollback or local/test mode depends on them. Preserve archival/export capability and document the retirement decision. | **Not started; optional.** |

### 4.1 Data migration invariants

- SQLite is the authoritative production source until PG-10 explicitly approves cutover.
- Never write to, delete, truncate, or silently modify the SQLite source during migration.
- Use a consistent SQLite snapshot/backup as the input to PG-9.
- Preserve primary keys and dependent references. Reset PostgreSQL identity sequences after explicit ID loads.
- Reconcile row counts and deterministic checksums by table; verify foreign keys/orphans and selected business invariants.
- Keep uploaded file blobs and key material coordinated with database metadata. Do not treat copied rows as sufficient if referenced files are missing.
- Migrate audit records and their signing/checkpoint state with their matching `data/audit.key`. The key is separate from other key files (including TOTP/rate-limit keys); keep each key paired with the data it authenticates/encrypts.
- Do not include passwords, DPAPI plaintext, private keys, auth tokens, recovery-code plaintext, or message bodies in migration logs/reports.
- Prefer staged rehearsal against a copy of the source DB and disposable PostgreSQL. Do not rehearse destructive actions on the only production copy.

---

## 5. PostgreSQL provisioning and operational files

| Path | Use |
|---|---|
| `scripts/database/README.md` | Current provisioning architecture, roles, credentials and PG-3 preparation notes. |
| `scripts/database/windows/ensure-postgresql.ps1` and `ensure-postgresql-stack.ps1` | PostgreSQL service/stack orchestration. |
| `scripts/database/windows/install-postgresql.ps1`, `resolve-installer.ps1`, `detect-postgresql.ps1` | Verified PostgreSQL installer acquisition and service detection. |
| `scripts/database/windows/initialize-xaciona-database.ps1` | Database and role initialization, DPAPI-protected role credentials and permission checks. |
| `scripts/database/windows/Xaciona.PostgreSQLCredentials.psm1` | Windows DPAPI credential handling. |
| `scripts/database/windows/Xaciona.PostgreSQLProvisioning.psm1` | Provisioning helper functions. |
| `scripts/database/windows/apply-postgresql-migrations.ps1` | Runs PG-3.4 migration runner using the DPAPI-protected migrator credential. |
| `scripts/database/common/installer-manifest.json` | PostgreSQL installer manifest/pinning metadata. |
| `scripts/bootstrap/` | Python/bootstrap runtime setup. |
| `tests/windows/Invoke-PG2Acceptance.ps1` | Windows PG-2.9/PG-2.10 acceptance harness. |
| `tests/windows/reports/*.json` | Checked-in Windows acceptance execution records; check dates and statuses before asserting acceptance. |

The Windows orchestrator documentation describes automatic PG-3.3 schema validation/deployment, PG-3.4 baseline registration and PG-3.5 smoke tests during preparation, while the runtime application stays on SQLite. Treat this as the intended workflow, not as proof that the host run succeeded; inspect the latest acceptance report and obtain actual command output.

---

## 6. Tests and current verification evidence

### 6.1 Test layout

- `tests/database/` — database contracts, backend selection, SQLite migrations, PostgreSQL adapter, SQL compatibility, and migration engine.
- `tests/database_provisioning/` — Windows bootstrap/provisioning source and orchestration tests.
- `tests/test_01_accounts.py` through `tests/test_17_file_upload_approvals.py` — application/account/messaging/security/uploads/polls/audit/UI regression coverage.
- `tests/test_pg32_database_integration.py` — offline fake-Psycopg integration/contract checks.
- `tests/test_postgresql_schema.py` — PG-3.3 DDL/schema inventory checks.
- `tests/windows/` — Windows acceptance harness and JSON execution reports.

### 6.2 Commands

From repository root:

```bash
python -m compileall -q app tests
python -m pytest -q tests/database tests/test_pg32_database_integration.py tests/test_postgresql_schema.py
python -m pytest -q
```

On Windows, the PG-2 provisioning tests also require the supported PowerShell/Pester environment. The live PG migration and compatibility checks must run on the host with the provisioned PostgreSQL service and DPAPI identity; fake-driver tests are not a substitute.

### 6.3 Verification performed while preparing this file (2026-12-12)

- `python -m compileall -q app tests` — **passed**.
- `python -m pytest -q tests/database tests/test_pg32_database_integration.py tests/test_postgresql_schema.py` — **145 passed**.
- Full `python -m pytest -q` — **did not complete** within the review command window (it reached roughly 53% and showed failure markers before timing out). Do not label the full suite green.
- Focused `tests/test_02_messaging.py tests/test_10_static_delivery.py tests/test_16_conversation_actions.py` — **21 passed, 3 failed**:
  1. `test_02_messaging.py::test_moderated_message_notice_cannot_be_deleted_again` — expected Alice login HTTP 200, received 401.
  2. `test_10_static_delivery.py::test_homepage_links_split_stylesheets_directly_in_cascade_order` — test expects stale stylesheet asset/version strings not found in current HTML.
  3. `test_16_conversation_actions.py::test_mobile_bottom_navigation_uses_five_equal_columns_and_chat_actions_are_wired` — test expects a previous responsive CSS version reference in current homepage HTML (or embedded grid markup); current CSS source itself contains the five-column rule, but test's homepage asset expectation fails.
- A larger selected security test batch started but did not finish before the review command timed out; it emitted a failure marker but no complete result. Re-run it in smaller independent groups before making a pass/fail claim.
- Checked-in Windows PG-2 acceptance reports: the 2026-12-08 report records Pester 36/0, Python tests passed and startup smoke passed, but PostgreSQL was not installed and status was `AutomatedTestsPassed_RuntimeAcceptancePending`. The newest checked-in reports dated 2026-12-11 are `Failed` because the PowerShell/Pester provisioning suite did not pass every discovered test. No checked-in report proves successful full live PG-3.3–PG-3.5 acceptance or production provisioning.

### 6.4 Test hygiene before PG-10

Fix the authentication fixture/order or test-data issue behind the Alice 401. Update the static-delivery tests to match the actual current versioned assets, or update the asset references if the current HTML is wrong. Run tests independently and in the complete suite to catch fixture leakage. Record the known baseline and demonstrate that new failures are not introduced by PostgreSQL work.

---

## 7. Current project position and immediate goal

**Current position:** PG-3.1 and PG-3.2 are implemented; PG-3.3 schema source/validator is implemented and prior deployment is reported in the project docs; PG-3.4 and PG-3.5 source implementations are delivered, but live migration-ledger and compatibility-smoke output still need confirmation. PG-3.6 is not implemented, PG-3.7 is only scaffolded (the app role still has CONNECT-only privileges), PG-3.8 is blocked, and PG-3.9 has tooling but no live acceptance evidence. Therefore PG-3 is still open. PG-4 through PG-12 data migration/cutover phases have not begun in this snapshot.

**Immediate goal — finish PG-3 safely, without switching application traffic yet:**

1. Obtain fresh live PG-3.3 schema validation output from the intended Windows PostgreSQL database.
2. Run the PG-3.4 DPAPI migration wrapper and confirm the `0001` baseline is registered and idempotent.
3. Run the live PG-3.5 compatibility smoke checks and retain the sanitized JSON output.
4. Implement PG-3.6 pooling and PG-3.7 minimum runtime grants/role-separation tests.
5. Complete PG-3.8 application/service integration using `xaciona_app` and PG-3.9 live runtime/concurrency verification.
6. Keep SQLite as the active production backend until PG-4 through PG-9 migration work and PG-10/PG-11 cutover/recovery gates are satisfied.

In parallel, continue the unfinished Security Layer 6 coverage/hardening and Security Layer 7 phases 7.3–7.7. Do not claim Security Layers 1–7 complete while Layers 6 and 7 remain in progress.

---

## 8. Rules for future Codex/ChatGPT work

1. **Read this file first, then verify the relevant source files.** This document is a handoff, not permission to ignore code or newer reports. Update the status section when implementation or verification changes.
2. **Separate implementation, deployment and live acceptance.** A Python module and passing fake-driver tests do not prove the Windows PostgreSQL service is reachable or deployed correctly.
3. **Do not mark a phase complete from schema presence alone.** PG-3.3 creates structure; PG-3.4 registers a baseline; neither migrates SQLite rows.
4. **Do not select PostgreSQL for normal application traffic** until PG-3.6–PG-3.9, data migration, full regression, backup/restore and the PG-10 go/no-go are accepted.
5. **Preserve the DB facade and contracts.** New service code uses `app.db.db()` and qmark-bound parameters. Do not introduce a second database manager or ORM without an explicit architecture decision.
6. **Keep SQL semantics reviewed.** No blind `?` replacement, no global `LIKE`/case-fold rewrite, no unsafe `INSERT OR REPLACE` translation, and no removal of sensitive transaction serialization. Use `RETURNING id` where required by the PostgreSQL adapter.
7. **Keep owner/migrator/app roles separate.** Application runtime must not own schema objects or run migrations. Migration code must verify the migrator login and explicitly assume the owner role.
8. **Design data migrations as non-destructive and verifiable.** Keep SQLite untouched; stage, count, checksum, reconcile, and test resume/rollback behavior.
9. **Protect secrets and keys.** Never log or commit DB passwords, DPAPI plaintext, audit/TOTP/rate-limit keys, session tokens, CSRF/setup tokens, recovery codes, or private message/file contents.
10. **Update tests with behavior changes.** Add focused backend and SQLite-regression tests; run the broad suite before declaring completion. Document existing failures separately from new failures.
11. **Respect the documented security boundary.** A Layer 7 administrator approval is not content validation or malware clearance. A tamper-evident audit chain is not protection from an attacker who controls the host, database and HMAC key. The existing product is not end-to-end encrypted.
12. **Keep this file current.** When a phase changes, update the status table, evidence (test command/report/date), remaining gates, and immediate next goal. Do not leave contradictory progress statements in this file.

---

## 9. Repository documents to consult

Prefer the newest phase-specific reports and code over older foundational descriptions when they differ. Important references:

- `docs/PG-3.2-INTEGRATION-REPORT.md`
- `docs/PG-3.3-SCHEMA-REPORT.md`
- `docs/PG-3.4-3.5-IMPLEMENTATION-REPORT.md`
- `docs/PG-3.4-3.5-APPLY-INSTRUCTIONS.md`
- `docs/PG-3.4-SEARCH-PATH-ROLE-ORDER-FIX.md`
- `docs/PG-ONE-CLICK-STARTUP.md`
- `docs/architecture/database-backend-contracts.md`
- `docs/architecture/database-configuration.md`
- `docs/architecture/database-dependency-inventory.md`
- `docs/architecture/database-modernization-phase-2-9-10.md`
- `scripts/database/README.md`
- `docs/security/security-layer-2.md` through `security-layer-7.md`

Some architecture docs describe earlier PG-1/PG-2 states and are historically useful but stale for current implementation status. Check current code and the latest PG-3 reports before relying on old statements such as “SQLite only” or “PostgreSQL not yet implemented.”
