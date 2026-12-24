# PG-8.3 — Connection Lifecycle and Transaction Optimization

**Implementation status:** Accepted after 414 Windows automated tests and read-only live staging acceptance.  
**Scope:** PostgreSQL connection lease safety, transaction cleanup, and graceful pool shutdown.  
**Production cutover:** Not authorized.

## Changes

PG-8.3 strengthens the existing Psycopg 3 / `psycopg_pool` implementation without replacing its pooling model.

- A released `PostgreSQLConnection` lease now rejects subsequent `execute`, `executemany`, `execute_script`, `commit`, and `rollback` calls. Cursors created by the lease also reject later row reads and metadata access after the connection has been released. This prevents accidental use of a connection after it has been returned to a pool and potentially checked out by another request.
- A connection can be marked for disposal when cleanup cannot be trusted. The adapter physically closes that connection and still returns the closed lease through `ConnectionPool.putconn()`, allowing Psycopg to account for the checkout and replace the unusable physical connection.
- Transaction scopes continue to commit successful work and roll back failed work. If rollback fails, the connection is marked for disposal rather than being treated as reusable.
- A commit failure is followed by a rollback attempt. If that rollback also fails, the physical connection is discarded.
- Cleanup failures do not mask the original application or transaction exception. A short exception note records the cleanup failure type without copying SQL, parameters, credentials, or other potentially sensitive error text.
- A connection-release failure after a successfully committed transaction is surfaced as a `DatabaseConnectionError` whose message makes clear that the transaction completed but pool release failed.
- Pool shutdown continues to use the configured PG-8.2 close timeout. Outstanding checked-out leases returned after pool closure are handed back to Psycopg, which closes rather than reuses them.

## Psycopg behavior retained

The backend deliberately continues to use Psycopg's `ConnectionPool.putconn()` behavior for normal lease return. Psycopg remains responsible for its standard transaction reset, broken-connection detection, and replacement. PG-8.3 does not add a competing manual reset callback or duplicate a second unconditional rollback on every normal return.

An explicit discard is reserved for paths where the backend's own rollback attempt failed. The closed connection is still passed to `putconn()` so the pool can balance its lease accounting and replace the connection.

## Automated validation

The focused suites cover:

- Use-after-release rejection.
- Idempotent lease close.
- Explicit physical connection disposal and pool return.
- Successful transaction commit and application-exception rollback.
- Commit failure followed by successful rollback.
- Rollback failure after an application exception.
- Rollback failure after a commit error.
- Preservation of the primary application/transaction error when release fails.
- Reporting of release failure after a successful commit.
- Pool closure while a connection lease is still outstanding.

Run on Windows from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
    tests\database\test_postgresql_backend.py `
    tests\database\test_database_config.py `
    tests\database\test_database_manager.py `
    tests\database\test_pg81_performance_baseline.py `
    tests\database\test_pg82_pool_configuration.py `
    tests\database\test_pg83_connection_lifecycle_acceptance.py
```

## Read-only staging acceptance

The Windows acceptance runner exercises the real local staging pool with `xaciona_app`:

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG8-Run-ConnectionLifecycleAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

The runner is restricted to localhost and database names matching `xaciona_pg*_test`. Its probes explicitly set and verify `transaction_read_only`, then use only `SELECT` statements. It tests a normally completed read-only transaction, an intentionally rolled-back read-only transaction, a direct checked-out lease, connection reuse, backend health, and pool shutdown. The Windows launcher retrieves the existing `xaciona_app` credential using the current-user DPAPI helper and restores the process environment afterward.

Reports are written to:

```text
%LOCALAPPDATA%\XACIONA\PG8-Reports\
```

The successful report must show every lifecycle check as passed, the pool as closed, the backend's pool reference cleared, and all safety flags false for writes/schema changes/SQLite modification/key modification/production cutover.

## Safety boundary

- No schema changes or migrations.
- No application-data writes; the staging runner performs only verified read-only transactions.
- No changes to SQLite backend behavior.
- No changes to PG-7 security/audit records or cryptographic key files.
- No additional database privileges.
- No production configuration change or cutover authorization.

PG-8.3 acceptance was confirmed by the operator after the 414-test Windows regression run and the successful `PG83-connection-lifecycle-20261225-002819-71aa53056a.json` live staging report.
