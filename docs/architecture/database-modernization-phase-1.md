# XACIONA Database Modernization — PG-1 Completion

**Phase:** PG-1 — Database Architecture and Configuration Abstraction
**Status:** Completed
**Active backend:** SQLite only
**PostgreSQL connectivity:** Not implemented in PG-1

## Purpose

PG-1 establishes a controlled boundary between XACIONA application services and
the database driver. It prepares the codebase for incremental PostgreSQL work
while preserving the existing SQLite installation and application behaviour.
It is an architecture-preparation phase, not a PostgreSQL migration.

## Subphase status

| Subphase | Scope | Status |
|---|---|---|
| PG-1.1 | Baseline code and database dependency inventory | Complete |
| PG-1.2 | Centralized database configuration | Complete |
| PG-1.3 | Backend contracts and error abstraction | Complete |
| PG-1.4 | SQLite backend integration | Complete |
| PG-1.5 | Compatibility facade and startup integration | Complete |
| PG-1.6 | Regression validation and final review | Complete |
| PG-1.7 | Migration ledger and PostgreSQL configuration finalization | Complete |

## Implemented architecture

- `app/database/config.py` owns immutable database settings, including typed
  PostgreSQL host, port, database, user, password, SSL-mode and pool settings.
  PostgreSQL values are validated but are not used to establish connections in
  PG-1; the backend manager rejects PostgreSQL until it is fully implemented.
- `XACIONACHAT_DATA` is the preferred application data-directory setting.
- `XACIONA_DATA` remains a compatibility alias.
- `OFFICECHAT_DATA` remains a deprecated fallback so older installations do
  not silently switch data directories.
- `app/database/contracts.py` defines structural contracts for rows, cursors,
  connections, transactions and database backends.
- `app/database/errors.py` provides backend-neutral error types and driver
  exception classification.
- `app/database/backends/sqlite.py` owns SQLite connection creation, per-
  connection foreign-key enforcement, WAL preparation, schema-script execution,
  table metadata inspection and transaction lifecycle.
- `app/database/backends/sqlite_migrations.py` adopts the current schema as
  migration `0001`, records applied migration versions and SHA-256 checksums in
  `xaciona_schema_migrations`, reports applied/pending status, and provides
  savepoint-protected execution for future incremental SQLite migrations.
- `app/database/manager.py` selects and caches the active backend and provides
  health-check and shutdown hooks.
- `app/db.py` remains the compatibility facade for existing application code.

## Startup and lifecycle

`initialize_database()` creates the data, files and temporary-upload directories,
executes the current SQLite schema and additive migrations through the backend,
and checks database health before startup proceeds. `init_db()` remains as a
backward-compatible alias. The CLI launcher initializes the database before
first-run administrator creation. The FastAPI lifespan repeats the idempotent
initialization so direct ASGI startup is supported. Backend resources are closed
on shutdown and partial startup failure.

The existing database path and filename remain unchanged: `data/officechat.db`
by default. `XACIONACHAT_DATA` selects the directory containing this database
and the application's uploaded files, temporary data and local security keys.

## What PG-1 does not implement

- No PostgreSQL server installation or service management.
- No Psycopg dependency, PostgreSQL connectivity or PostgreSQL connection pool.
- No PostgreSQL schema or PostgreSQL-specific migration executor. The shared
  configuration is in place, and the SQLite migration ledger establishes the
  versioning convention; a PostgreSQL dialect-specific runner remains future
  work because its DDL and parameter conventions must be independently tested.
- No SQLite-to-PostgreSQL data transfer.
- No dual-write mode.
- No change to user-facing UI, messaging, groups, polls or file workflows.
- No change to Security Layers 1–7 policy or enforcement.

The SQL used by current application services and the current schema migrations
remain SQLite-oriented. Backend contracts do not make those SQL statements
portable by themselves. Each PostgreSQL phase must adapt SQL semantics,
transactions, generated IDs, collations, constraints and migration DDL with
targeted tests.

## PG-1.5 compatibility and startup integration

- `app/db.py` remains the stable facade for existing imports (`db`, `init_db`,
  and `get_database_backend`).
- `initialize_database()` is the explicit startup API; `init_db()` delegates
  to it for backward compatibility.
- `database_health_check()` and `close_database_backend()` are exposed through
  the facade for readiness checks and backend lifecycle management.
- Schema-script execution and table-column inspection are delegated to the
  backend. SQLite `executescript()` and `PRAGMA table_info` no longer appear in
  the application-facing `app/db.py` migration routine.
- SQLite schema DDL and forward-only migrations are separated into
  `app/database/backends/sqlite_schema.py` and
  `app/database/backends/sqlite_migrations.py`.
- The first migration-ledger adoption creates only the internal
  `xaciona_schema_migrations` table and records the pre-ledger schema as
  version `0001`. The established additive schema/backfill routine is retained
  as an idempotent baseline and is skipped after its successful ledger record.
- Future registered SQLite migrations use a savepoint for the schema/data
  changes and their ledger row. A failed migration rolls back its work and
  remains pending for a safe retry. Applied migration checksums are checked to
  prevent editing an already-applied migration in place.
- `get_sqlite_migration_status()` and the `app.db.get_database_migration_status()`
  facade report applied versions, pending versions and the current schema
  version without applying migrations.
- Initialization verifies database health after applying schema and
  migrations. Driver errors are wrapped in a `DatabaseInitializationError`
  with the original exception retained for diagnostics.
- `run.py` initializes the database before first-run administrator setup and
  emits a clear startup error if initialization fails.
- The FastAPI lifespan repeats the idempotent initializer for direct ASGI
  startup and closes backend resources on normal shutdown or partial startup
  failure.

## PG-1.6 validation and final review

Validation performed against the completed PG-1 worktree:

- Python compilation: passed.
- Database configuration, contracts, manager, startup, SQLite backend and
  migration-ledger tests: **76 passed**.
- Account, upload, rate-limit, administrator 2FA, security hygiene, Host/CSRF,
  first-run setup, account controls, polls, audit, media and file-approval
  suites: **100 passed**.
- Messaging suite: **9 passed**; one Alice login-fixture test receives HTTP
  401. That exact test also fails against the pre-PG-1 Git baseline
  (`debe414`).
- Session suite: **11 passed** with the sequence-sensitive WebSocket rotation
  case excluded; that excluded case also passed when run alone.
- Static-delivery, sidebar navigation and conversation-action suites:
  **15 passed**; two static-asset version assertions fail because their
  expected cache identifiers do not match the current homepage. Both failures
  also reproduce against the pre-PG-1 Git baseline (`debe414`).
- The first test in `tests/test_api.py` passes, but its module-scoped
  administrator fixture then receives HTTP 403 during first-run setup. The
  same setup failure reproduces against the pre-PG-1 Git baseline (`debe414`).
- A full aggregate pytest run did not complete within the execution window;
  this is not reported as a fully green full-suite run.

The pre-existing authentication, static-asset and aggregate API fixture
failures were not changed as part of PG-1. The legacy-attachment migration test
was updated to remove the migration ledger when it simulates a pre-ledger
installation, so it now exercises the intended legacy-baseline adoption path.

## Data-safety requirements

- Do not delete or recreate an existing `data/officechat.db`.
- Do not regenerate `totp.key`, `rate_limit.key` or `audit.key` as part of PG-1.
- Keep uploaded files and key material in the configured data directory.
- Do not select PostgreSQL until a working PostgreSQL backend is implemented;
  unsupported backend selection must fail explicitly, never silently fall back.

## PG-1.7: Migration ledger and PostgreSQL configuration finalization

- PostgreSQL configuration now accepts both `XACIONA_DB_*` and conventional
  `DATABASE_*` environment variable names, with XACIONA-prefixed values taking
  precedence. Port, pool-size, database-name and SSL-mode values are validated.
- Configuration does not imply PostgreSQL runtime support. The backend manager
  still rejects PostgreSQL with an explicit error, and SQLite remains the sole
  active backend.
- A pre-ledger SQLite database is adopted as version `0001` only after the
  existing idempotent schema and additive migration routine succeeds. The
  migration ledger does not reset the database or delete application records.
- The ledger stores migration version, name, checksum, applied timestamp and
  execution duration. A checksum/name mismatch or unknown applied version
  stops initialization rather than guessing how to repair schema history.
- Future SQLite migrations run in savepoints with their ledger record; failed
  work is rolled back and can be retried. The legacy baseline remains
  retryable because SQLite's existing schema-script API commits internally.
- Focused tests cover fresh initialization, adoption of an existing database,
  idempotency, status reporting, duplicate/out-of-order versions, checksum
  drift, unknown versions and interrupted-migration retry.

## Final completion boundary

PG-1 is complete as an architectural preparation phase when the focused tests
pass and the reviewed code is committed. This does **not** mean PostgreSQL is
operational or that application SQL is portable. The next phase must implement
a real Psycopg 3 backend, PostgreSQL-specific migration DDL, row/parameter
compatibility and targeted feature tests before the backend can be selected.
