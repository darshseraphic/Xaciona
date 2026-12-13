# XACIONA PG-3.4 and PG-3.5 implementation report

## Delivery status

This implementation package adds the PostgreSQL migration engine and the first reviewed PostgreSQL SQL-compatibility pass. It is integrated into the supplied XACIONA source tree. **The migration runner has not yet been executed against Darshanvici's live Windows PostgreSQL service from this build environment.** The Windows host must run the included DPAPI wrapper and return its migration result before PG-3.4 is marked deployed.

## PG-3.4 — Versioned PostgreSQL migration engine

New module: `app/database/backends/postgresql_migrations.py`.

- Introduces immutable `PostgreSQLMigration`, `PostgreSQLMigrationRecord`, and `PostgreSQLMigrationStatus` models.
- Reuses the existing `xaciona.xaciona_schema_migrations` ledger created by PG-3.3. It refuses to create a missing ledger or silently adapt an incompatible ledger.
- Registers migration `0001` (`postgresql_pg33_application_schema_baseline`) as a one-time baseline for the already-deployed PG-3.3 schema.
- The baseline checksum is SHA-256 of the exact `postgresql_schema.sql` content. It matches the checksum reported by the PG-3.3 deployment: `641f6278c9d337d666b83055910b2e7ed57280c7789407b831886a274432dfeb`.
- Migration `0001` validates the required PG-3.3 tables, columns, and indexes before writing the baseline ledger record. It does not rerun the DDL, drop or truncate objects, or import rows.
- Detects duplicate/out-of-order registry entries, unknown applied versions, incompatible ledger structure, and migration name/checksum drift.
- Serializes migration runners with a transaction-scoped PostgreSQL advisory lock.
- Requires `session_user = xaciona_migrator`, then executes migration work under `SET LOCAL ROLE xaciona_owner`.
- Each migration and its ledger insert execute in the surrounding transaction with a per-migration savepoint. The registry currently permits transactional migrations only; nontransactional entries fail closed.
- The normal `xaciona_app` role cannot run migrations or inspect migration history.

New Windows wrapper: `scripts/database/windows/apply-postgresql-migrations.ps1`.

- Retrieves the already-provisioned `xaciona_migrator` credential using Windows DPAPI `CurrentUser` protection.
- Restricts the endpoint to loopback (`127.0.0.1` or `::1`) and validates the database identifier before setting connection environment variables.
- Launches the project's virtual-environment Python CLI and restores previous process environment values in `finally`.
- Does not print credentials or put the password in the process command line.

For the user's current PG-3.3 database, the first invocation is expected to record exactly one ledger row: version `0001`. Subsequent runs should be idempotent and report `UpToDate` with the same one applied version.

## PG-3.5 — SQLite/PostgreSQL SQL compatibility

New module: `app/database/backends/postgresql_sql.py`. The PostgreSQL connection adapter imports and applies this SQL-aware translator. The SQL lexer leaves quoted strings, quoted identifiers, comments, and dollar-quoted bodies intact.

| Existing SQLite pattern | PostgreSQL treatment |
|---|---|
| `?` positional parameters | SQL-aware conversion to Psycopg `%s` placeholders remains in place. |
| `BEGIN IMMEDIATE` | Mapped to a transaction-scoped advisory lock for the application paths that explicitly request immediate-write serialization. |
| `INSERT OR IGNORE` | Mapped to `INSERT ... ON CONFLICT DO NOTHING` for the inventoried duplicate-suppression call sites. |
| `COLLATE NOCASE` | Mapped to ASCII-only `translate()` folding followed by `COLLATE "C"`, matching SQLite's ASCII NOCASE sort behavior. |
| Case-insensitive usernames | Explicit `lower(username)=lower(?)` comparisons are used at audited call sites; PG-3.3 has unique `lower(username)` indexes. Username validation is ASCII-limited. |
| `LIKE` | No global rewrite. PostgreSQL audit search explicitly folds ASCII text and pattern with `translate()`; MIME filters already lowercase the MIME value. |
| `.lastrowid` | Shared INSERTs that consume generated IDs carry `RETURNING id`. PostgreSQL buffers that returned row so `.lastrowid`, `fetchone()`, and `fetchall()` remain coherent. SQLite's backend-specific connection subclass strips this PostgreSQL marker before native execution, preserving SQLite `cursor.lastrowid` and avoiding an unfinished SQLite RETURNING statement at commit. |
| `INSERT OR REPLACE` | Not automatically translated. Three inventoried runtime call sites were rewritten as explicit `ON CONFLICT ... DO UPDATE`; any future unreviewed `INSERT OR REPLACE` fails closed. |
| `rowid` | Application runtime dependencies were removed: rate-limit cleanup uses its `(scope, key_hash)` key, and group-admin succession uses stable user ID ordering. |
| SQLite PRAGMA/schema functions | Remain confined to SQLite backend/migration code and are not used by the PostgreSQL runner. |

### Semantics requiring explicit regression coverage

1. SQLite `BEGIN IMMEDIATE` reserved a database-wide writer slot. PostgreSQL serializes the XACIONA code paths that explicitly request this behavior using a shared transaction advisory lock. PG-3.9 should run real multi-connection tests for rate-limit updates, TOTP replay protection, one-use grants, bootstrap, poll voting, and audit-chain append.
2. SQLite `INSERT OR IGNORE` may suppress NOT NULL/CHECK violations in cases where PostgreSQL `ON CONFLICT DO NOTHING` only suppresses unique/exclusion conflicts. The inventoried calls currently provide validated values; future uses must review target constraints.
3. SQLite `INSERT OR REPLACE` has delete-and-insert behavior and may trigger cascades. It is deliberately not auto-translated; only call sites with reviewed update semantics were converted to explicit UPSERTs.
4. The deployed `members` table has no membership timestamp. The former `m.rowid` succession order was replaced with stable `u.id ASC`, which is an oldest-account-first proxy, not exact membership join order. If exact join order is a product requirement, add an explicit membership-created timestamp via a future schema migration before cutover.
5. The shared SQL `RETURNING id` marker is removed only by the SQLite backend connection subclass. This was added after regression testing exposed that returning rows from native SQLite left statements active when the transaction committed. The PostgreSQL behavior remains unchanged.

## Files added or changed

Added:
- `app/database/backends/postgresql_migrations.py`
- `app/database/backends/postgresql_sql.py`
- `scripts/database/windows/apply-postgresql-migrations.ps1`
- `tests/database/test_postgresql_migrations.py`
- `tests/database/test_postgresql_sql_compatibility.py`

Changed:
- `app/database/backends/postgresql.py`
- `app/database/backends/sqlite.py`
- Application SQL call sites that require explicit `RETURNING id`, explicit UPSERT targets, case-insensitive username equality, or non-rowid cleanup/ordering.
- Related PostgreSQL and SQLite backend tests.

No HTML, CSS, JavaScript, FastAPI route shape, request/response contract, or Security Layer policy was intentionally changed. SQLite remains the default/active application backend.

## Verification performed in the build environment

- `python -m compileall -q app tests`: passed.
- `pytest -q tests/database`: **124 passed**.
- `tests/test_01_accounts.py`, `tests/test_07_security_hygiene.py`, `tests/test_postgresql_schema.py`, and `tests/test_pg32_database_integration.py`: **45 passed**.
- `tests/test_01_accounts.py` with `tests/test_02_messaging.py`: **26 passed**.
- `tests/test_03_server_uploads.py`: **2 passed**; `tests/test_04_sessions.py`: **12 passed**.
- `tests/test_05_rate_limits.py`: **14 passed**; `tests/test_06_admin_2fa.py`: **9 passed**.
- `tests/test_08_host_csrf.py`: **9 passed**; `tests/test_09_first_run_setup.py`: **2 passed**.
- `tests/test_12_account_controls.py`: **10 passed**; `tests/test_13_polls.py`: **8 passed**.
- `tests/test_14_security_audit.py`: **11 passed**; `tests/test_15_media_library.py`: **5 passed**; `tests/test_17_file_upload_approvals.py`: **5 passed**.
- The current PG-3.3 DDL SHA-256 matches the checksum the user reported after deployment.

The full repository suite is not reported as clean. The existing PG-3.3 baseline contains unrelated test issues which were reproduced against the unmodified PG-3.3 source: at least one provisioning-source assertion and a static stylesheet-version assertion fail on that baseline. Some app tests also depend on shared session-fixture state/order (for example, a test expects the original `boss` username after another test renames it). These are separate from PG-3.4/3.5, but should be cleaned up before PG-10 regression acceptance.

No live PostgreSQL server connection was available in this build environment. The provided Windows host must run the migration wrapper to record the PG-3.3 baseline on its deployed database and confirm live Psycopg execution. Do not enable `XACIONA_DB_BACKEND=postgresql` for normal startup yet; PG-3.7 permissions, PG-3.8 service integration, and PG-3.9 runtime/regression verification remain cutover gates.
