# PG-3.8 — PostgreSQL application startup adapter

**Patch date:** 2026-12-13  
**Scope:** Make the existing application database facade start safely with the PostgreSQL runtime role `xaciona_app`. This patch does not switch the normal XACIONA launcher or production traffic to PostgreSQL.

## Why this change is needed

The PG-3.7 permission split intentionally denies `xaciona_app` every privilege on `xaciona.xaciona_schema_migrations`. The prior application startup path called `PostgreSQLBackend.initialize_schema()`, which is deliberately restricted to `xaciona_migrator` and the owner role. The PostgreSQL schema validator also used `information_schema.columns`; PostgreSQL filters that view according to the privileges of the querying role, so a runtime role denied access to the migration ledger cannot use that view to verify the complete schema inventory.

The PG-3.8 adapter therefore separates **application schema validation** from **schema creation and migration**:

- `xaciona_app` performs read-only startup validation against PostgreSQL catalog metadata.
- `xaciona_migrator` remains the only login role used by the controlled migration workflow and can assume `xaciona_owner` through the already-tested `SET ROLE` path.
- The PostgreSQL application startup path does not execute DDL, inspect migration history, or apply migrations.
- SQLite continues to use its existing schema initialization and migration path.

## Code changes

### `app/database/backends/postgresql_schema.py`

The read-only schema validator now reads relation/column/index metadata from `pg_catalog.pg_class`, `pg_catalog.pg_namespace`, `pg_catalog.pg_attribute`, and `pg_catalog.pg_index`. These catalog reads allow the runtime role to validate that the protected migration-ledger relation exists without granting it SELECT on that relation.

### `app/database/backends/postgresql.py`

Adds `initialize_application(connection)`, which only accepts the `xaciona_app` configuration and calls the read-only schema validator. The existing `initialize_schema()` and migration-status operations remain restricted to `xaciona_migrator`.

The pool-backed health check now commits its successful `SELECT 1` transaction and rolls back on error before returning the connection lease, avoiding routine rollback-on-return log messages.

### `app/db.py`

`initialize_database()` now selects the PostgreSQL application validation hook when the backend exposes it. SQLite still calls the existing schema/migration initialization path. The stable application-facing `db()` facade remains unchanged.

### `run.py`

The first-run administrator and General group inserts now explicitly request `RETURNING id`. The PostgreSQL compatibility adapter requires that marker to expose the inserted identifier; the SQLite adapter removes the marker for SQLite compatibility. These statements are only invoked during first-run setup and must still be tested against the real application flow after account data migration and cutover planning.

### Tests and project context

Focused startup, schema validation, connection health, and PostgreSQL compatibility tests were extended. `codex.md` records the new source review and PG-3.8 status.

## PG-3.8 safe acceptance test

Run `Test-XACIONA-PG38-Application-Integration.ps1` from the XACIONA project root after installing this patch. It:

1. Loads the existing CurrentUser DPAPI-protected `xaciona_app` credential.
2. selects PostgreSQL as the backend in the child process only;
3. calls `app.db.initialize_database()` and the application health check;
4. confirms `current_schema()` resolves to `xaciona`;
5. performs bounded SELECT/count probes on representative application tables;
6. confirms `xaciona_app` cannot read the migration ledger or create a schema object (the DDL probe is rolled back to a savepoint);
7. confirms the effective poll routes and exercises `/healthz`.

The verifier does not enter the full FastAPI lifespan. The lifespan also initializes audit-chain and rate-limit state. Those writes must be handled deliberately as part of the data-migration and cutover plan, rather than being created prematurely in the still-empty PostgreSQL target. The first-run setup-status endpoint is only queried when the destination has zero users; in that state its handler does not set the bootstrap-completed marker.

## Not included / safety boundaries

- Does not edit `start.bat`, `start.sh`, or the Windows bootstrap launcher.
- Does not change the default backend (`sqlite`) or production startup configuration.
- Does not import SQLite data or modify either database's application rows.
- Does not apply migrations, execute DDL as the application role, or change PostgreSQL grants.
- Does not claim PG-3.9, PG-4, PG-9, backup/restore, regression, or production cutover acceptance.

Keep SQLite active. PG-3.8 should be marked accepted only after the patch is installed on the Windows host and the read-only acceptance verifier passes there. Full lifespan, representative authenticated workflows, and PostgreSQL data import remain later acceptance work.

## Current known follow-up

PG-3.7 granted CRUD on all 33 non-ledger tables, including security-sensitive state tables, and default CRUD privileges for future owner-created tables. This is functional least-privilege debt: review actual SQL access needs and narrow sensitive-table grants/defaults before production cutover. Do not remove the present grants ad hoc before that access review and tests.
