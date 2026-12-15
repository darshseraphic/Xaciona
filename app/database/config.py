"""Centralized database configuration.

PostgreSQL connectivity, schema, versioned migrations, SQL compatibility,
connection pooling and application integration are implemented. SQLite remains
the default/production backend while PG-4–PG-9 data migration and PG-10
production cutover acceptance remain outstanding.
"""
from __future__ import annotations

import math
import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .errors import DatabaseConfigurationError

_DEFAULT_BACKEND = "sqlite"
_SUPPORTED_BACKENDS = frozenset({"sqlite", "postgresql"})
_DEFAULT_DATA_DIR = "data"
_DEFAULT_SQLITE_TIMEOUT = 15.0
_MAX_SQLITE_TIMEOUT = 300.0
_DEFAULT_POSTGRES_PORT = 5432
_DEFAULT_POSTGRES_DATABASE = "xaciona"
_DEFAULT_POOL_MIN_SIZE = 2
_DEFAULT_POOL_MAX_SIZE = 10
_DEFAULT_POOL_TIMEOUT = 10.0
_MAX_POOL_TIMEOUT = 300.0
_POSTGRES_SSL_MODES = frozenset(
    {"", "disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)


@dataclass(frozen=True, slots=True)
class DatabaseSettings:
    """Resolved immutable database settings.

    PostgreSQL values are configuration-only in PG-1. The password is excluded
    from repr output so accidental settings logging cannot disclose a secret.
    """

    backend: str
    data_dir: Path
    sqlite_path: Path
    sqlite_timeout: float
    postgres_host: str
    postgres_port: int
    postgres_database: str
    postgres_user: str
    postgres_password: str = field(repr=False)
    postgres_pool_min_size: int = 2
    postgres_pool_max_size: int = 10
    postgres_pool_timeout: float = _DEFAULT_POOL_TIMEOUT
    postgres_ssl_mode: str = ""


def _setting(
    environ: Mapping[str, str],
    xaciona_name: str,
    standard_name: str,
    default: str,
) -> str:
    """Read XACIONA-prefixed configuration before its standard alias."""
    if xaciona_name in environ:
        return str(environ[xaciona_name]).strip()
    if standard_name in environ:
        return str(environ[standard_name]).strip()
    return default


def _secret_setting(
    environ: Mapping[str, str],
    xaciona_name: str,
    standard_name: str,
) -> str:
    """Read a secret verbatim; leading/trailing spaces can be significant."""
    if xaciona_name in environ:
        return str(environ[xaciona_name])
    if standard_name in environ:
        return str(environ[standard_name])
    return ""


def _parse_integer_setting(
    value: str,
    *,
    setting_name: str,
    minimum: int,
    maximum: int,
) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise DatabaseConfigurationError(
            f"{setting_name} must be an integer between {minimum} and {maximum}."
        ) from exc
    if not minimum <= parsed <= maximum:
        raise DatabaseConfigurationError(
            f"{setting_name} must be an integer between {minimum} and {maximum}."
        )
    return parsed


def _resolve_data_dir(environ: Mapping[str, str]) -> Path:
    """Resolve the application data directory using the current XACIONA name.

    XACIONACHAT_DATA is the preferred replacement for OFFICECHAT_DATA.
    XACIONA_DATA remains supported for installations already using the newer
    XACIONA-prefixed setting. OFFICECHAT_DATA is retained as a deprecated
    fallback for older installations so their data is not silently relocated.
    """
    preferred = environ.get("XACIONACHAT_DATA", "").strip()
    if preferred:
        return Path(preferred).expanduser().resolve()

    current = environ.get("XACIONA_DATA", "").strip()
    if current:
        return Path(current).expanduser().resolve()

    legacy = environ.get("OFFICECHAT_DATA", "").strip()
    if legacy:
        warnings.warn(
            "OFFICECHAT_DATA is deprecated; rename it to XACIONACHAT_DATA. "
            "XACIONA_DATA is also accepted for compatibility.",
            DeprecationWarning,
            stacklevel=3,
        )
        return Path(legacy).expanduser().resolve()

    return Path(_DEFAULT_DATA_DIR).expanduser().resolve()


def load_database_settings(
    environ: Mapping[str, str] | None = None,
) -> DatabaseSettings:
    """Load and validate SQLite and PostgreSQL settings from environment.

    Both ``XACIONA_DB_*`` and the conventional ``DATABASE_*`` names are
    accepted. XACIONA-prefixed names take precedence when both are present.
    Selecting PostgreSQL constructs its backend adapter. Schema initialization
    and versioned migrations are controlled by the dedicated migrator identity;
    production cutover remains gated by PG-10 acceptance.
    """
    source = os.environ if environ is None else environ

    backend = _setting(
        source, "XACIONA_DB_BACKEND", "DATABASE_BACKEND", _DEFAULT_BACKEND
    ).lower() or _DEFAULT_BACKEND
    if backend not in _SUPPORTED_BACKENDS:
        raise DatabaseConfigurationError(
            f"Unsupported database backend {backend!r}. Supported configuration "
            "values are 'sqlite' and 'postgresql'."
        )

    raw_timeout = source.get(
        "XACIONA_DB_TIMEOUT", source.get("DATABASE_TIMEOUT", str(_DEFAULT_SQLITE_TIMEOUT))
    ).strip()
    try:
        sqlite_timeout = float(raw_timeout)
    except (TypeError, ValueError) as exc:
        raise DatabaseConfigurationError(
            "XACIONA_DB_TIMEOUT (or DATABASE_TIMEOUT) must be a number of seconds "
            f"between 0 and {_MAX_SQLITE_TIMEOUT:g}."
        ) from exc

    if not math.isfinite(sqlite_timeout) or not 0 <= sqlite_timeout <= _MAX_SQLITE_TIMEOUT:
        raise DatabaseConfigurationError(
            "XACIONA_DB_TIMEOUT (or DATABASE_TIMEOUT) must be a finite number "
            f"of seconds between 0 and {_MAX_SQLITE_TIMEOUT:g}."
        )

    postgres_port = _parse_integer_setting(
        _setting(source, "XACIONA_DB_PORT", "DATABASE_PORT", str(_DEFAULT_POSTGRES_PORT)),
        setting_name="DATABASE_PORT",
        minimum=1,
        maximum=65535,
    )
    pool_min_size = _parse_integer_setting(
        _setting(source, "XACIONA_DB_POOL_MIN", "DATABASE_POOL_MIN", str(_DEFAULT_POOL_MIN_SIZE)),
        setting_name="DATABASE_POOL_MIN",
        minimum=0,
        maximum=1000,
    )
    pool_max_size = _parse_integer_setting(
        _setting(source, "XACIONA_DB_POOL_MAX", "DATABASE_POOL_MAX", str(_DEFAULT_POOL_MAX_SIZE)),
        setting_name="DATABASE_POOL_MAX",
        minimum=1,
        maximum=1000,
    )
    if pool_min_size > pool_max_size:
        raise DatabaseConfigurationError(
            "DATABASE_POOL_MIN cannot be greater than DATABASE_POOL_MAX."
        )

    raw_pool_timeout = _setting(
        source,
        "XACIONA_DB_POOL_TIMEOUT",
        "DATABASE_POOL_TIMEOUT",
        str(_DEFAULT_POOL_TIMEOUT),
    )
    try:
        pool_timeout = float(raw_pool_timeout)
    except (TypeError, ValueError) as exc:
        raise DatabaseConfigurationError(
            "DATABASE_POOL_TIMEOUT must be a finite number of seconds between "
            f"0.1 and {_MAX_POOL_TIMEOUT:g}."
        ) from exc
    if not math.isfinite(pool_timeout) or not 0.1 <= pool_timeout <= _MAX_POOL_TIMEOUT:
        raise DatabaseConfigurationError(
            "DATABASE_POOL_TIMEOUT must be a finite number of seconds between "
            f"0.1 and {_MAX_POOL_TIMEOUT:g}."
        )

    ssl_mode = _setting(
        source, "XACIONA_DB_SSL_MODE", "DATABASE_SSL_MODE", ""
    ).lower()
    if ssl_mode not in _POSTGRES_SSL_MODES:
        allowed = ", ".join(sorted(mode for mode in _POSTGRES_SSL_MODES if mode))
        raise DatabaseConfigurationError(
            f"DATABASE_SSL_MODE must be one of: {allowed}, or empty."
        )

    postgres_database = _setting(
        source,
        "XACIONA_DB_NAME",
        "DATABASE_NAME",
        _DEFAULT_POSTGRES_DATABASE,
    )
    if not postgres_database:
        raise DatabaseConfigurationError("DATABASE_NAME must not be empty.")

    data_dir = _resolve_data_dir(source)
    return DatabaseSettings(
        backend=backend,
        data_dir=data_dir,
        sqlite_path=data_dir / "officechat.db",
        sqlite_timeout=sqlite_timeout,
        postgres_host=_setting(source, "XACIONA_DB_HOST", "DATABASE_HOST", ""),
        postgres_port=postgres_port,
        postgres_database=postgres_database,
        postgres_user=_setting(source, "XACIONA_DB_USER", "DATABASE_USER", ""),
        postgres_password=_secret_setting(source, "XACIONA_DB_PASSWORD", "DATABASE_PASSWORD"),
        postgres_pool_min_size=pool_min_size,
        postgres_pool_max_size=pool_max_size,
        postgres_pool_timeout=pool_timeout,
        postgres_ssl_mode=ssl_mode,
    )


DATABASE_SETTINGS = load_database_settings()
