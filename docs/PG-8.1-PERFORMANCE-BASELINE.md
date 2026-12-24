# PG-8.1 PostgreSQL performance baseline

## Purpose

PG-8.1 records the current PostgreSQL runtime and pool behavior before any
PG-8 optimization. It is a measurement stage, not a tuning or migration stage.
The runner uses the normal `xaciona_app` role and the existing pool settings; it
does not change pool configuration or database schema.

## Execution

From the Windows project directory, run:

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
  -File ".\scripts\database\windows\PG8-Run-PerformanceBaseline.ps1" `
  -PostgreSQLDatabase "xaciona_pg42_test"
```

The default sample is 20 sequential pool checkouts, four concurrent read workers,
and five short iterations per worker. These values can be adjusted with
`-Iterations`, `-Workers`, and `-ConcurrentIterations`. The runner refuses
non-local targets and database names that do not match the dedicated
`xaciona_pg*_test` staging pattern.

The Windows wrapper decrypts the existing `xaciona_app` credential with the
current-user DPAPI helper, places it in the child process environment for the
Python run, and restores the process environment afterward. The secret is not
written to the report or console.

## Measurement scope

The report captures:

- Effective pool minimum, maximum, checkout timeout, and Psycopg pool counters.
- Database identity, PostgreSQL version, database size, and selected table sizes.
- Same-role active/idle connection counts and available database counters.
- Pool checkout latency and p50/p95/p99 query latency for small indexed/read-path
  probes over users, groups, messages, sessions, and rate-limit buckets.
- Sanitized `EXPLAIN (FORMAT JSON)` plan nodes for selected reads. `EXPLAIN ANALYZE`
  is deliberately not used.
- A bounded concurrent read-only workload, with checkout and operation latency.

Rows, usernames, message bodies, session tokens, password hashes, TOTP material,
recovery codes, SQL bind values, and credential values are never included in the
report. The report contains aggregate timing and catalog metadata only.

## Safety boundary

Every measured database operation runs in a transaction explicitly confirmed
with `SHOW transaction_read_only`. The runner issues only `SET TRANSACTION READ
ONLY`, `SHOW`, `SELECT`, and `EXPLAIN (FORMAT JSON)` statements. It creates no
temporary tables, writes no application rows, runs no migrations, changes no
permissions, and does not open or modify SQLite. The backend pool is closed in
`finally` after the measurements.

The report records `application_data_writes_performed=false`,
`schema_or_migration_changes_performed=false`, `sqlite_source_modified=false`,
and `production_cutover_authorized=false`.

## Output

The JSON report is written to:

```text
%LOCALAPPDATA%\XACIONA\PG8-Reports\
```

Filename pattern: `PG81-performance-baseline-<timestamp>-<runid>.json`.
A successful run has `phase=PG-8.1`, `mode=read_only_performance_baseline`, and
`status=passed`. A blocked run includes a sanitized error type/message and must
be investigated before PG-8.2 tuning begins.

## Acceptance gate

PG-8.1 is accepted only when the report confirms the expected staging database,
`xaciona_app` role, a confirmed read-only transaction for every probe, a bounded
pool configuration, successful sequential and concurrent probes, pool statistics,
and all safety flags. The baseline is retained unchanged as the comparison point
for later PG-8 tuning; it does not itself claim a performance improvement.
