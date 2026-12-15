# XACIONA PG-3.9.11 — Shutdown Runtime Acceptance

**Scope:** Backend-only PostgreSQL runtime acceptance. The frontend is out of scope and must remain unchanged.

## Target

- PostgreSQL database: `xaciona_pg39_test`
- Runtime role: `xaciona_app`
- Endpoint: `127.0.0.1:5432`
- Schema: `xaciona`
- Isolated data directory: `%LOCALAPPDATA%\XACIONA\PG39-TestData`
- Pool bounds: minimum 2, maximum 4, checkout timeout 3 seconds
- Three repeated FastAPI lifespan startup/shutdown cycles

## Acceptance checks

For each of three cycles the harness verifies:

1. The real `FastAPI` router lifespan starts and initializes a fresh PostgreSQL backend pool.
2. The named `xaciona-maintenance` task is running and the application semaphores are initialized.
3. Application database transaction contexts finish and return every connection to the idle pool before shutdown.
4. The audit chain remains verified.
5. A temporary in-memory WebSocket probe is registered with the hub and closed with shutdown code 1001.
6. The maintenance task is cancelled, awaited, and absent after shutdown.
7. The hub indexes are empty and application semaphores are reset.
8. The Psycopg pool reports `closed=True`, the backend drops its pool reference, and the backend cache is empty.
9. A separate observer connection sees no remaining `xaciona_app` / `application_name=xaciona` connections in `pg_stat_activity` after pool closure.
10. Sessions, audit chain state, rate-limit bucket counts, and security keys remain unchanged across cycles.

No user, session, group, message, upload, file, audit event, recovery code, or security key is created or modified by this harness. It uses an in-memory WebSocket probe only. The observer connection is tagged `xaciona-pg39-shutdown-observer` and does not count as an app pool connection.

## Pool transaction reset investigation

The PostgreSQL adapter's `health_check()` previously executed `SELECT 1` and returned the lease without explicitly ending Psycopg's implicit transaction. This caused pool messages such as `rolling back returned connection: ... [INTRANS]`. The bundled patch explicitly rolls back the health-check read transaction before returning the lease and adds tests for successful and failed probes. The acceptance harness captures the Psycopg pool logger and requires zero such reset warnings during the three cycles.

## Run

From the XACIONA repository root, use Windows PowerShell 5.1:

```powershell
# First apply PG39-HealthCheck-Transaction-Return-Fix.patch using git apply --check.
# Then run the focused unit tests with SQLite explicitly selected.
& ".\.venv\Scripts\python.exe" -m pytest -q tests/database/test_postgresql_backend.py

# After the patch and focused tests pass:
& ".\scripts\database\windows\PG39-Run-Shutdown.ps1"
```

The runner reads the `xaciona_app` secret from the existing CurrentUser DPAPI credential module. It does not read administrator credentials or recovery codes. It enables the maintenance task only long enough to verify its cancellation at lifespan exit, then restores the caller's process environment.

## Report

JSON report path:

`%LOCALAPPDATA%\XACIONA\PG39-TestData\reports\PG39-runtime-911-shutdown-*.json`

Acceptance requires `status=passed`, `cycles_completed=3`, zero pool transaction-reset warnings, and `backend_cache_empty_at_exit=true`.
