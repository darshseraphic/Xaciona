# Database Backend Contracts

## Purpose

PG-1.3 defines the backend-neutral contracts and error classifications that
future XACIONA database implementations must follow. SQLite remains the only
supported runtime backend in this phase. No PostgreSQL connection code or data
migration is introduced here.

## Contracts

`app/database/contracts.py` defines structural protocols:

- `DatabaseRow`: named and positional row access, plus `keys()`.
- `DatabaseCursor`: row count, generated ID compatibility, and row fetching.
- `DatabaseConnection`: bound-parameter execution, batch execution, commit,
  rollback, and close.
- `DatabaseTransaction`: a context-managed atomic connection scope.
- `DatabaseBackend`: backend identity, connection creation, transaction
  creation, preparation, schema-script execution, table introspection, health
  checks, and lifecycle close.

The common connection contract intentionally excludes SQLite-specific schema
operations such as `executescript()`. The backend owns these operations through
`execute_schema_script()` and `table_columns()`. This keeps SQLite-specific
connection methods and PRAGMA statements out of `app/db.py`; each future backend
will supply its own schema execution and metadata implementation.

The existing application still receives native SQLite connections through
`app.db.db()`. These connections structurally satisfy the common connection
contract. This phase does not wrap or replace native connections.

## Row compatibility

Existing application code reads rows using both `row["column"]` and
`row[index]`, and occasionally calls `row.keys()`. The `DatabaseRow` contract
preserves those requirements. A future PostgreSQL backend must provide a row
factory/adapter with the same behaviour before it is enabled.

## Error abstraction

`app/database/errors.py` defines backend-neutral error classes:

- `DatabaseError`
- `DatabaseConfigurationError`
- `DatabaseIntegrityError`
- `DatabaseOperationalError`
- `DatabaseConnectionError`
- `DatabaseProgrammingError`
- `DatabaseTransactionError`

`normalize_database_error()` classifies known driver exceptions while retaining
the original exception in `error.original`. Unknown exceptions return `None`
and must be re-raised unchanged. `is_database_integrity_error()` supports
application conflict handling without importing a concrete driver type.

Future backends register their driver exception classes with
`register_database_driver_errors()`. Psycopg is not imported or installed by
PG-1.3.

## Application integration

Application helper annotations in `privacy.py`, `security_factors.py`, and
`sql.py` now use the connection/row protocols. The common database context
manager in `app/db.py` advertises the connection contract while continuing to
yield a native SQLite connection.

The username/group uniqueness conflict handlers use the backend-neutral
integrity classifier. No SQL statements or transaction semantics were changed.

## Explicitly deferred

- PostgreSQL implementation and connection pooling.
- Driver-specific connection wrappers.
- Translation/wrapping of all runtime driver errors at the connection boundary.
- Removal of SQLite-specific SQL and `PRAGMA` operations.
- Replacing `lastrowid` call sites with explicit generated-ID helpers.
- Moving the remaining direct SQLite TOTP-key probe behind the backend.
- Database migration runner and schema portability work.

These items are intentionally assigned to later PG phases so that PG-1.3 does
not change current SQLite behaviour or introduce an incomplete PostgreSQL path.

## PG-1.4: SQLite backend integration

`app/database/backends/sqlite.py` now implements the `DatabaseBackend`
contract. It owns SQLite connection creation and transaction scope management,
and preserves the current connection invariants:

- `sqlite3.Row` row factory, including named and positional row access.
- `PRAGMA foreign_keys=ON` on every connection.
- The configured SQLite connection timeout.
- WAL journal mode during database initialization.
- Native SQLite cursor behaviour, including `rowcount` and `lastrowid`.

`app/database/manager.py` selects and caches the configured backend. The
manager exposes a health check and a shutdown hook. SQLite has no persistent
pool to close, so its `close()` is intentionally a no-op; the hook is present
for the future PostgreSQL pool lifecycle.

The SQLite backend also owns the safe table-column inspection used by the TOTP
key-protection check. This removes the direct `sqlite3.connect()` bypass from
`security_factors.py`; that check now obtains a managed application connection.

`app/db.py` remains the compatibility facade. Existing imports such as
`from app.db import db, init_db` continue to work. Its `db()` context delegates
transaction scope to the selected backend while retaining commit-on-success,
rollback-on-failure and deterministic connection cleanup. The schema is stored in `app/database/backends/sqlite_schema.py`, and
versioned, backend-specific migrations are managed in
`app/database/backends/sqlite_migrations.py`. The compatibility facade remains
stable for application callers.

The FastAPI lifespan closes backend-owned resources during shutdown. This is
currently a no-op for SQLite and will close a PostgreSQL connection pool when
that backend is introduced.

No PostgreSQL driver, connection pool, schema, or data migration is added by
PG-1.4. SQLite remains the only supported backend.

## PG-1.5: Compatibility facade and startup integration

`app/db.py` remains the stable application-facing facade. Existing imports of
`db`, `init_db`, and `get_database_backend` remain supported. The facade also
exposes `initialize_database()`, `database_health_check()`, and
`close_database_backend()` for explicit startup, readiness verification and
resource cleanup. `init_db()` delegates to `initialize_database()` for
backward compatibility.

Schema script execution and table-column inspection are delegated to the
selected backend. The current schema and additive migration SQL are still
SQLite-specific; PostgreSQL will require its own schema/migration implementation
in a later phase. The SQLite migration ledger records versions and checksums,
with savepoint-protected application of future migrations. Database initialization performs a post-migration health
check and raises a normalized `DatabaseInitializationError` when startup
initialization cannot complete.

The `run.py` launcher initializes the database and reports a clear startup
error before attempting first-run administrator setup. The FastAPI lifespan
repeats the idempotent initialization so direct ASGI/Uvicorn deployments also
initialize the database before accepting traffic. Backend resources are closed
on normal shutdown and when lifespan startup fails part-way through.

The launcher and lifespan use the same centralized database backend selection.
No credentials or connection secrets are emitted in startup logs. SQLite
remains the only supported operational backend.

## PG-1.6 final contract review

The current SQLite DDL has been separated from the application facade into
`app/database/backends/sqlite_schema.py`, and the forward-only SQLite
migrations are in `app/database/backends/sqlite_migrations.py`. The facade
continues to expose `SCHEMA` and `_initialize_schema_and_migrations` for
backward compatibility with existing tests/tools, while delegating actual work
to the SQLite migration module. The backend contract owns schema-script
execution and table-column inspection; the connection protocol does not expose
`executescript()` or driver-specific metadata commands.

This separation is an architectural boundary, not SQL portability: the schema
and migration statements remain SQLite dialect and require an independently
implemented PostgreSQL schema/migration set before PostgreSQL can be selected.

## PG-1.7 PostgreSQL configuration and migration ledger

`DatabaseSettings` includes validated PostgreSQL connection and pool settings
without importing Psycopg or activating a PostgreSQL backend. The current
manager intentionally raises an explicit configuration error when the
PostgreSQL backend is selected.

The SQLite migration module adopts the pre-ledger schema as baseline version
`0001` and stores migration metadata in `xaciona_schema_migrations`. It checks
checksums and unknown versions, exposes migration status, and uses savepoints
for subsequent migrations. The legacy baseline uses the existing idempotent
schema and backfill operations because SQLite's `executescript()` commits
internally. PostgreSQL must receive an independently implemented migration
runner with driver-appropriate parameter binding and DDL semantics.
