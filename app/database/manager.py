"""Select and manage the active XACIONA database backend."""
from __future__ import annotations

from threading import RLock

from .config import DATABASE_SETTINGS, DatabaseSettings
from .contracts import DatabaseBackend
from .errors import DatabaseConfigurationError
from .backends.postgresql import PostgreSQLBackend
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
            backend = PostgreSQLBackend(resolved)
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

    SQLite owns no persistent pool resources. The PostgreSQL adapter closes
    its Psycopg connection pool during application shutdown.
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


def database_pool_diagnostics(settings: DatabaseSettings | None = None) -> dict[str, object]:
    """Return a safe backend diagnostics snapshot without opening connections.

    PostgreSQL supplies aggregate pool and operation metrics. SQLite has no
    connection pool, so it reports that pooling diagnostics are not applicable.
    This helper is intended for local/authorized diagnostics, not a public API.
    """
    resolved = settings or DATABASE_SETTINGS
    backend = get_database_backend(resolved)
    diagnostics = getattr(backend, "pool_diagnostics", None)
    if callable(diagnostics):
        return diagnostics()
    return {
        "backend": resolved.backend,
        "pool_initialized": False,
        "pool_stats_available": False,
        "reason": "connection_pool_not_used_by_this_backend",
    }
