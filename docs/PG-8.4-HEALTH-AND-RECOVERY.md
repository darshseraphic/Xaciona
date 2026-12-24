# PG-8.4 — Connection Health and Automatic Recovery

**Implementation status:** Implemented; Windows automated and live staging acceptance pending.  
**Production cutover:** Not authorized.

## Scope

PG-8.4 builds on the accepted PG-8.3 lease and transaction protections. It retains Psycopg 3 and `psycopg_pool`; it does not add another pool or driver.

## Changes

- Makes Psycopg's existing connection lifetime and idle-time recycling explicit and configurable through `XACIONA_DB_POOL_MAX_LIFETIME` and `XACIONA_DB_POOL_MAX_IDLE` (also accepts the `DATABASE_*` aliases).
- Defaults are intentionally aligned with Psycopg's documented pool defaults: maximum connection lifetime of 3,600 seconds and maximum idle duration of 600 seconds. The idle duration cannot exceed the lifetime.
- Retains `ConnectionPool.check_connection` as the checkout check, so a connection is checked before Psycopg hands it to application code.
- Adds `PostgreSQLBackend.check_pool_connections()` for controlled diagnostics. It asks Psycopg to check idle connections and then performs a normal health probe. It is not called on every application request.
- Configures a reconnect-failure callback that records only an event count and UTC timestamp. Psycopg continues its background reconnection attempts; the callback does not terminate the process or expose exception data.
- Health-probe query or rollback failures mark the physical connection for disposal before its lease is returned to the pool.
- Does not add SQL, database roles, grants, or schema changes.

## Configuration

| Variable | Default | Valid range |
|---|---:|---:|
| `XACIONA_DB_POOL_MAX_LIFETIME` | `3600` seconds | 1–604800 seconds |
| `XACIONA_DB_POOL_MAX_IDLE` | `600` seconds | 1–86400 seconds, and no greater than max lifetime |

Psycopg handles expiration, idle shrinking above `min_size`, health checks on checkout, failed-connection disposal, and background replacement. Pool tuning must be based on measured workload and total process connection budget.

## Windows acceptance

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
    tests\database\test_pg82_pool_configuration.py `
    tests\database\test_postgresql_backend.py `
    tests\database\test_pg84_pg85_acceptance.py

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG8-Run-HealthObservabilityAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

The live runner is restricted to `127.0.0.1`/`localhost`, a database matching `xaciona_pg*_test`, and the `xaciona_app` role. It performs only read-only probes.

## Recovery test boundary

The automated suite verifies callback wiring, idle-pool check behavior, and unhealthy-connection disposal. The live staging acceptance checks Psycopg's configured health-check/reconnect mechanisms without interrupting the PostgreSQL service. A real PostgreSQL restart/recovery drill is intentionally not run by this unattended-safe acceptance command: it requires a separately scheduled controlled service interruption. The report states that the restart simulation was not performed.

## Safety

No DML, DDL, migrations, SQLite access, or cryptographic application key-file modifications are performed; no production cutover is authorized.
