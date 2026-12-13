"""Backend-neutral database errors and driver-exception classification.

Application code should depend on these errors rather than importing a
specific database driver's exception classes. Concrete backends register their
own driver exception types at their lazy driver boundary.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable


class DatabaseError(RuntimeError):
    """Base class for errors exposed by the XACIONA database layer."""

    def __init__(self, message: str = "Database operation failed", *, original: BaseException | None = None):
        super().__init__(message)
        self.original = original


class DatabaseConfigurationError(DatabaseError):
    """Raised when database settings are invalid or unsupported."""


class DatabaseIntegrityError(DatabaseError):
    """Raised/classified when a constraint or integrity rule is violated."""


class DatabaseOperationalError(DatabaseError):
    """Raised/classified for operational database failures."""


class DatabaseConnectionError(DatabaseOperationalError):
    """Raised/classified when a database connection cannot be established."""


class DatabaseInitializationError(DatabaseOperationalError):
    """Raised when database startup or schema initialization cannot complete."""


class DatabaseProgrammingError(DatabaseError):
    """Raised/classified for invalid SQL or database API usage."""


class DatabaseTransactionError(DatabaseOperationalError):
    """Raised when a transaction cannot be completed safely."""


# Driver categories are registered at the backend boundary. Keeping this list
# here means application services never need to import sqlite3 or psycopg.
_DRIVER_ERROR_TYPES: dict[str, list[type[BaseException]]] = {
    "integrity": [sqlite3.IntegrityError],
    "connection": [],
    "operational": [sqlite3.OperationalError],
    "programming": [sqlite3.ProgrammingError],
    "transaction": [],
    "database": [sqlite3.DatabaseError],
}

_ERROR_CLASSES: dict[str, type[DatabaseError]] = {
    "integrity": DatabaseIntegrityError,
    "connection": DatabaseConnectionError,
    "operational": DatabaseOperationalError,
    "programming": DatabaseProgrammingError,
    "transaction": DatabaseTransactionError,
    "database": DatabaseError,
}


def register_database_driver_errors(
    *,
    integrity: Iterable[type[BaseException]] = (),
    connection: Iterable[type[BaseException]] = (),
    operational: Iterable[type[BaseException]] = (),
    programming: Iterable[type[BaseException]] = (),
    transaction: Iterable[type[BaseException]] = (),
    database: Iterable[type[BaseException]] = (),
) -> None:
    """Register exception classes exposed by a database driver.

    The PostgreSQL backend registers Psycopg's exception classes lazily, so
    SQLite-only installations can still import the database package without
    importing the PostgreSQL driver. Re-registering the same class is harmless.
    """
    supplied = {
        "integrity": integrity,
        "connection": connection,
        "operational": operational,
        "programming": programming,
        "transaction": transaction,
        "database": database,
    }
    for category, exception_types in supplied.items():
        for exception_type in exception_types:
            if not isinstance(exception_type, type) or not issubclass(exception_type, Exception):
                raise TypeError(f"{category} driver errors must be exception classes (subclasses of Exception)")
            if exception_type not in _DRIVER_ERROR_TYPES[category]:
                _DRIVER_ERROR_TYPES[category].append(exception_type)


def normalize_database_error(error: BaseException) -> DatabaseError | None:
    """Return a backend-neutral representation, or ``None`` if not a DB error.

    This function classifies rather than silently swallowing the original
    exception. Callers should re-raise unknown errors unchanged.
    """
    if isinstance(error, DatabaseError):
        return error

    # Check the more specific categories before their broader base classes.
    for category in ("integrity", "connection", "transaction", "operational", "programming", "database"):
        if isinstance(error, tuple(_DRIVER_ERROR_TYPES[category])):
            error_class = _ERROR_CLASSES[category]
            return error_class(str(error) or error_class.__name__, original=error)
    return None


def is_database_integrity_error(error: BaseException) -> bool:
    """Return whether an exception represents a database integrity violation."""
    return isinstance(normalize_database_error(error), DatabaseIntegrityError)




class DatabaseMigrationError(DatabaseInitializationError):
    """Raised when schema migration history is invalid or cannot be applied."""
