"""Psycopg DB-API connection adapters and lazy driver loading."""
from __future__ import annotations

import importlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from threading import Lock
from time import perf_counter
from typing import Any, Callable

from ..contracts import DatabaseBatch, DatabaseCursor, DatabaseParameters, DatabaseRow
from ..errors import DatabaseConfigurationError, register_database_driver_errors
from .postgresql_sql import (
    _is_insert_returning_id,
    _translate_many_query,
    _translate_named_query,
    _translate_query,
    _translate_sqlite_compatibility,
)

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

    def __init__(
        self,
        cursor: Any,
        *,
        lastrowid_from_returning: bool = False,
        ensure_open: Callable[[], None] | None = None,
    ):
        self._cursor = cursor
        self._ensure_open_callback = ensure_open
        description = cursor.description or ()
        self._column_names = tuple(str(column.name) for column in description)
        self._prefetched_values: tuple[Any, ...] | None = None
        if lastrowid_from_returning and description:
            values = cursor.fetchone()
            if values is not None:
                self._prefetched_values = tuple(values)

    def _ensure_open(self) -> None:
        if self._ensure_open_callback is not None:
            self._ensure_open_callback()

    def __iter__(self) -> Iterator[DatabaseRow]:
        """Iterate result rows, matching sqlite3.Cursor iteration semantics."""
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    @property
    def rowcount(self) -> int:
        self._ensure_open()
        return int(self._cursor.rowcount)

    @property
    def lastrowid(self) -> int | None:
        self._ensure_open()
        if self._prefetched_values is None:
            return None
        value = self._prefetched_values[0]
        return int(value) if value is not None else None

    def fetchone(self) -> DatabaseRow | None:
        self._ensure_open()
        if self._prefetched_values is not None:
            values = self._prefetched_values
            self._prefetched_values = None
            return self._make_row(values)
        values = self._cursor.fetchone()
        if values is None:
            return None
        return self._make_row(values)

    def fetchall(self) -> Sequence[DatabaseRow]:
        self._ensure_open()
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
        query_observer: Callable[[float, bool], None] | None = None,
    ):
        self._connection = connection
        self._release_callback = release_callback
        self._query_observer = query_observer
        self._closed = False
        self._discard_on_close = False

    def _observe_query(self, started: float, succeeded: bool) -> None:
        observer = self._query_observer
        if observer is None:
            return
        try:
            observer(max(0.0, (perf_counter() - started) * 1000.0), succeeded)
        except Exception:
            # Diagnostic accounting must never change application query behavior.
            pass

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("The PostgreSQL connection lease has already been released.")

    def discard(self) -> None:
        """Mark this physical connection for disposal when its lease is released.

        Psycopg's pool detects a closed connection returned via ``putconn()``
        and replaces it. Returning the closed lease is important: simply
        closing the driver connection would leave the pool's checkout count
        unbalanced.
        """
        if not self._closed:
            self._discard_on_close = True

    def execute(
        self,
        sql: str,
        parameters: DatabaseParameters = (),
        /,
    ) -> DatabaseCursor:
        self._ensure_open()
        compatible_sql = _translate_sqlite_compatibility(sql)
        lastrowid_from_returning = _is_insert_returning_id(compatible_sql)
        translated_sql, translated_parameters = _translate_query(compatible_sql, parameters)
        started = perf_counter()
        try:
            cursor = self._connection.cursor()
            cursor.execute(translated_sql, translated_parameters)
        except BaseException:
            self._observe_query(started, False)
            raise
        self._observe_query(started, True)
        return PostgreSQLCursor(
            cursor,
            lastrowid_from_returning=lastrowid_from_returning,
            ensure_open=self._ensure_open,
        )

    def executemany(
        self,
        sql: str,
        parameters: DatabaseBatch,
        /,
    ) -> DatabaseCursor:
        self._ensure_open()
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
        started = perf_counter()
        try:
            cursor = self._connection.cursor()
            cursor.executemany(translated_sql, parameter_sets)
        except BaseException:
            self._observe_query(started, False)
            raise
        self._observe_query(started, True)
        return PostgreSQLCursor(cursor, ensure_open=self._ensure_open)

    def execute_script(self, script: str) -> None:
        """Execute backend-owned SQL without bind parameters."""
        self._ensure_open()
        if not isinstance(script, str) or not script.strip():
            raise ValueError("Database schema script must be a non-empty string")
        cursor = self._connection.cursor()
        # Psycopg's simple-query path (prepare=False, no params) supports
        # backend-owned multi-statement scripts without interpolation.
        cursor.execute(script, prepare=False)

    def commit(self) -> None:
        self._ensure_open()
        self._connection.commit()

    def rollback(self) -> None:
        self._ensure_open()
        self._connection.rollback()

    def close(self) -> None:
        """Release the lease exactly once, returning pooled connections safely."""
        if self._closed:
            return
        self._closed = True
        release_callback = self._release_callback
        self._release_callback = None

        close_error: Exception | None = None
        if self._discard_on_close or release_callback is None:
            try:
                self._connection.close()
            except Exception as exc:
                close_error = exc

        if release_callback is not None:
            try:
                # Even a deliberately closed connection must be returned to
                # putconn(): Psycopg then accounts for the lease and replaces
                # the unusable physical connection in the pool.
                release_callback(self._connection)
            except Exception:
                # The pool rejected the lease. Ensure its physical connection
                # cannot be reused, then preserve the pool's original error.
                try:
                    self._connection.close()
                except Exception:
                    pass
                raise

        if close_error is not None:
            raise close_error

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

def _add_cleanup_error_note(
    primary_error: BaseException,
    operation: str,
    cleanup_error: BaseException,
) -> None:
    """Annotate a primary exception without replacing it or leaking SQL data."""
    add_note = getattr(primary_error, "add_note", None)
    if callable(add_note):
        add_note(
            f"{operation} also failed ({type(cleanup_error).__name__}); "
            "the original exception was preserved."
        )


def _get_loaded_driver() -> Any | None:
    """Return the lazily loaded driver without triggering a new import."""
    return _DRIVER


__all__ = ["PostgreSQLRow", "PostgreSQLCursor", "PostgreSQLConnection"]
