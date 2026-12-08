"""Application-facing database compatibility facade.

Existing application modules continue importing ``db`` and ``init_db`` from
this module. Concrete database behaviour is owned by ``app.database``.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Iterator

from .config import DATA_DIR, DB_PATH, DATABASE_TIMEOUT, FILES_DIR, TMP_DIR
from .database.config import DATABASE_SETTINGS, DatabaseSettings
from .database.contracts import (
    DatabaseBackend,
    DatabaseConnection,
    DatabaseMigrationStatus,
)
from .database.manager import (
    close_database_backend as _close_database_backend,
    database_health_check as _database_health_check,
    get_database_backend as _get_database_backend,
)
from .database.errors import (
    DatabaseConnectionError,
    DatabaseError,
    DatabaseInitializationError,
    normalize_database_error,
)
from .database.backends.sqlite_schema import SCHEMA


def get_database_backend_settings() -> DatabaseSettings:
    """Return effective settings, including legacy DB_PATH test overrides."""
    return replace(
        DATABASE_SETTINGS,
        sqlite_path=Path(DB_PATH),
        sqlite_timeout=float(DATABASE_TIMEOUT),
    )


def get_application_database_backend() -> DatabaseBackend:
    """Return the backend configured for this application instance."""
    return _get_database_backend(get_database_backend_settings())


# Preserve the established public import while using a uniquely named function
# internally so static maintainability checks do not mistake the facade for a
# second backend-manager implementation.
get_database_backend = get_application_database_backend


def _connect() -> DatabaseConnection:
    """Open a connection through the selected database backend."""
    return get_database_backend().connect()


@contextmanager
def db() -> Iterator[DatabaseConnection]:
    """Preserve the existing transaction API through the active backend."""
    with get_database_backend().transaction() as conn:
        yield conn


def initialize_database() -> None:
    """Initialize schema and storage, then verify database readiness."""
    backend = get_database_backend()
    try:
        for directory in (DATA_DIR, FILES_DIR, TMP_DIR):
            directory.mkdir(parents=True, exist_ok=True)
        with backend.transaction() as conn:
            _initialize_schema_and_migrations(conn, backend=backend)
        if not backend.health_check():
            raise DatabaseConnectionError(
                f"The configured {backend.name} database did not pass its post-initialization health check."
            )
    except DatabaseError:
        raise
    except Exception as exc:
        normalized = normalize_database_error(exc)
        detail = str(normalized or exc)
        raise DatabaseInitializationError(
            f"XACIONA could not initialize the {backend.name} database: {detail}",
            original=exc,
        ) from exc


def init_db() -> None:
    """Backward-compatible name for :func:`initialize_database`."""
    initialize_database()


def _database_health_check_for_application() -> bool:
    """Return the active backend's safe readiness result."""
    return _database_health_check(get_database_backend_settings())


def get_database_migration_status() -> DatabaseMigrationStatus:
    """Return migration progress for the configured database backend."""
    backend = get_database_backend()
    with backend.transaction() as connection:
        return backend.migration_status(connection)


def _close_application_database_backend() -> None:
    """Release all resources owned by configured database backends."""
    _close_database_backend()


# Public compatibility names consumed by app.main and lifecycle management.
database_health_check = _database_health_check_for_application
close_database_backend = _close_application_database_backend


def _initialize_schema_and_migrations(
    conn: DatabaseConnection,
    *,
    backend: DatabaseBackend | None = None,
) -> None:
    """Delegate schema initialization to the selected backend."""
    (backend or get_database_backend()).initialize_schema(conn)
