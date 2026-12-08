# PG-1.1 — Baseline Code and Database Dependency Inventory

**Project:** XACIONA
**Modernization initiative:** SQLite → PostgreSQL
**Phase:** PG-1.1
**Audit date:** 8 December 2026
**Status:** Completed — inventory only; no application code changed

## 1. Scope and baseline

This inventory was performed against the latest project package available in this development conversation:

- **Baseline package:** `Xaciona_readme_admin_guide_updated.zip`
- **SHA-256:** `221ca16a250de19a23de6de41dea1d70d131e76178417cfd14b7bbdb053bae4b`
- **Application Python modules:** 35
- **Test cases collected by pytest:** 200

The package contains `data/.gitkeep`, not a live production database. Therefore this audit covers the checked-in schema, migrations, connection code, runtime SQL, tests and file/key paths. It does **not** assess the contents, size, integrity or workload of a user's live `officechat.db`.

No Git history is included in the package, so this is a source-package baseline rather than a Git-commit ancestry report.

## 2. Executive summary

XACIONA has one central SQLite connection/context-manager module, `app/db.py`, but the application is not yet database-backend-agnostic. Runtime SQL and SQLite-specific behaviour are used directly by route and service modules.

The safest PG-1 approach is to preserve `app.db` as the compatibility facade while introducing a small configuration/backend boundary underneath it. This avoids a broad rewrite of routes during the preparation phase.

The main migration work later will not be solved by swapping a connection string. The largest compatibility areas are transaction locking, parameter markers, row behaviour, conflict-handling syntax, generated IDs, case-insensitive comparisons and the existing inline schema migrations.

## 3. Current database topology

### 3.1 Configuration and paths

`app/config.py` currently defines:

- `DATA_DIR` is now resolved by `app/database/config.py`. `XACIONACHAT_DATA` is the preferred setting; `XACIONA_DATA` remains supported for existing XACIONA installations, and `OFFICECHAT_DATA` is a deprecated compatibility fallback.
- `DB_PATH = DATA_DIR / "officechat.db"`.
- `FILES_DIR = DATA_DIR / "files"`.
- `TMP_DIR = DATA_DIR / "uploads_tmp"`.

Other security material is stored as files beneath `DATA_DIR`, including `totp.key`, `rate_limit.key` and `audit.key`. HTTPS certificate/key files may also be stored there.

**PG implication:** `DATA_DIR` remains necessary after a PostgreSQL migration because it also hosts uploads, temporary files and application key material. `DB_PATH`, by contrast, is a SQLite-specific setting and must not be treated as the generic database location for all backends.

### 3.2 Connection lifecycle

`app/db.py` currently owns the central connection lifecycle:

1. `_connect()` calls `sqlite3.connect(DB_PATH, timeout=15)`.
2. It assigns `sqlite3.Row` as the row factory.
3. It enables foreign-key enforcement with `PRAGMA foreign_keys=ON` on each connection.
4. `db()` yields the connection, commits on normal exit, rolls back on an exception, then closes the connection.
5. `init_db()` creates data directories, selects WAL journal mode, executes the schema, applies additive migrations, commits and closes the connection.

There is no connection pool. A fresh SQLite connection is opened for each `db()` context.

The source scan found **123 `db()` call expressions across 24 application modules**. This is a useful migration boundary: most application code already goes through `db()`, even though the connection object and SQL it receives are SQLite-specific.

### 3.3 Startup sequence

The launcher `run.py` calls `init_db()` before checking/creating the first administrator. The FastAPI lifespan in `app/lifecycle.py` calls `init_db()` again during application startup, then initializes the audit chain and rate-limit key.

This means the normal launcher path invokes database initialization in two different startup stages. PG-1 should preserve the required first-run administrator behaviour while establishing one clearly owned backend-initialization lifecycle. Do not remove either call until its responsibility is understood and the startup tests cover the replacement sequence.

### 3.4 Storage separation

Main message attachment bytes are stored in the filesystem under `FILES_DIR`; `files` stores their metadata and relationships. In-progress upload bytes are held under `TMP_DIR`.

The database also contains binary fields for profile/group avatars and encrypted TOTP seed material:

- `users.avatar_blob`
- `users.totp_secret_enc`
- `users.totp_pending_secret_enc`
- `join_requests.avatar_blob`
- `groups.avatar_blob`

**PG implication:** PostgreSQL migration must account for these values (`BYTEA` or an explicitly chosen alternative) while preserving the current attachment-file layout. Do not move upload storage into the database as part of PG-1.

## 4. Current schema inventory

A fresh database was initialized from the current schema and migration code in an isolated temporary directory. The resulting schema contains:

| Measure | Baseline |
|---|---:|
| Tables | 33 |
| Columns | 237 |
| Foreign-key constraints | 53 |
| Explicit indexes | 26 |
| Composite-primary-key tables | 11 |
| Single-column `INTEGER PRIMARY KEY` tables | 14 |
| BLOB columns | 5 |
| REAL columns | 1 |

SQLite reported version `3.46.1` in the audit environment. The initialized database reported `journal_mode=wal` and `foreign_keys=1`.

### 4.1 Tables by domain

**Identity, authentication and account preferences**

- `users`
- `join_requests`
- `sessions`
- `login_challenges`
- `totp_recovery_codes`
- `security_verification_grants`
- `user_settings`

**Groups, membership and privacy**

- `groups`
- `members`
- `group_member_events`
- `conversation_user_state`
- `privacy_exceptions`
- `blocked_users`

**Messaging, uploads and file approvals**

- `messages`
- `files`
- `uploads`
- `file_upload_approval_requests`
- `message_reactions` (legacy table retained in the schema)
- `message_stars`
- `message_reports`
- `message_user_deletions`
- `message_user_hidden`

**Polls**

- `polls`
- `poll_options`
- `poll_votes`

**Server configuration, rate limiting and security auditing**

- `server_settings`
- `rate_limit_buckets`
- `security_events`
- `security_audit_events`
- `security_audit_checkpoints`
- `security_audit_chain_state`
- `security_audit_alerts`
- `security_state`

### 4.2 Type and key characteristics

- Most timestamps are stored as Unix epoch integers rather than native timestamp columns.
- Boolean-like values are generally stored as `INTEGER` values with defaults and/or `CHECK` constraints.
- `rate_limit_buckets.tokens` uses `REAL`.
- Audit and security metadata such as `metadata_json` and `details_json` is stored as `TEXT` containing JSON.
- Five columns use `BLOB`, including avatar data and encrypted TOTP material.
- Several externally generated identifiers (file/upload/approval IDs and token hashes) are `TEXT` primary keys.
- Integer primary keys rely on SQLite's `INTEGER PRIMARY KEY` rowid behaviour; the schema does not use the explicit `AUTOINCREMENT` keyword.
- Eleven tables use composite primary keys, mainly association/state tables.
- The schema uses foreign-key actions such as `CASCADE` and `SET NULL`, along with `CHECK` and uniqueness constraints.

These semantics need deliberate PostgreSQL DDL decisions. They should not be mechanically translated by changing type names alone.

## 5. Runtime database dependency inventory

### 5.1 Central access pattern

Most runtime modules import `db()` from `app.db` directly or reach it through the `app.main` module alias (`core.db()`). The 24 modules using this pattern are:

- `app/audit.py`
- `app/auth_context.py`
- `app/chat_services.py`
- `app/lifecycle.py`
- `app/main.py`
- `app/middleware.py`
- `app/privacy.py`
- `app/rate_limit.py`
- `app/security_factors.py`
- `app/routes/account_lifecycle.py`
- `app/routes/account_profile.py`
- `app/routes/account_sessions.py`
- `app/routes/admin_accounts.py`
- `app/routes/admin_join_requests.py`
- `app/routes/admin_server.py`
- `app/routes/audit.py`
- `app/routes/auth.py`
- `app/routes/file_approvals.py`
- `app/routes/groups.py`
- `app/routes/messages.py`
- `app/routes/polls.py`
- `app/routes/security.py`
- `app/routes/uploads.py`
- `app/routes/websocket.py`

Static analysis found approximately 500 `.execute()` call expressions in application Python source. SQL is predominantly written inline in route/service functions; there is no ORM or comprehensive repository layer.

### 5.2 SQLite-specific constructs found

The following counts are source-scan counts in application Python files; they identify migration hotspots, not necessarily unique business operations:

| Construct | Occurrences | Main compatibility concern |
|---|---:|---|
| `BEGIN IMMEDIATE` | 31 | SQLite writer-reservation semantics; requires operation-by-operation PostgreSQL locking/atomicity design |
| `INSERT OR IGNORE` | 18 | Must be mapped to deliberate `ON CONFLICT DO NOTHING` targets/semantics |
| `INSERT OR REPLACE` | 3 | Must be reviewed; PostgreSQL `ON CONFLICT DO UPDATE` is not automatically equivalent to SQLite REPLACE |
| `.lastrowid` | 11 | Use PostgreSQL `RETURNING` and adapt call sites or cursor compatibility deliberately |
| `COLLATE NOCASE` | 12 | Case-insensitive comparisons and uniqueness need a defined PostgreSQL strategy |
| `PRAGMA` tokens | 22 | Includes per-connection foreign-key/WAL setup and schema introspection; not PostgreSQL SQL |
| `executescript()` | 1 | Schema execution/migration mechanism needs replacement |
| SQL `strftime()` calls | 5 | SQLite-specific date/time SQL needs explicit replacement |
| `?` markers in literal SQL passed to execute/executemany | 770 across 360 call sites | Psycopg uses `%s`-style placeholders; conversion must be SQL-aware, not a blind text replacement |
| Numeric-index row reads | 45 | Existing code uses SQLite Row's integer indexing as well as named-column access |

There are also SQLite-specific exception references (`sqlite3.IntegrityError`, `sqlite3.Error`) and connection/row type annotations.

### 5.3 Row and cursor compatibility

The application relies on both forms of row access:

- Named: `row["user_id"]`, `row["created_at"]`, `row.keys()`.
- Positional: `row[0]`, `row[1]`, including `fetchone()[0]` and list comprehensions over selected columns.

SQLite's `sqlite3.Row` supports both. A default Psycopg tuple row or ordinary `dict_row` does not provide the exact same contract. PG design must either provide a tested row adapter that preserves both access patterns or migrate all affected call sites to one standard representation. Do not assume `dict_row` is a drop-in replacement.

Cursor behaviour also matters: several inserts consume `.lastrowid`, while most code expects `.execute()` to return a cursor with `.rowcount`, `.fetchone()` and `.fetchall()`.

### 5.4 Transaction and concurrency hotspots

`BEGIN IMMEDIATE` is used in 15 runtime modules, including:

- `app/rate_limit.py`
- `app/lifecycle.py`
- `app/security_factors.py`
- `app/routes/file_approvals.py`
- `app/routes/audit.py`
- `app/routes/security.py`
- `app/routes/account_sessions.py`
- `app/routes/account_profile.py`
- `app/routes/auth.py`
- `app/routes/admin_join_requests.py`
- `app/routes/uploads.py`
- `app/routes/polls.py`
- `app/routes/account_lifecycle.py`
- `app/routes/groups.py`
- `app/routes/admin_accounts.py`

These operations protect sensitive state transitions (one-use approvals, rate-limit buckets, audit-chain append, TOTP replay counters, session changes, voting and account lifecycle). They require an explicit PostgreSQL concurrency design using row locks, unique constraints, conditional updates or other appropriate transaction patterns. Replacing every occurrence with `BEGIN` would be unsafe.

## 6. Direct SQLite coupling outside the central connection helper

The following are specific future migration tasks:

1. **`app/security_factors.py`** — annotates parameters as `core.sqlite3.Connection`; it also opens an independent `core.sqlite3.connect(core.DB_PATH)` connection and runs `PRAGMA table_info(users)` to protect the TOTP key from silent regeneration when encrypted TOTP seeds exist. This is a true bypass of `app.db` and needs a backend-neutral database inspection/health API before PostgreSQL can be selected.
2. **`app/main.py`** — imports `sqlite3` and exposes it through the `core` module namespace used by security/privacy modules. It also imports `DB_PATH` from configuration.
3. **`app/privacy.py`** — uses `core.sqlite3.Connection` and `core.sqlite3.Row` type annotations.
4. **`app/sql.py`** — types `update_allowlisted_row` as `sqlite3.Connection` and emits qmark placeholders.
5. **`app/routes/groups.py` and `app/routes/admin_join_requests.py`** — catch `core.sqlite3.IntegrityError` for uniqueness/integrity failures.
6. **`tools/recover_admin_2fa.py`** — checks `DB_PATH.is_file()` and catches `sqlite3.Error`. Its SQL access otherwise uses the shared `db()` context, so the file-existence guard and exception mapping are the backend-specific parts.
7. **`run.py`** — imports `sqlite3` (the import is not otherwise referenced in this file); bootstrap account/group creation uses `.lastrowid` through the shared database connection.

## 7. Schema and migration mechanism

The schema is currently a large `SCHEMA` SQL string in `app/db.py`, executed with `conn.executescript(SCHEMA)`.

After that, `init_db()` performs forward-only additive changes inline:

- Reads table metadata using `PRAGMA table_info(...)`.
- Adds missing columns with `ALTER TABLE ... ADD COLUMN`.
- Creates indexes with `CREATE INDEX IF NOT EXISTS`.
- Backfills values and seeds defaults.
- Commits the migration work.

There is no dedicated schema-version ledger or standalone versioned migration directory in this baseline. The current strategy is idempotent/additive column checks at startup, not a numbered migration framework.

**PG implication:** PostgreSQL needs a versioned migration runner and a migration history table. It should not attempt to run the SQLite `SCHEMA` string or `PRAGMA`-based migration logic.

## 8. Dependencies and current deployment assumptions

`requirements.txt` does not currently include:

- Psycopg 3 (`psycopg`)
- Psycopg connection pool (`psycopg_pool`)
- `asyncpg`
- SQLAlchemy / SQLModel
- Alembic

The project currently has no declared ORM or database migration framework. PG-1 should remain lightweight and avoid introducing an ORM solely to abstract connections.

The current launcher is Windows-friendly and also has `start.sh`. The database file is local to `DATA_DIR`; there is no PostgreSQL service installer, database provisioning script or remote database configuration in this baseline.

## 9. Test baseline

Pytest collected **200 tests**.

The following focused baseline groups were executed:

| Test group | Result |
|---|---:|
| `test_03_server_uploads.py`, `test_05_rate_limits.py`, `test_13_polls.py`, `test_14_security_audit.py`, `test_17_file_upload_approvals.py` | 40 passed |
| `test_01_accounts.py`, `test_04_sessions.py`, `test_06_admin_2fa.py`, `test_08_host_csrf.py`, `test_09_first_run_setup.py` | 48 passed |
| `test_02_messaging.py`, `test_12_account_controls.py`, `test_15_media_library.py`, `test_16_conversation_actions.py` | 32 passed, 2 failed |
| `test_07_security_hygiene.py`, `test_11_sidebar_layout.py` | 12 passed |
| `test_10_static_delivery.py` | 4 passed, 1 failed |

Across these targeted groups: **136 passed, 3 failed**.

The observed baseline failures are:

1. `test_02_messaging.py::test_moderated_message_notice_cannot_be_deleted_again` — the test's `alice` login receives HTTP 401 instead of 200. This also fails when `test_02_messaging.py` is run by itself.
2. `test_16_conversation_actions.py::test_mobile_bottom_navigation_uses_five_equal_columns_and_chat_actions_are_wired` — the assertion expects an older CSS asset-version string or a specific CSS text occurrence that does not match the current page/assets.
3. `test_10_static_delivery.py::test_homepage_links_split_stylesheets_directly_in_cascade_order` — the test expects stylesheet URL/version strings that are not present in the current homepage HTML.

The 61 tests in `tests/test_api.py` were not part of the targeted batches. A full-suite attempt did not complete within the execution window. PG work must not hide or silently redefine these pre-existing test conditions; the baseline should be recorded and any changed results compared against it.

## 10. PG-1 design implications and recommendations

Based on this inventory, the PG-1 abstraction should:

1. Preserve `app.db` as the stable compatibility facade initially.
2. Prefer `XACIONACHAT_DATA`, retain `XACIONA_DATA` compatibility, and deprecate the older `OFFICECHAT_DATA` alias without silently relocating existing installations.
3. Separate `DATA_DIR` (application files/keys) from the selected database location/DSN.
4. Introduce typed backend configuration and explicit backend selection; an unsupported PostgreSQL selection must fail clearly rather than silently falling back to SQLite.
5. Keep SQLite connection-per-context semantics in PG-1; do not add a pool to SQLite.
6. Define a small connection/transaction contract based on actual usages (`execute`, `executemany`, `fetchone`, `fetchall`, `rowcount`, commit/rollback/close), not a large generic ORM-like layer.
7. Decide and test the row compatibility strategy before using Psycopg: either preserve both integer and named row indexing or migrate all positional call sites deliberately.
8. Inventory/centralize integrity-error handling rather than allowing SQLite exception classes to leak to route modules.
9. Identify and remove direct connection bypasses, especially the TOTP-key probe, only after a backend-neutral equivalent exists.
10. Treat each `BEGIN IMMEDIATE` use as a separate concurrency review; do not apply a mechanical transaction rewrite.
11. Create a versioned migration system in a later PG phase; do not conflate it with this inventory-only phase.
12. Preserve SQLite as the active backend until PostgreSQL connection, schema, feature parity and migration tooling are implemented and tested.

## 11. Out of scope for PG-1.1

This phase has not:

- Added a database abstraction package.
- Changed `app/db.py` or any runtime source file.
- Added Psycopg or any database dependency.
- Changed startup behaviour.
- Changed `start.bat` or `start.sh`.
- Created a PostgreSQL server/database/user.
- Migrated or modified any live database.
- Changed any security layer or application workflow.

## 12. Definition of done

- [x] Latest available project package identified and fingerprinted.
- [x] Runtime database connection lifecycle inspected.
- [x] Schema and migration strategy inspected.
- [x] Tables, columns, indexes and foreign keys inventoried.
- [x] SQLite-specific SQL and APIs inventoried.
- [x] Direct SQLite bypasses inventoried.
- [x] Startup and offline tools reviewed.
- [x] Database-related tests collected and baseline groups executed.
- [x] Existing baseline test failures documented.
- [x] No application source or runtime behaviour changed.

**PG-1.1 conclusion:** XACIONA has a useful central `app.db` seam, but its connection type, row semantics, transaction assumptions, SQL dialect and migrations remain SQLite-specific. PG-1.2 should therefore begin with a narrowly scoped configuration model while leaving SQLite as the only supported backend.

## PG-1 progress update (8 December 2026)

The inventory above records the PG-1.1 baseline. Subsequent PG-1 work has
introduced centralized configuration, backend protocols and errors, and a
managed SQLite backend. PG-1.5 delegates schema execution and table metadata
inspection to the backend, adds explicit initialization/readiness APIs, and
ensures backend resources are cleaned up during shutdown or partial startup
failure. The historical counts and dependency observations above describe the
PG-1.1 baseline and have not been silently recalculated to imply that all
SQLite-specific application SQL has been made portable.

PG-1 is complete as an architectural preparation phase only. `app/db.py`
remains the compatibility facade; SQLite connection creation, transaction
management, schema-script execution and table introspection are owned by the
SQLite backend. SQLite DDL and additive migrations are separated into
backend-specific modules. Initialization verifies database health, and the CLI
launcher/FastAPI lifespan close backend resources correctly.

SQLite remains the sole operational backend. Its schema and migration SQL,
transaction-locking semantics, SQL dialect, generated-ID usage and many direct
SQLite SQL statements in service modules still require dedicated PostgreSQL
implementation work in subsequent PG phases. No PostgreSQL driver, server,
schema or data migration is part of PG-1.


## PG-1 follow-up: migration-ledger implementation

The inventory above remains the historical PG-1.1 baseline. PG-1.7 adds a
SQLite-only version ledger in `app/database/backends/sqlite_migrations.py`.
Existing pre-ledger databases are adopted through a one-time legacy baseline
record (`0001`) after the established idempotent schema/backfill routine
succeeds. Future SQLite schema changes must be registered as new ordered
versions; applied migrations are checksum-verified and run in savepoints so a
failed migration is rolled back and remains pending. The original inventory
findings about SQLite-specific SQL and PostgreSQL adaptation remain applicable.
