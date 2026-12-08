# Database Configuration (PG-1.2)

PG-1 centralizes database configuration while keeping SQLite as the only
operational backend. PostgreSQL connection, credential, SSL and pool settings
are now parsed and validated, but PG-1 does not establish PostgreSQL
connectivity or provision a server. Selecting PostgreSQL is therefore a valid
configuration state that fails explicitly when the backend manager is asked to
open it; XACIONA never silently falls back to SQLite.

## Environment variables

Both `XACIONA_DB_*` names and the conventional `DATABASE_*` aliases are
accepted. When both forms are supplied, the XACIONA-prefixed value wins.

| Variable | Default | Description |
|---|---|---|
| `XACIONA_DB_BACKEND` / `DATABASE_BACKEND` | `sqlite` | Selects `sqlite` or `postgresql`. PostgreSQL is configuration-only in PG-1. |
| `XACIONA_DB_TIMEOUT` / `DATABASE_TIMEOUT` | `15` | SQLite connection timeout in seconds. Valid range: 0–300. |
| `XACIONA_DB_HOST` / `DATABASE_HOST` | Empty | PostgreSQL hostname or address. Empty allows the future driver to apply its platform default. |
| `XACIONA_DB_PORT` / `DATABASE_PORT` | `5432` | PostgreSQL TCP port. Valid range: 1–65535. |
| `XACIONA_DB_NAME` / `DATABASE_NAME` | `xaciona` | PostgreSQL database name. Must not be empty. |
| `XACIONA_DB_USER` / `DATABASE_USER` | Empty | PostgreSQL application username. Empty allows driver/service defaults or external credential resolution. |
| `XACIONA_DB_PASSWORD` / `DATABASE_PASSWORD` | Empty | PostgreSQL password. Read verbatim, held only in the immutable in-memory settings object, and excluded from its representation. Do not print settings or credentials to logs. |
| `XACIONA_DB_POOL_MIN` / `DATABASE_POOL_MIN` | `2` | Future PostgreSQL pool minimum. Valid range: 0–1000. |
| `XACIONA_DB_POOL_MAX` / `DATABASE_POOL_MAX` | `10` | Future PostgreSQL pool maximum. Valid range: 1–1000 and must be at least the minimum. |
| `XACIONA_DB_SSL_MODE` / `DATABASE_SSL_MODE` | Empty | Future PostgreSQL SSL mode: `disable`, `allow`, `prefer`, `require`, `verify-ca` or `verify-full`. Empty leaves driver defaults in effect. |
| `XACIONACHAT_DATA` | `./data` | Preferred root directory for SQLite database, uploads, temporary files, certificates and local security keys. |
| `XACIONA_DATA` | Unset | Compatibility alias used when `XACIONACHAT_DATA` is unset. |
| `OFFICECHAT_DATA` | Unset | Deprecated fallback for older installations. |

Data-directory precedence is `XACIONACHAT_DATA`, `XACIONA_DATA`,
`OFFICECHAT_DATA`, then `./data`. The SQLite database filename remains
`officechat.db` to preserve existing installations.

## Configuration API

`app/database/config.py` defines the immutable `DatabaseSettings` object and
`load_database_settings()` function. `DATABASE_SETTINGS` is resolved once
when the application imports its configuration. Invalid port, pool, timeout,
SSL-mode or database-name values raise `DatabaseConfigurationError` with an
actionable message.

`postgres_password` is excluded from `DatabaseSettings.__repr__` to reduce the
chance of accidental disclosure in diagnostics. This is not a substitute for
protecting the process environment and secret source. Production deployment
work must introduce an appropriate operating-system or secret-store mechanism;
PG-1 does not write the password to project files.

`app/config.py` continues to re-export the application-level constants
(`DATA_DIR`, `DB_PATH`, `FILES_DIR` and `TMP_DIR`) and the existing
`DATABASE_BACKEND` and `DATABASE_TIMEOUT` values.

## PG-1 scope and limitations

- SQLite remains the default and only operational backend.
- PostgreSQL settings are parsed and validated, but no PostgreSQL driver,
  connection pool, connectivity, schema, or service management is implemented.
- `get_database_backend()` rejects PostgreSQL until a complete backend is
  implemented; there is no automatic SQLite fallback.
- No ORM dependency is introduced.
- Existing `XACIONA_DATA` installations continue to work. `OFFICECHAT_DATA`
  remains a deprecated fallback to avoid silently relocating older data.

## Startup behaviour

The explicit startup entry point is `app.db.initialize_database()`. It creates
required application data directories, initializes the selected backend's
schema, applies its registered migrations, and verifies database health before
application services start. `init_db()` remains available as a compatibility
alias for existing imports and test fixtures.

The command-line launcher and FastAPI lifespan both invoke the idempotent
initializer. The launcher needs the database before first-run administrator
creation, while the ASGI lifespan supports deployments that start FastAPI
directly. Backend-owned resources are closed during application shutdown and
partial startup failure.
