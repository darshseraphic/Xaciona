# XACIONA PG-3.2 integration report

## Scope

This integration completes the PG-3.2 manager-to-backend wiring and validates
that the existing XACIONA database contracts are implemented by the
Psycopg 3 adapter. It does not implement the PostgreSQL schema, migration
runner, application SQL conversion, connection pool, or data migration.

## Integration findings

- `app/database/manager.py` already selected `PostgreSQLBackend` for
  `DatabaseSettings.backend == "postgresql"`. This was verified and is now
  covered by a regression test; no manager source edit was needed because the
  uploaded manager already contained the correct factory route.
- `app/database/__init__.py` exposes the PostgreSQL backend without eagerly
  importing Psycopg. The driver is loaded only when the PostgreSQL backend
  makes a connection.
- `app/db.py` routes the existing application facade (`db()`, initialization,
  health check, and backend selection) through the shared manager.
- PostgreSQL transactions use a physical connection per scope, commit on
  success, roll back on exceptions, and close deterministically. Pooling stays
  deferred to PG-3.6.
- Row iteration now follows `sqlite3.Row` value iteration semantics while
  retaining positional and named lookup.
- The PostgreSQL adapter provides qmark parameter conversion, cursor/row
  wrappers, table-column introspection, search-path validation, schema-script
  execution, health checks, and backend-neutral error registration.
- PostgreSQL `lastrowid` is intentionally `None`. Application call sites that
  rely on `.lastrowid` still require PG-3.5 conversion to `INSERT ... RETURNING`.

## Offline verification

`tests/test_pg32_database_integration.py` uses a fake Psycopg driver to verify
manager selection/caching, runtime protocol compatibility, row semantics,
parameter binding, executemany, table introspection, commit/rollback/close,
health checks, error normalization, the default SQLite selection, and the
intentional schema-initialization gate.

These offline tests do not establish connectivity to a real PostgreSQL server.

## Production activation gate

Production PostgreSQL activation is **not safe or supported at PG-3.2**.
The current application still contains SQLite-specific operations including
`BEGIN IMMEDIATE`, `INSERT OR IGNORE`, `INSERT OR REPLACE`, `COLLATE NOCASE`,
and `.lastrowid` dependencies. The PostgreSQL schema and versioned migration
runner are also deferred to PG-3.3/PG-3.4. Selecting PostgreSQL therefore
continues to fail closed during startup instead of silently starting against
an incomplete schema.

Production activation requires at least:

1. PG-3.3 PostgreSQL schema.
2. PG-3.4 versioned PostgreSQL migration engine.
3. PG-3.5 SQL and generated-ID compatibility across application services.
4. PG-3.7 application/migrator permissions.
5. PG-3.8 application integration verification.
6. PG-3.9 real PostgreSQL runtime tests.
7. Full regression, backup, rollback, and cutover checks under PG-10.

No frontend files, API routes, authentication workflows, or Security Layer
implementations are modified by this PG-3.2 integration.
