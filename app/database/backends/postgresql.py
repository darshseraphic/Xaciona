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
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain
from threading import Lock, RLock
from typing import Any, Callable

from ..config import DatabaseSettings
from ..contracts import (
    DatabaseBatch,
    DatabaseConnection,
    DatabaseCursor,
    DatabaseMigrationStatus,
    DatabaseParameters,
    DatabaseRow,
)
from .postgresql_schema import PostgreSQLSchemaValidation, assert_postgresql_schema

from ..errors import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseInitializationError,
    register_database_driver_errors,
)

_APPLICATION_SCHEMA = "xaciona"
_APPLICATION_NAME = "xaciona"
_CONNECT_TIMEOUT_SECONDS = 10
_POOL_CLOSE_TIMEOUT_SECONDS = 5.0
_POOL_RECONNECT_TIMEOUT_SECONDS = 30.0
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_DRIVER: Any | None = None
_DRIVER_LOCK = Lock()
_DRIVER_ERRORS_REGISTERED = False


@dataclass(frozen=True, slots=True)
class PostgreSQLRow:
    """Row preserving SQLite's named and positional access convention."""

    _column_names: tuple[str, ...]
    _values: tuple[Any, ...]

    def __getitem__(self, key: str | int, /) -> Any:
        if isinstance(key, str):
            try:
                index = self._column_names.index(key)
            except ValueError as exc:
                raise KeyError(key) from exc
            return self._values[index]
        if isinstance(key, int):
            return self._values[key]
        raise TypeError("Database row indices must be column names or integers")

    def keys(self) -> tuple[str, ...]:
        return self._column_names

    def __iter__(self):
        # sqlite3.Row iterates values (not column names). Preserve that detail
        # for any existing application code that unpacks or iterates rows.
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


class PostgreSQLCursor:
    """Small DB-API cursor adapter for the shared XACIONA cursor contract.

    INSERT statements that explicitly use ``RETURNING id`` are prefetched once
    so existing ``cursor.lastrowid`` call sites remain compatible. The row is
    buffered and remains available to fetchone()/fetchall() as well.
    """

    def __init__(self, cursor: Any, *, lastrowid_from_returning: bool = False):
        self._cursor = cursor
        description = cursor.description or ()
        self._column_names = tuple(str(column.name) for column in description)
        self._prefetched_values: tuple[Any, ...] | None = None
        if lastrowid_from_returning and description:
            values = cursor.fetchone()
            if values is not None:
                self._prefetched_values = tuple(values)

    def __iter__(self) -> Iterator[DatabaseRow]:
        """Iterate result rows, matching sqlite3.Cursor iteration semantics."""
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    @property
    def lastrowid(self) -> int | None:
        if self._prefetched_values is None:
            return None
        value = self._prefetched_values[0]
        return int(value) if value is not None else None

    def fetchone(self) -> DatabaseRow | None:
        if self._prefetched_values is not None:
            values = self._prefetched_values
            self._prefetched_values = None
            return self._make_row(values)
        values = self._cursor.fetchone()
        if values is None:
            return None
        return self._make_row(values)

    def fetchall(self) -> Sequence[DatabaseRow]:
        buffered: tuple[Sequence[Any], ...] = (
            (self._prefetched_values,) if self._prefetched_values is not None else ()
        )
        self._prefetched_values = None
        return tuple(self._make_row(values) for values in (*buffered, *self._cursor.fetchall()))

    def _make_row(self, values: Sequence[Any]) -> PostgreSQLRow:
        return PostgreSQLRow(self._column_names, tuple(values))


class PostgreSQLConnection:
    """Connection adapter exposing qmark parameters and XACIONA row semantics.

    The adapter translates the limited, inventoried SQLite SQL forms used by
    XACIONA into PostgreSQL equivalents. Conflict semantics that are not safely
    equivalent (notably INSERT OR REPLACE) must be expressed as explicit UPSERT
    statements in shared application SQL.
    """

    def __init__(
        self,
        connection: Any,
        *,
        release_callback: Callable[[Any], None] | None = None,
    ):
        self._connection = connection
        self._release_callback = release_callback
        self._closed = False

    def execute(
        self,
        sql: str,
        parameters: DatabaseParameters = (),
        /,
    ) -> DatabaseCursor:
        compatible_sql = _translate_sqlite_compatibility(sql)
        lastrowid_from_returning = _is_insert_returning_id(compatible_sql)
        translated_sql, translated_parameters = _translate_query(compatible_sql, parameters)
        cursor = self._connection.cursor()
        cursor.execute(translated_sql, translated_parameters)
        return PostgreSQLCursor(cursor, lastrowid_from_returning=lastrowid_from_returning)

    def executemany(
        self,
        sql: str,
        parameters: DatabaseBatch,
        /,
    ) -> DatabaseCursor:
        compatible_sql = _translate_sqlite_compatibility(sql)
        parameter_iterator = iter(parameters)
        try:
            first_parameters = next(parameter_iterator)
        except StopIteration:
            translated_sql = _translate_many_query(compatible_sql)
            parameter_sets = ()
        else:
            if isinstance(first_parameters, Mapping):
                translated_sql, _ = _translate_named_query(compatible_sql, first_parameters)
            else:
                translated_sql, _ = _translate_query(compatible_sql, first_parameters)
            parameter_sets = chain((first_parameters,), parameter_iterator)
        cursor = self._connection.cursor()
        cursor.executemany(translated_sql, parameter_sets)
        return PostgreSQLCursor(cursor)

    def execute_script(self, script: str) -> None:
        """Execute backend-owned SQL without bind parameters."""
        if not isinstance(script, str) or not script.strip():
            raise ValueError("Database schema script must be a non-empty string")
        cursor = self._connection.cursor()
        # Psycopg's simple-query path (prepare=False, no params) supports
        # backend-owned multi-statement scripts without interpolation.
        cursor.execute(script, prepare=False)

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        """Release the connection exactly once, returning pooled leases safely."""
        if self._closed:
            return
        self._closed = True
        release_callback = self._release_callback
        self._release_callback = None
        if release_callback is not None:
            try:
                release_callback(self._connection)
            except Exception:
                # If the pool cannot accept the connection, close the physical
                # connection rather than leaking an unusable lease.
                try:
                    self._connection.close()
                except Exception:
                    pass
                raise
        else:
            self._connection.close()


def _load_driver():
    """Import Psycopg only when PostgreSQL is actually selected and used."""
    global _DRIVER, _DRIVER_ERRORS_REGISTERED
    if _DRIVER is not None:
        return _DRIVER
    with _DRIVER_LOCK:
        if _DRIVER is not None:
            return _DRIVER
        try:
            driver = importlib.import_module("psycopg")
        except ModuleNotFoundError as exc:
            if exc.name != "psycopg":
                raise
            raise DatabaseConfigurationError(
                "The PostgreSQL backend requires Psycopg 3. Install the runtime "
                "dependencies with 'python -m pip install -r requirements.txt'."
            ) from exc

        if not _DRIVER_ERRORS_REGISTERED:
            errors = getattr(driver, "errors", None)
            transaction_rollback = getattr(errors, "TransactionRollback", None)
            connection_error_types = tuple(
                exception_type
                for exception_name in (
                    "ConnectionException",
                    "ConnectionFailure",
                    "ConnectionDoesNotExist",
                    "ConnectionTimeout",
                )
                if isinstance((exception_type := getattr(errors, exception_name, None)), type)
            )
            register_database_driver_errors(
                integrity=(driver.IntegrityError,),
                connection=connection_error_types,
                operational=(driver.OperationalError,),
                programming=(driver.ProgrammingError,),
                transaction=(transaction_rollback,) if isinstance(transaction_rollback, type) else (),
                database=(driver.Error,),
            )
            _DRIVER_ERRORS_REGISTERED = True
        _DRIVER = driver
        return driver



from .postgresql_sql import (
    _is_insert_returning_id,
    _scan_sql,
    _translate_many_query,
    _translate_named_query,
    _translate_query,
    _translate_sqlite_compatibility,
)

class PostgreSQLBackend:
    """Psycopg 3 implementation of the XACIONA database backend contract."""

    name = "postgresql"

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

    def _connection_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {
            "host": self.settings.postgres_host,
            "port": self.settings.postgres_port,
            "dbname": self.settings.postgres_database,
            "user": self.settings.postgres_user,
            "password": self.settings.postgres_password,
            "connect_timeout": _CONNECT_TIMEOUT_SECONDS,
            "application_name": _APPLICATION_NAME,
            "options": f"-c search_path={_APPLICATION_SCHEMA}",
        }
        if self.settings.postgres_ssl_mode:
            options["sslmode"] = self.settings.postgres_ssl_mode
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
                    max_waiting=max(1, self.settings.postgres_pool_max_size * 2),
                    reconnect_timeout=_POOL_RECONNECT_TIMEOUT_SECONDS,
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
                        pool.close(timeout=_POOL_CLOSE_TIMEOUT_SECONDS)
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
        """Check out a connection from the bounded pool."""
        pool = self._get_pool()
        try:
            connection = pool.getconn(timeout=self.settings.postgres_pool_timeout)
        except Exception as exc:
            raise DatabaseConnectionError(
                "XACIONA timed out or failed while waiting for a PostgreSQL pool connection. "
                "Check current database load and XACIONA_DB_POOL_MAX / XACIONA_DB_POOL_TIMEOUT.",
                original=exc,
            ) from exc
        return PostgreSQLConnection(connection, release_callback=pool.putconn)

    @contextmanager
    def transaction(self) -> Iterator[DatabaseConnection]:
        """Commit successful scopes and roll back failed scopes."""
        connection = self.connect()
        try:
            yield connection
        except BaseException:
            try:
                connection.rollback()
            except Exception:
                pass
            raise
        else:
            try:
                connection.commit()
            except BaseException:
                try:
                    connection.rollback()
                except Exception:
                    pass
                raise
        finally:
            connection.close()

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
                "PostgreSQL PG-3.3/PG-3.4 migration status requires the controlled "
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
        connection: PostgreSQLConnection | None = None
        healthy = False
        try:
            connection = self.connect()
            row = connection.execute("SELECT 1").fetchone()
            healthy = bool(row and row[0] == 1)
        except (DatabaseConfigurationError, DatabaseConnectionError):
            healthy = False
        except Exception as exc:
            driver = _DRIVER
            if driver is not None and isinstance(exc, driver.Error):
                healthy = False
            else:
                raise
        finally:
            if connection is not None:
                # SELECT starts a transaction under Psycopg's default
                # transaction mode. End it explicitly before returning the
                # lease so the pool doesn't have to log/reset an INTRANS
                # connection on every application health check. A failed
                # rollback also makes this health check unsuccessful.
                try:
                    connection.rollback()
                except Exception:
                    healthy = False
                finally:
                    connection.close()
        return healthy

    def close(self) -> None:
        """Close the pool and its worker threads during application shutdown."""
        with self._pool_lock:
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.close(timeout=_POOL_CLOSE_TIMEOUT_SECONDS)


__all__ = [
    "PostgreSQLBackend",
    "PostgreSQLConnection",
    "PostgreSQLCursor",
    "PostgreSQLRow",
]
