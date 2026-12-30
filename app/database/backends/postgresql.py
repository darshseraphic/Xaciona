"""Psycopg 3 adapter implementing XACIONA's PostgreSQL backend contract.

PG-3.3 provides the PostgreSQL schema DDL and read-only schema verification.
PG-3.4 provides the migrator-only versioned migration runner, and PG-3.5
provides the reviewed application SQL compatibility layer. The migrator may
apply migrations; the normal xaciona_app identity may only validate the
already-provisioned schema during application startup. Production cutover
remains gated by PG-3.9 live runtime verification and later regression acceptance.
"""
from __future__ import annotations

import importlib
import re
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from contextlib import contextmanager
from threading import Lock, RLock
from time import perf_counter
from typing import Any

from ..config import DatabaseSettings
from ..contracts import (
    DatabaseConnection,
    DatabaseMigrationStatus,
)
from .postgresql_connection import (
    PostgreSQLConnection,
    PostgreSQLCursor,
    PostgreSQLRow,
    _add_cleanup_error_note,
    _get_loaded_driver,
    _load_driver,
)
from .postgresql_schema import PostgreSQLSchemaValidation, assert_postgresql_schema
from .postgresql_sql import (
    _is_insert_returning_id,
    _scan_sql,
    _translate_many_query,
    _translate_named_query,
    _translate_query,
    _translate_sqlite_compatibility,
)

from ..errors import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseInitializationError,
)

_APPLICATION_SCHEMA = "xaciona"
_APPLICATION_NAME = "xaciona"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

class PostgreSQLBackend:
    """Psycopg 3 implementation of the XACIONA database backend contract."""

    name = "postgresql"
    _POOL_STAT_KEYS = frozenset(
        {
            "pool_min", "pool_max", "pool_size", "pool_available", "requests_waiting",
            "usage_ms", "requests_num", "requests_queued", "requests_wait_ms",
            "requests_errors", "returns_bad", "connections_num", "connections_ms",
            "connections_errors", "connections_lost",
        }
    )

    def __init__(self, settings: DatabaseSettings):
        if settings.backend != self.name:
            raise ValueError("PostgreSQLBackend requires PostgreSQL database settings")
        if not settings.postgres_host.strip():
            raise DatabaseConfigurationError("DATABASE_HOST must be configured for PostgreSQL.")
        if not settings.postgres_user.strip():
            raise DatabaseConfigurationError("DATABASE_USER must be configured for PostgreSQL.")
        self.settings = settings
        self._pool: Any | None = None
        self._pool_lock = RLock()
        self._metrics_lock = Lock()
        self._reconnect_failure_events = 0
        self._last_reconnect_failure_utc: str | None = None
        self._metrics: dict[str, dict[str, int | float]] = {
            "checkouts": {"count": 0, "failures": 0, "duration_ms_total": 0.0, "duration_ms_max": 0.0},
            "queries": {"count": 0, "failures": 0, "duration_ms_total": 0.0, "duration_ms_max": 0.0},
            "transactions": {"committed": 0, "failed": 0, "duration_ms_total": 0.0, "duration_ms_max": 0.0},
            "health_checks": {"count": 0, "failures": 0, "duration_ms_total": 0.0, "duration_ms_max": 0.0},
        }

    def _record_metric(self, name: str, duration_ms: float, succeeded: bool) -> None:
        """Record aggregate timing only; never retain SQL, bind values, or row data."""
        with self._metrics_lock:
            metric = self._metrics[name]
            metric["count"] = int(metric["count"]) + 1
            if not succeeded:
                metric["failures"] = int(metric["failures"]) + 1
            metric["duration_ms_total"] = float(metric["duration_ms_total"]) + duration_ms
            metric["duration_ms_max"] = max(float(metric["duration_ms_max"]), duration_ms)

    def _record_transaction(self, duration_ms: float, committed: bool) -> None:
        with self._metrics_lock:
            metric = self._metrics["transactions"]
            key = "committed" if committed else "failed"
            metric[key] = int(metric[key]) + 1
            metric["duration_ms_total"] = float(metric["duration_ms_total"]) + duration_ms
            metric["duration_ms_max"] = max(float(metric["duration_ms_max"]), duration_ms)

    def _record_reconnect_failed(self, _pool: Any) -> None:
        """Record that Psycopg exhausted one reconnect window; it keeps retrying."""
        with self._metrics_lock:
            self._reconnect_failure_events += 1
            self._last_reconnect_failure_utc = datetime.now(timezone.utc).isoformat()

    def _record_query_metric(self, duration_ms: float, succeeded: bool) -> None:
        self._record_metric("queries", duration_ms, succeeded)

    def _configuration_diagnostics(self) -> dict[str, int | float]:
        return {
            "minimum_size": self.settings.postgres_pool_min_size,
            "maximum_size": self.settings.postgres_pool_max_size,
            "checkout_timeout_seconds": self.settings.postgres_pool_timeout,
            "maximum_waiting_requests": self.settings.postgres_pool_max_waiting,
            "connection_timeout_seconds": self.settings.postgres_connect_timeout,
            "reconnect_timeout_seconds": self.settings.postgres_pool_reconnect_timeout,
            "shutdown_timeout_seconds": self.settings.postgres_pool_close_timeout,
            "maximum_connection_lifetime_seconds": self.settings.postgres_pool_max_lifetime,
            "maximum_idle_seconds": self.settings.postgres_pool_max_idle,
            "checkout_connection_check_enabled": True,
            "background_reconnection_enabled": True,
        }

    def pool_diagnostics(self) -> dict[str, Any]:
        """Return a sanitized, non-destructive snapshot of pool and app metrics.

        The method never opens a pool or runs SQL. Unknown Psycopg statistics
        are discarded because the pool statistics dictionary is intentionally
        not a rigid public interface.
        """
        with self._pool_lock:
            pool = self._pool
        with self._metrics_lock:
            metrics = {
                name: dict(values) for name, values in self._metrics.items()
            }
            recovery = {
                "reconnect_failure_events": self._reconnect_failure_events,
                "last_reconnect_failure_utc": self._last_reconnect_failure_utc,
            }

        result: dict[str, Any] = {
            "backend": self.name,
            "snapshot_generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "pool_initialized": pool is not None,
            "pool_open": None,
            "configuration": self._configuration_diagnostics(),
            "pool_stats_available": False,
            "pool_stats": {},
            "derived": {},
            "application_metrics": metrics,
            "recovery": recovery,
        }
        if pool is None:
            return result

        closed = getattr(pool, "closed", None)
        result["pool_open"] = (not bool(closed)) if isinstance(closed, bool) else None
        get_stats = getattr(pool, "get_stats", None)
        if not callable(get_stats):
            return result
        try:
            raw_stats = get_stats()
        except Exception as exc:
            result["pool_stats_error_type"] = type(exc).__name__
            return result
        if not isinstance(raw_stats, Mapping):
            return result
        safe_stats = {
            str(key): value
            for key, value in raw_stats.items()
            if key in self._POOL_STAT_KEYS
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        }
        result["pool_stats"] = safe_stats
        result["pool_stats_available"] = bool(safe_stats)
        managed = safe_stats.get("pool_size")
        available = safe_stats.get("pool_available")
        result["derived"] = {
            "managed_connections": managed,
            "idle_connections": available,
            "non_idle_or_initializing_connections_estimate": (
                max(0, int(managed) - int(available))
                if isinstance(managed, (int, float)) and isinstance(available, (int, float))
                else None
            ),
            "waiting_requests": safe_stats.get("requests_waiting"),
            "checkout_errors": safe_stats.get("requests_errors"),
            "connection_attempt_errors": safe_stats.get("connections_errors"),
            "connections_lost": safe_stats.get("connections_lost"),
        }
        return result

    def check_pool_connections(self) -> bool:
        """Ask Psycopg to verify idle pooled connections, then probe the backend.

        Psycopg's configured checkout check also validates a connection before
        handing it to a caller. This explicit method is intended for controlled
        diagnostics, not for every request.
        """
        try:
            with self._pool_lock:
                pool = self._pool if self._pool is not None else self._get_pool()
                check = getattr(pool, "check", None)
                if not callable(check):
                    return False
                check()
            return self.health_check()
        except Exception:
            return False

    def _connection_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {
            "host": self.settings.postgres_host,
            "port": self.settings.postgres_port,
            "dbname": self.settings.postgres_database,
            "user": self.settings.postgres_user,
            "password": self.settings.postgres_password,
            "connect_timeout": self.settings.postgres_connect_timeout,
            "application_name": _APPLICATION_NAME,
            "options": f"-c search_path={_APPLICATION_SCHEMA}",
        }
        if self.settings.postgres_ssl_mode:
            options["sslmode"] = self.settings.postgres_ssl_mode
        if self.settings.postgres_ssl_mode == "verify-full":
            # libpq may otherwise prefer GSS encryption even with verify-full.
            options["gssencmode"] = "disable"
        if self.settings.postgres_ssl_root_cert:
            options["sslrootcert"] = self.settings.postgres_ssl_root_cert
        return options

    def _get_pool(self):
        """Create and warm one bounded, thread-safe Psycopg pool per backend."""
        if self._pool is not None:
            return self._pool
        with self._pool_lock:
            if self._pool is not None:
                return self._pool
            # Register Psycopg's exception classes even when the first driver
            # operation is performed indirectly by the pool worker.
            _load_driver()
            try:
                pool_module = importlib.import_module("psycopg_pool")
            except ModuleNotFoundError as exc:
                if exc.name != "psycopg_pool":
                    raise
                raise DatabaseConfigurationError(
                    "The PostgreSQL backend requires psycopg_pool. Install the runtime "
                    "dependencies with 'python -m pip install -r requirements.txt'."
                ) from exc

            pool_class = getattr(pool_module, "ConnectionPool", None)
            if not isinstance(pool_class, type):
                raise DatabaseConfigurationError(
                    "The installed psycopg_pool package does not expose ConnectionPool."
                )

            pool = None
            try:
                pool = pool_class(
                    conninfo="",
                    kwargs=self._connection_options(),
                    min_size=self.settings.postgres_pool_min_size,
                    max_size=self.settings.postgres_pool_max_size,
                    timeout=self.settings.postgres_pool_timeout,
                    max_waiting=self.settings.postgres_pool_max_waiting,
                    reconnect_timeout=self.settings.postgres_pool_reconnect_timeout,
                    max_lifetime=self.settings.postgres_pool_max_lifetime,
                    max_idle=self.settings.postgres_pool_max_idle,
                    reconnect_failed=self._record_reconnect_failed,
                    check=pool_class.check_connection,
                    name=f"{_APPLICATION_NAME}-{self.settings.postgres_database}",
                    open=False,
                )
                # Fail startup promptly if the configured minimum pool cannot
                # be established; do not accept traffic with a broken backend.
                pool.open(wait=True, timeout=self.settings.postgres_pool_timeout)
            except Exception as exc:
                if pool is not None:
                    try:
                        pool.close(timeout=self.settings.postgres_pool_close_timeout)
                    except Exception:
                        pass
                raise DatabaseConnectionError(
                    "XACIONA could not initialize its PostgreSQL connection pool. "
                    "Check PostgreSQL availability, credentials, SSL mode and pool settings.",
                    original=exc,
                ) from exc
            self._pool = pool
            return pool

    def connect(self) -> PostgreSQLConnection:
        """Check out a connection from the bounded pool and account for latency."""
        pool = self._get_pool()
        started = perf_counter()
        try:
            connection = pool.getconn(timeout=self.settings.postgres_pool_timeout)
        except Exception as exc:
            self._record_metric("checkouts", (perf_counter() - started) * 1000.0, False)
            raise DatabaseConnectionError(
                "XACIONA timed out or failed while waiting for a PostgreSQL pool connection. "
                "Check current database load and XACIONA_DB_POOL_MAX, "
                "XACIONA_DB_POOL_MAX_WAITING and XACIONA_DB_POOL_TIMEOUT.",
                original=exc,
            ) from exc
        self._record_metric("checkouts", (perf_counter() - started) * 1000.0, True)
        return PostgreSQLConnection(
            connection,
            release_callback=pool.putconn,
            query_observer=self._record_query_metric,
        )

    @contextmanager
    def transaction(self) -> Iterator[DatabaseConnection]:
        """Commit successful scopes and safely release every checked-out lease.

        A successful rollback leaves the connection eligible for normal pool
        reset/reuse. If rollback itself fails, the physical connection is
        marked for disposal before it is returned to Psycopg's pool. The pool
        remains responsible for its standard reset and replacement behavior.
        """
        connection = self.connect()
        transaction_started = perf_counter()
        primary_error: BaseException | None = None
        committed = False
        try:
            yield connection
        except BaseException as exc:
            primary_error = exc
            try:
                connection.rollback()
            except BaseException as rollback_error:
                connection.discard()
                _add_cleanup_error_note(
                    exc, "Transaction rollback", rollback_error
                )
            raise
        else:
            try:
                connection.commit()
                committed = True
            except BaseException as exc:
                primary_error = exc
                try:
                    connection.rollback()
                except BaseException as rollback_error:
                    connection.discard()
                    _add_cleanup_error_note(
                        exc, "Rollback after commit failure", rollback_error
                    )
                raise
        finally:
            try:
                connection.close()
            except Exception as release_error:
                if primary_error is not None:
                    _add_cleanup_error_note(
                        primary_error, "Connection release", release_error
                    )
                else:
                    primary_error = release_error
                    raise DatabaseConnectionError(
                        "The PostgreSQL transaction completed, but its connection "
                        "could not be returned cleanly to the pool.",
                        original=release_error,
                    ) from release_error
            finally:
                self._record_transaction(
                    (perf_counter() - transaction_started) * 1000.0,
                    committed and primary_error is None,
                )

    def prepare_database(self, connection: DatabaseConnection) -> None:
        """Validate that the managed XACIONA schema is on the active path."""
        row = connection.execute("SELECT current_schema()").fetchone()
        if row is None or row[0] != _APPLICATION_SCHEMA:
            raise DatabaseInitializationError(
                "The PostgreSQL connection search_path does not resolve to the managed 'xaciona' schema."
            )

    def execute_schema_script(self, connection: DatabaseConnection, script: str) -> None:
        if not isinstance(script, str) or not script.strip():
            raise ValueError("Database schema script must be a non-empty string")
        execute_script = getattr(connection, "execute_script", None)
        if not callable(execute_script):
            raise TypeError("PostgreSQL schema execution requires a PostgreSQLConnection")
        execute_script(script)

    def validate_application_schema(
        self, connection: DatabaseConnection
    ) -> PostgreSQLSchemaValidation:
        """Read-only verification of the managed PG-3.3 schema."""
        self.prepare_database(connection)
        return assert_postgresql_schema(connection)

    def initialize_schema(self, connection: DatabaseConnection) -> DatabaseMigrationStatus | None:
        """Initialize through the migrator, or validate only for app startup.

        The application role must never inspect migration rows, create schema
        objects, or apply migrations. It can safely inspect pg_catalog metadata
        and verify the required managed schema before serving requests.
        """
        if self.settings.postgres_user == "xaciona_migrator":
            from .postgresql_migrations import initialize_postgresql_schema_and_migrations

            return initialize_postgresql_schema_and_migrations(connection, self)

        if self.settings.postgres_user == "xaciona_app":
            self.validate_application_schema(connection)
            return None

        raise DatabaseInitializationError(
            "PostgreSQL initialization requires xaciona_app for read-only runtime "
            "schema validation or xaciona_migrator for controlled migrations."
        )

    def migration_status(self, connection: DatabaseConnection) -> DatabaseMigrationStatus:
        if self.settings.postgres_user != "xaciona_migrator":
            raise DatabaseInitializationError(
                "PostgreSQL migration status requires the controlled "
                "xaciona_migrator connection; application credentials cannot inspect migration history."
            )
        from .postgresql_migrations import postgresql_migration_status

        return postgresql_migration_status(connection, self)

    def table_columns(self, connection: DatabaseConnection, table_name: str) -> frozenset[str]:
        if not isinstance(table_name, str) or not _IDENTIFIER_RE.fullmatch(table_name):
            raise ValueError("Invalid database table identifier")
        rows = connection.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?",
            (table_name,),
        ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def health_check(self) -> bool:
        started = perf_counter()
        connection: PostgreSQLConnection | None = None
        healthy = False
        try:
            connection = self.connect()
            row = connection.execute("SELECT 1").fetchone()
            healthy = bool(row and row[0] == 1)
            if not healthy:
                connection.discard()
        except (DatabaseConfigurationError, DatabaseConnectionError):
            healthy = False
            if connection is not None:
                connection.discard()
        except Exception as exc:
            driver = _get_loaded_driver()
            if driver is not None and isinstance(exc, driver.Error):
                healthy = False
                if connection is not None:
                    connection.discard()
            else:
                raise
        finally:
            if connection is not None:
                # SELECT starts a transaction under Psycopg's default
                # transaction mode. End it before returning the pooled lease.
                try:
                    connection.rollback()
                except Exception:
                    healthy = False
                    connection.discard()
                try:
                    connection.close()
                except Exception:
                    healthy = False
            self._record_metric("health_checks", (perf_counter() - started) * 1000.0, healthy)
        return healthy

    def close(self) -> None:
        """Close the pool and its worker threads during application shutdown."""
        with self._pool_lock:
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.close(timeout=self.settings.postgres_pool_close_timeout)


__all__ = [
    "PostgreSQLBackend",
    "PostgreSQLConnection",
    "PostgreSQLCursor",
    "PostgreSQLRow",
]
