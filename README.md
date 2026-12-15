# XACIONA PG-6.7 bounded pool hotfix

## Root cause

The PG-6 Windows orchestrator set `XACIONA_DB_POOL_MAX=1` for both the migration CLI and the runtime acceptance process. In the restricted upload-approval preflight endpoint, the route holds a database transaction while calling the persistent request-budget function. That rate limiter opens its own database transaction. With a one-connection application pool, the nested checkout waits until the pool timeout and is surfaced as `DatabaseConnectionError`.

This is a test-runner pool-sizing issue, not a missing grant. The latest PG-6.7 report showed the file upload/download and authorization checks passing, two synthetic rate-limit rows created and removed, then failure specifically at `restricted_file_approval_preflight`.

## Change

Only `scripts/database/windows/PG6-Run-FilesPollsMigration.ps1` is changed. The migration process retains its one-connection pool. Immediately before launching the PG-6.7 HTTP runtime child process, the orchestrator sets:

- `XACIONA_DB_POOL_MIN=0`
- `XACIONA_DB_POOL_MAX=2`
- `XACIONA_DB_POOL_TIMEOUT=5`

The runner's existing environment restoration list includes all three variables, so the process environment is restored in `finally`.

No database grants, schemas, application routes, SQLite files, or blob files are changed by this patch.

## Install

Extract this ZIP over the repository root, preserving directories. It replaces only:

`scripts/database/windows/PG6-Run-FilesPollsMigration.ps1`

Then rerun PG-6 with `-VerifyOnly -MetadataOnly` and the original Apply report. Do not rerun `-Apply`.

## Validation notes

The change is a narrowly scoped PowerShell environment adjustment. It does not claim to have been executed on the user's Windows/PostgreSQL host. Runtime acceptance and final reconciliation must still pass there.
