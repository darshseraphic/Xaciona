"""Select and manage the active XACIONA database backend."""
from __future__ import annotations

from threading import RLock

from .config import DATABASE_SETTINGS, DatabaseSettings
from .contracts import DatabaseBackend
from .errors import DatabaseConfigurationError
from .backends.sqlite import SQLiteBackend

_BACKEND_CACHE: dict[DatabaseSettings, DatabaseBackend] = {}
_BACKEND_LOCK = RLock()


def get_database_backend(settings: DatabaseSettings | None = None) -> DatabaseBackend:
    """Return the cached backend matching the supplied/current settings."""
    resolved = settings or DATABASE_SETTINGS
    with _BACKEND_LOCK:
        backend = _BACKEND_CACHE.get(resolved)
        if backend is not None:
            return backend

        if resolved.backend == "sqlite":
            backend = SQLiteBackend(resolved)
        elif resolved.backend == "postgresql":
            raise DatabaseConfigurationError(
                "PostgreSQL connection settings are recognized, but the PostgreSQL "
                "backend is not implemented yet. Keep XACIONA_DB_BACKEND=sqlite "
                "until the PostgreSQL driver, schema and migrations are delivered."
            )
        else:
            raise DatabaseConfigurationError(
                f"Database backend {resolved.backend!r} is not implemented in this XACIONA build."
            )

        _BACKEND_CACHE[resolved] = backend
        return backend


def database_health_check(settings: DatabaseSettings | None = None) -> bool:
    """Run a lightweight health check against the selected backend."""
    return get_database_backend(settings).health_check()


def close_database_backend(settings: DatabaseSettings | None = None) -> None:
    """Close backend-owned resources and clear cached backend instances.

    SQLite currently owns no persistent resources. This lifecycle hook is
    intentionally present so future pooled backends can close their pools
    cleanly during application shutdown.
    """
    with _BACKEND_LOCK:
        if settings is not None:
            backend = _BACKEND_CACHE.pop(settings, None)
            if backend is not None:
                backend.close()
            return

        backends = tuple(_BACKEND_CACHE.values())
        _BACKEND_CACHE.clear()
        for backend in backends:
            backend.close()
