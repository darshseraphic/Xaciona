# PG-3.4 search_path / role-order correction

## Root cause

The `xaciona_migrator` role is intentionally `NOINHERIT`. Its permissions on the managed `xaciona` schema are obtained through its approved `SET ROLE xaciona_owner` membership. PostgreSQL resolves `current_schema()` using schemas usable by the current role. The migration runner previously called `backend.prepare_database()` before `_require_migrator_role()`, so the initial connection could resolve the configured `search_path=xaciona` to another schema (typically `public`) and fail the managed-schema check.

## Change

In both `postgresql_migration_status()` and `initialize_postgresql_schema_and_migrations()`, the runner now verifies the migrator login and performs transaction-local `SET LOCAL ROLE xaciona_owner` before calling `backend.prepare_database()`. Ledger validation and migration execution remain after the role switch.

This preserves the least-privilege role design: it does **not** grant `USAGE`/`CREATE` directly to `xaciona_migrator`, does not grant privileges to `PUBLIC`, and does not change the `xaciona_app` role.

## Deployment

Copy the contents of this patch into the XACIONA project root, preserving directory structure and replacing the two files. Then run from the normal Windows account that owns the DPAPI credentials:

```powershell
Set-ExecutionPolicy -Scope Process Bypass -Force
& ".\scripts\database\windows\apply-postgresql-migrations.ps1" `
    -ProjectRoot "C:\Users\Darshvici\StudioProjects\Xaciona" `
    -PythonPath "C:\Users\Darshvici\StudioProjects\Xaciona\.venv\Scripts\python.exe" `
    -HostName "127.0.0.1" `
    -Port 5432 `
    -Database "xaciona"
```

The runner uses the existing DPAPI-protected `xaciona_migrator` credential. No password should be placed in a command line.

## Verification

The focused database and PostgreSQL schema test set passed: **134 passed**. This is local automated test evidence; live Windows/PostgreSQL verification must be confirmed by running the command above.

## Safety

This patch changes Python migration-runner ordering and its tests only. Applying it does not modify PostgreSQL data, roles, schema objects, credentials, SQLite, frontend files, or the active backend selection. The subsequent migration command should only record the PG-3.3 baseline after revalidating the existing schema.
