"""Database configuration, contracts and error abstractions for XACIONA."""
from .contracts import (
    DatabaseBackend,
    DatabaseConnection,
    DatabaseCursor,
    DatabaseMigrationStatus,
    DatabaseRow,
    DatabaseTransaction,
)
from .manager import (
    close_database_backend,
    database_health_check,
    database_pool_diagnostics,
    get_database_backend,
)
from .backends.postgresql import PostgreSQLBackend
from .backends.sqlite import SQLiteBackend
from .backends.sqlite_migrations import (
    MigrationRecord,
    MigrationStatus,
    SQLiteMigration,
    get_sqlite_migration_status,
)
from .errors import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseError,
    DatabaseIntegrityError,
    DatabaseInitializationError,
    DatabaseMigrationError,
    DatabaseOperationalError,
    DatabaseProgrammingError,
    DatabaseTransactionError,
    is_database_integrity_error,
    normalize_database_error,
    register_database_driver_errors,
)

__all__ = [
    "DatabaseBackend",
    "DatabaseConnection",
    "DatabaseCursor",
    "DatabaseMigrationStatus",
    "DatabaseRow",
    "DatabaseTransaction",
    "SQLiteBackend",
    "PostgreSQLBackend",
    "SQLiteMigration",
    "MigrationRecord",
    "MigrationStatus",
    "get_sqlite_migration_status",
    "get_database_backend",
    "database_health_check",
    "database_pool_diagnostics",
    "close_database_backend",
    "DatabaseConfigurationError",
    "DatabaseConnectionError",
    "DatabaseError",
    "DatabaseIntegrityError",
    "DatabaseInitializationError",
    "DatabaseMigrationError",
    "DatabaseOperationalError",
    "DatabaseProgrammingError",
    "DatabaseTransactionError",
    "is_database_integrity_error",
    "normalize_database_error",
    "register_database_driver_errors",
]
