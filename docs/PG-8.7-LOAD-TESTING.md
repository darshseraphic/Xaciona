# PG-8.7 — Bounded Read-Only Load Testing

**Scope:** Controlled concurrent read workloads and pool saturation against local staging PostgreSQL.

## Workload design

The acceptance runner executes representative parameterized `SELECT` query shapes at requested concurrency levels of 1, 4, 8 and 16 workers. It reports actual workers used, transactions/operations completed, operations per second, checkout/query/end-to-end latency (min/mean/p50/p95/p99/max), and errors.

A separate brief lease test attempts to fill the configured pool and queue additional workers. Its worker count is capped by `pool_max_size + max_waiting_requests` and a hard safety cap. It never deliberately causes a checkout timeout and records whether the pool maximum was reached, peak concurrent leases, and pool stats after the probe.

The test is a read-only database-layer workload, not an HTTP end-to-end test. It does not generate users, messages, sessions, audit records or any other application data. It does not restart PostgreSQL or change server configuration.

## Acceptance interpretation

Acceptance requires all requested worker scenarios to complete without worker errors, the bounded saturation probe to acquire/release all leases within the configured queue bound, and the pool to close cleanly. Latency numbers are recorded as measurements, not compared against arbitrary pass/fail thresholds. The observed staging environment is the evidence baseline for future tuning.

The test uses the current configured pool size and wait budget. Requested concurrency may be capped by `max_pool_size + max_waiting_requests`; the report identifies the actual worker count.

## Run on Windows

From the project root, invoke:

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG8-Run-QueryIndexLoadAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

Reports are written to `%LOCALAPPDATA%\XACIONA\PG8-Reports\` with a `PG86-87-query-index-load-` filename prefix. The PowerShell launcher retrieves the existing DPAPI-protected `xaciona_app` credential and restores the process environment afterward.

## Safety guarantees

- Local `xaciona_pg*_test` database only; `xaciona_app` role only.
- `SET TRANSACTION READ ONLY` is verified for every lease.
- All read transactions are rolled back before connection release.
- No DML, DDL, migrations, temporary tables, SQLite reads/writes, key changes or service restart.
- No row contents, SQL strings, bind values or credential material in the report.
- Production cutover remains unauthorized.
