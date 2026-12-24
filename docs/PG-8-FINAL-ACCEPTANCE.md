# XACIONA PG-8 — Final Acceptance

**Purpose:** consolidate the reported PG-8.1 through PG-8.7 Windows and local staging acceptance into one traceable final report.

**Current state before this runner executes:** PG-8.1 through PG-8.7 have user-reported passing acceptance. PG-8 Final remains pending until this runner completes successfully on the project workstation.

## What the final runner verifies

The Windows runner executes the targeted database regression suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
    tests\database `
    tests\database_migration `
    tests\app\test_pg7_startup_guard.py
```

It then performs offline verification of the newest reports in `%LOCALAPPDATA%\XACIONA\PG8-Reports`:

- `PG81-performance-baseline-*.json` — performance baseline and resolved PG-8.2 settings.
- `PG83-connection-lifecycle-*.json` — transaction and connection lifecycle acceptance.
- `PG84-85-health-observability-*.json` — health, recycling, sanitized metrics and pool shutdown.
- `PG86-87-query-index-load-*.json` — query/index profiling and bounded concurrency/saturation acceptance.

The newest report for each phase is selected. A newer failed or blocked report is not hidden by an older passing report. The runner verifies each status, required checks, read-only/safety flags, matching local staging target, pool shutdown where reported, and SHA-256 hashes of the source evidence files.

PG-8.2 has no separate live JSON acceptance report. Its resolved settings are checked from the post-PG-8.2 PG-8.1 baseline, and the final pytest run includes `test_pg82_pool_configuration.py`.

## Run on Windows

From the project root:

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG8-Run-FinalAcceptance.ps1"
```

Or double-click:

```text
scripts\database\windows\PG8-Run-FinalAcceptance.cmd
```

The runner writes `PG8-final-acceptance-<timestamp>-<runid>.json` under `%LOCALAPPDATA%\XACIONA\PG8-Reports`.

## Scope and limitations

This final step is an evidence-consolidation gate; it does not rerun database load tests or reconnect to PostgreSQL. It does not perform DML, DDL, migrations, SQLite access, credential retrieval, key-file access, or PostgreSQL service restart.

The PG-8.4/8.5 acceptance report records that a controlled PostgreSQL service-restart/recovery drill was not performed. That drill remains a separately scheduled operational exercise. PG-8.7 is a database-layer synthetic read workload, not HTTP/WebSocket end-to-end load testing. No index change is applied by PG-8.6/8.7; any future index requires separate review and a new forward-only migration.

**PG-8 acceptance does not authorize production cutover. SQLite remains the production application database; PostgreSQL remains the isolated migration/validation target.**
