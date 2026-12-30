"""Centralized database configuration.

PostgreSQL connectivity, schema, migrations and pooling are implemented.
PostgreSQL is the default. SQLite requires explicit selection for legacy use.
"""
from __future__ import annotations

import math
import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .errors import DatabaseConfigurationError

_DEFAULT_BACKEND = "postgresql"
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
_DEFAULT_POSTGRES_CONNECT_TIMEOUT = 10
_MAX_POSTGRES_CONNECT_TIMEOUT = 300
_DEFAULT_POOL_RECONNECT_TIMEOUT = 30.0
_DEFAULT_POOL_CLOSE_TIMEOUT = 5.0
_DEFAULT_POOL_MAX_LIFETIME = 3600.0  # Psycopg default: one hour
_DEFAULT_POOL_MAX_IDLE = 600.0  # Psycopg default: ten minutes
_MAX_POOL_LIFECYCLE_TIMEOUT = 300.0
_MAX_POOL_MAX_LIFETIME = 604800.0  # Seven days
_MAX_POOL_MAX_IDLE = 86400.0  # One day
_MAX_POOL_WAITING = 10_000
_POSTGRES_SSL_MODES = frozenset(
    {"", "disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)


@dataclass(frozen=True, slots=True)
class DatabaseSettings:
    """Resolved immutable database settings.

    PostgreSQL pool values are validated during loading. The password is
    excluded from repr output so settings diagnostics cannot disclose a secret.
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
    # These defaults preserve the previously hard-coded backend behavior.
    postgres_pool_max_waiting: int = 20
    postgres_connect_timeout: int = _DEFAULT_POSTGRES_CONNECT_TIMEOUT
    postgres_pool_reconnect_timeout: float = _DEFAULT_POOL_RECONNECT_TIMEOUT
    postgres_pool_close_timeout: float = _DEFAULT_POOL_CLOSE_TIMEOUT
    postgres_pool_max_lifetime: float = _DEFAULT_POOL_MAX_LIFETIME
    postgres_pool_max_idle: float = _DEFAULT_POOL_MAX_IDLE
    postgres_ssl_root_cert: str = ""

    def estimated_postgres_pool_connection_budget(self, process_count: int = 1) -> int:
        """Return the pool's theoretical max connections across app processes.

        This is an operator-planning estimate, not a runtime connection limit.
        It excludes migration, administration, monitoring and other services.
        """
        if self.backend != "postgresql":
            raise ValueError("A PostgreSQL connection budget requires the PostgreSQL backend.")
        if isinstance(process_count, bool) or not isinstance(process_count, int) or process_count < 1:
            raise ValueError("process_count must be a positive integer.")
        return self.postgres_pool_max_size * process_count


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
    """Read a secret verbatim, or from an explicitly configured protected file."""
    file_name = xaciona_name + "_FILE"
    if file_name in environ:
        if xaciona_name in environ or standard_name in environ:
            raise DatabaseConfigurationError("Configure either a database password file or a password, not both.")
        try:
            path = Path(environ[file_name])
            if not path.is_absolute() or not path.is_file():
                raise OSError("invalid secret file")
            value = path.read_text(encoding="utf-8").removesuffix("\n").removesuffix("\r")
        except (OSError, UnicodeError, ValueError):
            raise DatabaseConfigurationError("Database password file is unavailable or invalid.") from None
        if not value or "\x00" in value:
            raise DatabaseConfigurationError("Database password file is empty or invalid.")
        return value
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


def _parse_float_setting(
    value: str,
    *,
    setting_name: str,
    minimum: float,
    maximum: float,
) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise DatabaseConfigurationError(
            f"{setting_name} must be a finite number of seconds between "
            f"{minimum:g} and {maximum:g}."
        ) from exc
    if not math.isfinite(parsed) or not minimum <= parsed <= maximum:
        raise DatabaseConfigurationError(
            f"{setting_name} must be a finite number of seconds between "
            f"{minimum:g} and {maximum:g}."
        )
    return parsed


def _resolve_data_dir(environ: Mapping[str, str], backend: str = "sqlite") -> Path:
    """Resolve the application data directory using the current XACIONA name.

    XACIONACHAT_DATA is the preferred replacement for OFFICECHAT_DATA.
    XACIONA_DATA remains supported for installations already using the newer
    XACIONA-prefixed setting. OFFICECHAT_DATA is retained as a deprecated
    fallback for older installations so their data is not silently relocated.
    PostgreSQL can use XACIONA_POSTGRES_DATA to keep its storage independent
    of the legacy SQLite directory.
    """
    if backend == "postgresql":
        postgres = environ.get("XACIONA_POSTGRES_DATA", "").strip()
        if postgres:
            return Path(postgres).expanduser().resolve()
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

    pool_timeout = _parse_float_setting(
        _setting(
            source,
            "XACIONA_DB_POOL_TIMEOUT",
            "DATABASE_POOL_TIMEOUT",
            str(_DEFAULT_POOL_TIMEOUT),
        ),
        setting_name="DATABASE_POOL_TIMEOUT",
        minimum=0.1,
        maximum=_MAX_POOL_TIMEOUT,
    )

    # Keep the legacy queue bound when this new setting is omitted. Explicit
    # configuration allows operators to budget queued requests per process.
    pool_max_waiting = _parse_integer_setting(
        _setting(
            source,
            "XACIONA_DB_POOL_MAX_WAITING",
            "DATABASE_POOL_MAX_WAITING",
            str(max(1, pool_max_size * 2)),
        ),
        setting_name="DATABASE_POOL_MAX_WAITING",
        minimum=1,
        maximum=_MAX_POOL_WAITING,
    )
    postgres_connect_timeout = _parse_integer_setting(
        _setting(
            source,
            "XACIONA_DB_CONNECT_TIMEOUT",
            "DATABASE_CONNECT_TIMEOUT",
            str(_DEFAULT_POSTGRES_CONNECT_TIMEOUT),
        ),
        setting_name="DATABASE_CONNECT_TIMEOUT",
        minimum=1,
        maximum=_MAX_POSTGRES_CONNECT_TIMEOUT,
    )
    pool_reconnect_timeout = _parse_float_setting(
        _setting(
            source,
            "XACIONA_DB_POOL_RECONNECT_TIMEOUT",
            "DATABASE_POOL_RECONNECT_TIMEOUT",
            str(_DEFAULT_POOL_RECONNECT_TIMEOUT),
        ),
        setting_name="DATABASE_POOL_RECONNECT_TIMEOUT",
        minimum=0.1,
        maximum=_MAX_POOL_LIFECYCLE_TIMEOUT,
    )
    pool_close_timeout = _parse_float_setting(
        _setting(
            source,
            "XACIONA_DB_POOL_CLOSE_TIMEOUT",
            "DATABASE_POOL_CLOSE_TIMEOUT",
            str(_DEFAULT_POOL_CLOSE_TIMEOUT),
        ),
        setting_name="DATABASE_POOL_CLOSE_TIMEOUT",
        minimum=0.1,
        maximum=_MAX_POOL_LIFECYCLE_TIMEOUT,
    )
    pool_max_lifetime = _parse_float_setting(
        _setting(
            source,
            "XACIONA_DB_POOL_MAX_LIFETIME",
            "DATABASE_POOL_MAX_LIFETIME",
            str(_DEFAULT_POOL_MAX_LIFETIME),
        ),
        setting_name="DATABASE_POOL_MAX_LIFETIME",
        minimum=1.0,
        maximum=_MAX_POOL_MAX_LIFETIME,
    )
    pool_max_idle = _parse_float_setting(
        _setting(
            source,
            "XACIONA_DB_POOL_MAX_IDLE",
            "DATABASE_POOL_MAX_IDLE",
            str(_DEFAULT_POOL_MAX_IDLE),
        ),
        setting_name="DATABASE_POOL_MAX_IDLE",
        minimum=1.0,
        maximum=_MAX_POOL_MAX_IDLE,
    )
    if pool_max_idle > pool_max_lifetime:
        raise DatabaseConfigurationError(
            "DATABASE_POOL_MAX_IDLE cannot be greater than DATABASE_POOL_MAX_LIFETIME."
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

    data_dir = _resolve_data_dir(source, backend)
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
        postgres_ssl_root_cert=_setting(source, "XACIONA_DB_SSL_ROOT_CERT", "DATABASE_SSL_ROOT_CERT", ""),
        postgres_pool_max_waiting=pool_max_waiting,
        postgres_connect_timeout=postgres_connect_timeout,
        postgres_pool_reconnect_timeout=pool_reconnect_timeout,
        postgres_pool_close_timeout=pool_close_timeout,
        postgres_pool_max_lifetime=pool_max_lifetime,
        postgres_pool_max_idle=pool_max_idle,
    )


DATABASE_SETTINGS = load_database_settings()
