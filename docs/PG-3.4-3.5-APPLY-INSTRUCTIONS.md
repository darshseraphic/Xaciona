# Applying XACIONA PG-3.4 and PG-3.5

## Before applying

- PG-3.3 must already be deployed and validated in the `xaciona` database. The supplied Windows acceptance output should show 34 required tables, 28 required indexes, and no missing tables, columns, or indexes.
- Use the same Windows account (`Darshvici`) that owns the DPAPI credential files.
- Keep `XACIONA_DB_BACKEND=sqlite` for normal application startup. Do not perform a production cutover in PG-3.4/PG-3.5.
- Back up the source tree before replacing files. The package contains no database backup or secrets.

## Install the patch

Extract `xaciona_pg34_pg35_patch.zip` into the XACIONA project root and allow the included files to replace the existing versions. All paths in the ZIP are project-root relative.

The patch does not change HTML, CSS, or JavaScript files. It modifies backend SQL handling and the application query call sites needed for PostgreSQL compatibility. It also adds the PostgreSQL migration runner and the SQLite `RETURNING id` compatibility shim so SQLite remains functional.

## PG-3.4: record the already-deployed PG-3.3 baseline

Open PowerShell in `C:\Users\Darshvici\StudioProjects\Xaciona` as the normal Windows user (not Administrator) and run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass -Force
& ".\scripts\database\windows\apply-postgresql-migrations.ps1" `
    -ProjectRoot "C:\Users\Darshvici\StudioProjects\Xaciona"
```

The wrapper retrieves the existing `xaciona_migrator` DPAPI credential and connects only to loopback. It does not use `xaciona_app` or the PostgreSQL `postgres` superuser.

For the user's current database, the first run should record exactly one baseline row:

- `version`: `0001`
- `name`: `postgresql_pg33_application_schema_baseline`
- checksum: `641f6278c9d337d666b83055910b2e7ed57280c7789407b831886a274432dfeb`

Expected response fields include `Status: UpToDate`, `CurrentVersion: 0001`, `AppliedVersions: ["0001"]`, and `PendingVersions: []`. A second run should return the same status without adding a duplicate row.

The baseline migration validates the schema that is already deployed. It does not re-run the PG-3.3 DDL, modify application records, or migrate SQLite data.

## PG-3.5: SQL compatibility

PG-3.5 is delivered as application source changes, not as an additional DDL migration. Keep the application on SQLite while these changes are regression-tested. The SQLite adapter removes the shared `RETURNING id` marker before native SQLite execution and continues using SQLite's native `cursor.lastrowid`. The PostgreSQL adapter executes the shared SQL with `RETURNING id` and buffers its result for the existing `.lastrowid` call sites.

The PostgreSQL translation module handles the reviewed `BEGIN IMMEDIATE`, `INSERT OR IGNORE`, `COLLATE NOCASE`, bind-placeholder, and generated-ID patterns. It deliberately rejects unreviewed `INSERT OR REPLACE` statements.

## After applying

Send the migration runner's complete JSON output (it contains no passwords). Do not switch the normal application backend to PostgreSQL yet. PG-3.7 role permissions, PG-3.8 application/service integration, PG-3.9 live runtime verification, data migration, regression testing, and the PG-10 cutover plan remain outstanding.
