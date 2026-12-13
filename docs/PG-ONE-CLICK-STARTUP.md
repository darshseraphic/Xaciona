# XACIONA Windows one-click startup and PostgreSQL preparation

## User workflow

On supported 64-bit Windows, the ordinary user action is to double-click
`start.bat`. The first run may display a Windows UAC consent prompt for the
PostgreSQL service/install steps. Approve it using the same Windows account
that owns the XACIONA DPAPI credentials. Users do not need to run individual
PowerShell, `psql`, Python, or SQL commands.

After this patch is installed in the project root, the launcher performs:

| Order | Startup operation | Mechanism |
|---:|---|---|
| 1 | Detect or install compatible Python | Pinned per-user CPython installer with SHA-256 and Authenticode verification |
| 2 | Create or reuse `.venv` | Project-local virtual environment |
| 3 | Install runtime dependencies | Requirements hash, import probe, and `pip check` |
| 4 | Check selected DB backend | SQLite remains selected; unsupported PostgreSQL production cutover fails closed |
| 5 | Download/verify PostgreSQL installer | Pinned EDB installer manifest and signature/hash verification |
| 6 | Install or reuse PostgreSQL 18 | Supported Windows service profiles only |
| 7 | Apply database security | Loopback listener, SCRAM-SHA-256, managed `pg_hba.conf` rule |
| 8 | Initialize XACIONA database and roles | `xaciona`, `xaciona_owner`, `xaciona_migrator`, `xaciona_app`; DPAPI CurrentUser credentials |
| 9 | Validate/deploy PG-3.3 schema | Required 34 tables, required columns, 28 indexes |
| 10 | Apply/verify PG-3.4 | Versioned migration ledger; baseline `0001` is idempotent |
| 11 | Verify PG-3.5 | Transactional live compatibility smoke tests using the migrator/owner roles |
| 12 | Start XACIONA | Existing FastAPI app starts with SQLite still active |

The first install/reconfiguration uses UAC only for Windows administrative
operations. The elevated worker checks the original user SID before accessing
DPAPI CurrentUser credentials. A healthy, already prepared installation is
reused and should not prompt for UAC or reinstall PostgreSQL.

## Idempotency and safety

- The PostgreSQL installer is reused only after its pinned SHA-256 and
  Authenticode signature are verified.
- The orchestrator only reuses explicitly recognized PostgreSQL 18 service
  profiles whose binary and data directories match the canonical
  `%ProgramFiles%\PostgreSQL\18` installation and `data` directory. The
  supported existing EDB profile (`postgresql-x64-18` / `NetworkService`) and
  XACIONA dedicated profile (`XacionaPostgreSQL18` / `xaciona_pgsvc18`) are
  treated explicitly. Unknown or ambiguous clusters fail closed.
- A known previous Program Files profile on port 5433 may be normalized to
  5432 only when port 5432 is free and the managed configuration checks pass.
  The script does not stop unrelated processes or choose between multiple
  clusters.
- Existing database roles and DPAPI credentials are validated and reused;
  passwords are not automatically rotated. Existing database/schema objects
  are not dropped or truncated.
- PG-3.3 DDL is applied only when schema validation reports an incomplete
  managed schema. PG-3.4 baseline registration and repeat migration checks are
  idempotent. PG-3.5 uses a temporary table in a transaction and does not
  change application rows.
- The old `%ProgramData%\XACIONA\PostgreSQL\18\data` directory is not
  deleted by the one-click workflow. It must be retired separately only after
  backup and final acceptance.
- SQLite files and application data are not migrated or changed by PostgreSQL
  preparation. The application continues to use SQLite.
- If PostgreSQL preparation fails, normal `start.bat` stops and shows the
  failure; it does not silently switch databases.

## Launcher options

| Command | Behavior |
|---|---|
| Double-click `start.bat` | Full Python bootstrap, PostgreSQL preparation/validation, then start XACIONA |
| `start.bat --prepare-postgresql` | Same preparation workflow, but do not start the web application |
| `start.bat --download-postgresql` | Download/verify only; does not install or start PostgreSQL |
| `start.bat --sqlite-only` | Explicit recovery mode: skip PostgreSQL preparation and start the existing SQLite application |
| `start.bat --help` | Show launcher options |

Linux/macOS `start.sh` behavior is unchanged; automatic PostgreSQL Windows
service provisioning is Windows-only.

## Acceptance criteria

Before declaring one-click deployment accepted, run the Windows acceptance
harness on a disposable clean Windows 11 x64 VM and on a supported existing
installation. Verify:

1. Fresh install: one double-click installs and prepares PostgreSQL, then starts
   XACIONA after the UAC consent prompt.
2. Repeat start: no reinstall, duplicate roles/database, credential rotation,
   migration re-application, or unnecessary UAC prompt.
3. Failure handling: unknown/ambiguous services, occupied port 5432, invalid
   installer signature/hash, DPAPI identity mismatch, or failed schema/live
   checks stop startup without changing SQLite or deleting clusters.
4. Fallback: `start.bat --sqlite-only` still starts the SQLite application.
5. PG-3.3 validator reports no missing tables, columns, or indexes; PG-3.4
   reports baseline `0001` up-to-date; PG-3.5 live smoke checks pass.

The Python structural/regression suite can be run with:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\database tests\database_provisioning -q
```

A PowerShell/Pester 5 run and a live Windows/PostgreSQL acceptance run are still
required; static tests alone do not prove UAC, DPAPI, installer, service, or
server behavior on the user's machine.

## Production boundary

This is automatic PostgreSQL provisioning and PG-3.3–PG-3.5 verification, not
production application cutover. PG-3.6 connection pooling, PG-3.7 permission
hardening, PG-3.8 full application integration, PG-3.9 live application
acceptance, and PG-10 regression/cutover must be completed before setting
`XACIONA_DB_BACKEND=postgresql`. Until then, `start.bat` keeps the active
application backend on SQLite.
