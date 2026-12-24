# PG-8.2 — Connection Pool Configuration Optimization

**Status:** Accepted after 177 Windows automated tests and the read-only local staging baseline passed.  
**Scope:** Validated PostgreSQL pool settings only. No migrations or production cutover.

## Compatibility baseline

PG-8.2 preserves the previously accepted pool defaults:

| Setting | Default | Valid range |
|---|---:|---:|
| Minimum pool size | `2` | `0`–`1000` |
| Maximum pool size | `10` | `1`–`1000` |
| Checkout/open wait timeout | `10` seconds | `0.1`–`300` seconds |
| Connection establishment timeout | `10` seconds | `1`–`300` seconds |
| Maximum queued checkout requests | `2 × pool max` (default `20`) | `1`–`10000` |
| Pool reconnect timeout | `30` seconds | `0.1`–`300` seconds |
| Pool shutdown timeout | `5` seconds | `0.1`–`300` seconds |

The checkout timeout continues to control both waiting for a pooled connection and the initial `pool.open(wait=True, ...)` readiness window. The connect timeout controls a physical libpq connection attempt. Reconnect and close timeouts are passed to Psycopg's pool lifecycle API.

## Environment variables

XACIONA-prefixed names take precedence over their conventional aliases.

| XACIONA variable | Conventional alias | Default |
|---|---|---:|
| `XACIONA_DB_POOL_MIN` | `DATABASE_POOL_MIN` | `2` |
| `XACIONA_DB_POOL_MAX` | `DATABASE_POOL_MAX` | `10` |
| `XACIONA_DB_POOL_TIMEOUT` | `DATABASE_POOL_TIMEOUT` | `10` |
| `XACIONA_DB_POOL_MAX_WAITING` | `DATABASE_POOL_MAX_WAITING` | `2 × configured pool max` |
| `XACIONA_DB_CONNECT_TIMEOUT` | `DATABASE_CONNECT_TIMEOUT` | `10` |
| `XACIONA_DB_POOL_RECONNECT_TIMEOUT` | `DATABASE_POOL_RECONNECT_TIMEOUT` | `30` |
| `XACIONA_DB_POOL_CLOSE_TIMEOUT` | `DATABASE_POOL_CLOSE_TIMEOUT` | `5` |

An omitted `POOL_MAX_WAITING` keeps the existing behavior of `max(1, pool_max_size * 2)`. All new values are parsed and validated before the PostgreSQL backend is created. No environment variable is required; existing installations retain their current settings.

## Connection budgeting

Pool sizes apply per application process. The theoretical application pool ceiling is:

```text
application pool connections = application process count × pool maximum
```

For example, three application processes with a pool maximum of ten can use up to thirty application connections. Add separate headroom for the migrator, administrative sessions, monitoring, and other services when comparing against PostgreSQL's configured connection capacity. The settings helper `estimated_postgres_pool_connection_budget(process_count)` reports only the application-pool estimate; it does not enforce a server-wide connection limit.

Do not increase the pool maximum merely to improve throughput. Use the PG-8.1 baseline and subsequent representative load measurements before tuning pool size.

## Follow-on lifecycle work

PG-8.2 deliberately left the Psycopg connection lifetime and idle timeout at library defaults. PG-8.4 makes those same documented defaults explicit and configurable (`XACIONA_DB_POOL_MAX_LIFETIME=3600` and `XACIONA_DB_POOL_MAX_IDLE=600`) while adding controlled health/recovery checks. See [`PG-8.4-HEALTH-AND-RECOVERY.md`](PG-8.4-HEALTH-AND-RECOVERY.md).

## Safety and acceptance scope

- No SQL schema changes or migrations.
- No application-data writes or database connection attempts are needed to load the configuration.
- SQLite defaults and SQLite backend behavior remain unchanged.
- PostgreSQL remains the isolated staging/validation target.
- Production cutover remains unauthorized.

Automated coverage is in `tests/database/test_pg82_pool_configuration.py` plus the existing database configuration and PostgreSQL backend suites.
