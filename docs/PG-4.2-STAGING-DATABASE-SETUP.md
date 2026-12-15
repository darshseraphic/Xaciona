# XACIONA PG-4.2 staging database provisioning (Windows)

## Scope

This operational setup creates the isolated PostgreSQL database `xaciona_pg42_test`, deploys the existing PG-3.3 schema, records the existing PG-3.4 baseline using XACIONA's migration engine, grants the minimum PG-4.1 read-only account-table access to `xaciona_app`, and runs the PG-4.1 preflight.

It does **not** import SQLite rows, change the SQLite database, enable Redis, change the production backend, or authorize cutover. It never drops or reinitializes an existing database. If `xaciona_pg42_test` already exists, the provisioner stops without modifying it.

## Prerequisites

- Run from the XACIONA repository root on the same Windows account that owns the DPAPI credential store.
- PostgreSQL 18.7 or later within major version 18 is running on `127.0.0.1:5432`.
- Existing roles `xaciona_owner`, `xaciona_migrator`, and `xaciona_app` match the PG-3 policy.
- `xaciona_migrator` has only the approved `SET`-only membership in `xaciona_owner`.
- The PG-3.3 SQL file, PG-3.4 migration runner, PG-4.1 preflight runner, and project `.venv` are present.
- The original SQLite production database and `data/totp.key` remain unchanged.

## Important: synchronize the DPAPI bootstrap credential after password reset

If the PostgreSQL `postgres` password was reset with `\password postgres`, the previously stored CurrentUser DPAPI value is not automatically updated. The provisioning scripts read the DPAPI value, not the password typed manually into an earlier `psql` session.

Run this first. It prompts for the **current** PostgreSQL `postgres` password, stores it using Windows DPAPI CurrentUser, then verifies it against PostgreSQL. It creates a timestamped backup of the prior DPAPI file and restores that backup if verification fails:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\database\windows\Set-XacionaPostgreSQLBootstrapCredential.ps1"
```

This script does not change PostgreSQL's password. It synchronizes the protected local credential with the password already configured on the server. The password must be at least 32 characters, matching XACIONA's credential-store policy.

## Provision the isolated target

After the DPAPI synchronization reports success:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\database\windows\Provision-PG42-StagingDatabase.ps1" -Database xaciona_pg42_test
```

The provisioner:

1. Validates the local PostgreSQL service and PostgreSQL 18 client.
2. Authenticates using the `postgres`, `xaciona_app`, and `xaciona_migrator` CurrentUser DPAPI credentials.
3. Rejects invalid `pg_hba.conf` entries and any active `trust` authentication rule.
4. Verifies the exact XACIONA managed role attributes and owner-to-migrator `SET`-only membership.
5. Creates the database only if it does not already exist.
6. Revokes `PUBLIC` database CONNECT/TEMPORARY and grants CONNECT only to the two managed runtime/migration roles.
7. Creates the `xaciona` schema owned by `xaciona_owner` and removes `PUBLIC` schema privileges.
8. Deploys `app/database/backends/postgresql_schema.sql` using `xaciona_migrator` with `SET ROLE xaciona_owner` as defined by that file.
9. Runs `apply-postgresql-migrations.ps1` for the target database to record and validate the `0001` PG-3.3 baseline.
10. Grants `xaciona_app` schema USAGE and SELECT only on `users`, `join_requests`, `sessions`, `login_challenges`, `user_settings`, and `privacy_exceptions`. It explicitly denies SELECT on the migration ledger.
11. Verifies the runtime role's actual read-only connection and permission profile.
12. Runs the PG-4.1 preflight against the new target unless `-SkipFinalPreflight` is supplied.

If a stage fails after database creation, the database is deliberately left in place for inspection; it is never automatically dropped. The script aborts if the target database already exists. Inspect its contents and use an explicitly approved fresh target rather than deleting it blindly.

## Expected result

- Database: `xaciona_pg42_test`
- Owner: `xaciona_owner`
- Encoding: UTF8
- Schema: `xaciona`, owner `xaciona_owner`
- PG-3.3 application schema: validated
- PG-3.4 baseline: `0001 / postgresql_pg33_application_schema_baseline`
- `xaciona_app`: read-only access to the six account-inventory tables only; no migration-ledger SELECT, schema CREATE, database CREATE, or TEMP
- Users imported: zero
- SQLite modified: no
- Production cutover: not authorized

The final PG-4.1 report is written under `%LOCALAPPDATA%\XACIONA\PG41-Preflight`. It must report both `source_preflight.status = passed` and overall `status = passed` before running the PG-4.2 account importer.

## Security and operational notes

- Do not share or commit DPAPI files, passwords, reports containing operational metadata, SQLite files, TOTP keys, or runtime secrets.
- `PGPASSWORD` is supplied only in the child `psql` process environment. It is not passed as a command-line argument or written to disk.
- The temporary `trust` authentication procedure used during admin password recovery must be fully reverted. The bootstrap credential updater rejects any active `trust` HBA rule.
- Redis is not involved in database provisioning or the one-time PG-4.2 importer. PG-4.2 Redis runtime integration remains optional and disabled by default.
