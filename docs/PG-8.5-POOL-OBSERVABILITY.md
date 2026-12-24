# PG-8.5 — Pool Observability and Performance Metrics

**Implementation status:** Implemented; Windows automated and live staging acceptance pending.  
**Production cutover:** Not authorized.

## Scope

PG-8.5 adds a sanitized, in-process diagnostics interface around the existing PostgreSQL pool. It does not expose a public HTTP endpoint and does not require additional PostgreSQL privileges.

## Interfaces

- `PostgreSQLBackend.pool_diagnostics()` returns a non-destructive snapshot. It does not initialize a pool or execute SQL.
- `database_pool_diagnostics(settings=None)` is the manager-level helper. On SQLite it reports that pool diagnostics are not applicable; SQLite behavior and storage are unchanged.
- `get_stats()` is used non-destructively when the installed `psycopg_pool` exposes it. Only an allowlist of numeric metrics is returned; unknown keys are dropped because Psycopg documents pool-stat keys as non-rigid.

## Reported information

Pool configuration: minimum/maximum size, checkout timeout, maximum waiting requests, connection timeout, reconnect/shutdown timeouts, max lifetime, and max idle.

Psycopg pool statistics when available: pool size/availability, requests waiting, request counts/queued/wait time/errors, bad returns, connection attempts/time/errors/losses, and aggregate connection usage time.

Derived values are labeled carefully. `pool_size - pool_available` is an estimate of non-idle or initializing connections, not an exact count of application leases.

Application aggregate timings are kept in memory:

- Checkout count, failures, total duration, and maximum duration.
- `execute`/`executemany` call count, failures, total duration, and maximum duration. These timings stop when the driver execute call returns; subsequent cursor row-fetch time is not included.
- Transaction commits/failures, total duration, and maximum duration.
- Health-check count, failures, total duration, and maximum duration.
- Reconnect-failure event count and last event timestamp.

No SQL text, bind parameters, row data, passwords, tokens, session identifiers, credentials, or key material are retained or emitted by these metrics. Metrics are process-local and reset when the application process restarts. The instrumentation is aggregate-only and must not change query behavior if metric recording fails.

## Usage

```python
from app.database import database_pool_diagnostics

snapshot = database_pool_diagnostics()
```

Use only from local diagnostics or an authorized administrator workflow. Do not attach this object to a public endpoint. The manager helper does not force pool startup; an uninitialized PostgreSQL backend reports `pool_initialized: false`.

## Acceptance

The PG-8.4/8.5 Windows acceptance runner verifies sanitized pool stats, aggregate metrics, read-only runtime probes, and shutdown. Reports are written under `%LOCALAPPDATA%\XACIONA\PG8-Reports`.

## Safety

No monitoring database, extension, role, grant, schema object, public route, or telemetry exporter is introduced. No database writes, SQLite access, key access, or production cutover are performed.
