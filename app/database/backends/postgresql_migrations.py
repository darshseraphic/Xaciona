"""Versioned, forward-only PostgreSQL migrations for XACIONA.

PG-3.4 starts from the PG-3.3 schema that has already been deployed. Migration
0001 records that verified schema as the baseline; it does not recreate tables
or import application rows. Future schema changes must be appended as new
PostgreSQLMigration entries and must never edit an applied migration.

The runner is deliberately migrator-only. It verifies session_user is
xaciona_migrator and uses SET LOCAL ROLE xaciona_owner inside the transaction.
The normal xaciona_app role must never run DDL or write the migration ledger.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from ..config import load_database_settings
from ..contracts import DatabaseConnection, DatabaseMigrationStatus
from ..errors import DatabaseInitializationError, DatabaseMigrationError
from .postgresql_schema import SCHEMA_SQL
from .postgresql_security_migration_sql import (
    PG7_SECURITY_FUNCTIONS_SQL,
    PG7_AUTH_RUNTIME_PRIVILEGES_SQL,
)
from .postgresql_pg9_admin_migration_sql import PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
from .postgresql_pg92_delete_migration_sql import PG92_SCOPED_ACCOUNT_DELETION_SQL
from .postgresql_pg92_member_security_sql import PG92_MEMBER_SECURITY_SQL
from .postgresql_pg92_member_delete_cleanup_sql import PG92_MEMBER_DELETE_CLEANUP_SQL

MIGRATION_TABLE = "xaciona_schema_migrations"
MIGRATOR_ROLE = "xaciona_migrator"
OWNER_ROLE = "xaciona_owner"
_REQUIRED_LEDGER_COLUMNS = frozenset({
    "version", "name", "checksum", "applied_at", "execution_time_ms",
})
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,63}$")
_LOCK_KEY_1 = 1480667977  # ASCII-like stable namespace: XACI
_LOCK_KEY_2 = 1330538832  # ASCII-like stable namespace: ONAP


@dataclass(frozen=True, slots=True)
class PostgreSQLMigration:
    version: str
    name: str
    apply: Callable[[DatabaseConnection, Any], None]
    checksum: str | None = None
    transactional: bool = True


@dataclass(frozen=True, slots=True)
class PostgreSQLMigrationRecord:
    version: str
    name: str
    checksum: str
    applied_at: str
    execution_time_ms: int


@dataclass(frozen=True, slots=True)
class PostgreSQLMigrationStatus:
    applied: tuple[PostgreSQLMigrationRecord, ...]
    pending: tuple[PostgreSQLMigration, ...]
    current_version: str | None

    @property
    def is_up_to_date(self) -> bool:
        return not self.pending


def _verify_pg33_baseline(connection: DatabaseConnection, backend: Any) -> None:
    """Record PG-3.3 only after its full table/column/index inventory validates."""
    validation = backend.validate_application_schema(connection)
    if not validation.is_valid:
        details: list[str] = []
        if validation.missing_tables:
            details.append("missing tables: " + ", ".join(validation.missing_tables))
        if validation.missing_columns:
            details.append(
                "missing columns: "
                + ", ".join(f"{table}.{column}" for table, column in validation.missing_columns)
            )
        if validation.missing_indexes:
            details.append("missing indexes: " + ", ".join(validation.missing_indexes))
        raise DatabaseMigrationError(
            "PG-3.3 schema validation failed; refusing to record the baseline. " + "; ".join(details)
        )


_PG33_BASELINE_CHECKSUM = hashlib.sha256(SCHEMA_SQL.encode("utf-8")).hexdigest()


def _apply_pg6_file_poll_workload_indexes(connection: DatabaseConnection, backend: Any) -> None:
    """Add selective indexes for high-volume file lookups and upload lifecycle queries.

    This is an additive forward-only migration. Existing PG-3.3 baseline DDL and
    its checksum remain immutable. PG-6 runs it transactionally on the isolated
    staging database before importing file metadata and blob references.
    """
    statements = (
        "CREATE INDEX IF NOT EXISTS idx_files_group_id ON xaciona.files (group_id)",
        "CREATE INDEX IF NOT EXISTS idx_files_uploader_id ON xaciona.files (uploader_id)",
        "CREATE INDEX IF NOT EXISTS idx_uploads_user_created ON xaciona.uploads (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_uploads_created ON xaciona.uploads (created_at)",
        "CREATE INDEX IF NOT EXISTS idx_poll_votes_poll_user ON xaciona.poll_votes (poll_id, user_id)",
    )
    for statement in statements:
        connection.execute(statement)


PG6_REQUIRED_INDEXES = (
    "idx_files_group_id",
    "idx_files_uploader_id",
    "idx_uploads_user_created",
    "idx_uploads_created",
    "idx_poll_votes_poll_user",
)





def _apply_pg7_security_hardening(connection: DatabaseConnection, backend: Any) -> None:
    """Install controlled audit/setting functions and least-privilege runtime grants."""
    connection.execute_script(PG7_SECURITY_FUNCTIONS_SQL)

_PG7_SECURITY_FUNCTIONS_CHECKSUM = hashlib.sha256(PG7_SECURITY_FUNCTIONS_SQL.encode("utf-8")).hexdigest()


# PG-7.7 demonstrated that the earlier PG-4 provisioning grants were only
# sufficient for read-only account preflight. Real application authentication
# also needs to read users, create/consume login challenges, and create/touch/
# expire sessions. Keep this as a new forward-only migration: 0003 is already
# deployed and its checksum must remain immutable.

_PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM = hashlib.sha256(
    PG7_AUTH_RUNTIME_PRIVILEGES_SQL.encode("utf-8")
).hexdigest()


def _apply_pg7_auth_runtime_privileges(connection: DatabaseConnection, backend: Any) -> None:
    """Grant only the account/session privileges required by PG-7.7 runtime."""
    connection.execute_script(PG7_AUTH_RUNTIME_PRIVILEGES_SQL)


_PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM = hashlib.sha256(
    PG9_ADMIN_ACCOUNT_OPERATIONS_SQL.encode("utf-8")
).hexdigest()


def _apply_pg9_admin_account_operations(connection: DatabaseConnection, backend: Any) -> None:
    """Install narrowly scoped SECURITY DEFINER account-management operations."""
    connection.execute_script(PG9_ADMIN_ACCOUNT_OPERATIONS_SQL)


_PG92_SCOPED_ACCOUNT_DELETION_CHECKSUM = hashlib.sha256(
    PG92_SCOPED_ACCOUNT_DELETION_SQL.encode("utf-8")
).hexdigest()


def _apply_pg92_scoped_account_deletion(connection: DatabaseConnection, backend: Any) -> None:
    """Move registration cleanup into the scoped SECURITY DEFINER deletion function."""
    connection.execute_script(PG92_SCOPED_ACCOUNT_DELETION_SQL)


_PG92_MEMBER_SECURITY_CHECKSUM = hashlib.sha256(
    PG92_MEMBER_SECURITY_SQL.encode("utf-8")
).hexdigest()


def _apply_pg92_scoped_member_security(connection: DatabaseConnection, backend: Any) -> None:
    """Install scoped member password and TOTP security operations."""
    connection.execute_script(PG92_MEMBER_SECURITY_SQL)


_PG92_MEMBER_DELETE_CLEANUP_CHECKSUM = hashlib.sha256(
    PG92_MEMBER_DELETE_CLEANUP_SQL.encode("utf-8")
).hexdigest()


def _apply_pg92_member_delete_cleanup(connection: DatabaseConnection, backend: Any) -> None:
    """Install the narrow PostgreSQL boundary for self-delete child-row cleanup."""
    connection.execute_script(PG92_MEMBER_DELETE_CLEANUP_SQL)


POSTGRESQL_MIGRATIONS: tuple[PostgreSQLMigration, ...] = (
    PostgreSQLMigration(
        version="0001",
        name="postgresql_pg33_application_schema_baseline",
        apply=_verify_pg33_baseline,
        checksum=_PG33_BASELINE_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0002",
        name="pg6_file_poll_workload_indexes",
        apply=_apply_pg6_file_poll_workload_indexes,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0003",
        name="pg7_security_audit_runtime_hardening",
        apply=_apply_pg7_security_hardening,
        checksum=_PG7_SECURITY_FUNCTIONS_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0004",
        name="pg7_authentication_runtime_privileges",
        apply=_apply_pg7_auth_runtime_privileges,
        checksum=_PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0005",
        name="pg91_scoped_administrator_account_operations",
        apply=_apply_pg9_admin_account_operations,
        checksum=_PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0006",
        name="pg92_scoped_account_deletion_cleanup",
        apply=_apply_pg92_scoped_account_deletion,
        checksum=_PG92_SCOPED_ACCOUNT_DELETION_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0007",
        name="pg92_scoped_member_security_operations",
        apply=_apply_pg92_scoped_member_security,
        checksum=_PG92_MEMBER_SECURITY_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0008",
        name="pg92_scoped_member_account_cleanup",
        apply=_apply_pg92_member_delete_cleanup,
        checksum=_PG92_MEMBER_DELETE_CLEANUP_CHECKSUM,
        transactional=True,
    ),
)


def _postgresql_migration_checksum(migration: PostgreSQLMigration) -> str:
    if migration.checksum:
        return migration.checksum
    try:
        source = inspect.getsource(migration.apply)
    except (OSError, TypeError):
        source = (
            f"{getattr(migration.apply, '__module__', '')}:"
            f"{getattr(migration.apply, '__qualname__', type(migration.apply).__name__)}"
        )
    material = f"{migration.version}\0{migration.name}\0{source}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _validate_registry(migrations: Sequence[PostgreSQLMigration]) -> None:
    versions = [migration.version for migration in migrations]
    if len(versions) != len(set(versions)):
        raise DatabaseMigrationError("PostgreSQL migration registry contains duplicate versions.")
    if versions != sorted(versions):
        raise DatabaseMigrationError("PostgreSQL migrations must be registered in ascending version order.")
    for migration in migrations:
        if not _VERSION_RE.fullmatch(migration.version):
            raise DatabaseMigrationError(f"Invalid PostgreSQL migration version {migration.version!r}.")
        if not migration.name.strip() or not callable(migration.apply):
            raise DatabaseMigrationError(
                f"PostgreSQL migration {migration.version!r} needs a name and callable apply function."
            )
        if not migration.transactional:
            raise DatabaseMigrationError(
                f"PostgreSQL migration {migration.version!r} is marked non-transactional, "
                "but this runner currently supports transactional migrations only."
            )


def _require_migrator_role(connection: DatabaseConnection) -> None:
    """Require the dedicated login and switch to owner for this transaction."""
    identity = connection.execute("SELECT session_user, current_user").fetchone()
    if identity is None:
        raise DatabaseMigrationError("Could not determine the PostgreSQL migration session identity.")
    session_user = str(identity[0])
    current_user = str(identity[1])
    if session_user != MIGRATOR_ROLE or current_user not in {MIGRATOR_ROLE, OWNER_ROLE}:
        raise DatabaseMigrationError(
            "PostgreSQL schema migrations must connect as xaciona_migrator; "
            "the normal xaciona_app role is not allowed to run migrations."
        )
    if current_user != OWNER_ROLE:
        connection.execute("SET LOCAL ROLE xaciona_owner")
    effective = connection.execute("SELECT session_user, current_user").fetchone()
    if effective is None or str(effective[0]) != MIGRATOR_ROLE or str(effective[1]) != OWNER_ROLE:
        raise DatabaseMigrationError("Could not assume xaciona_owner for the migration transaction.")


def _validate_ledger(backend: Any, connection: DatabaseConnection) -> None:
    columns = backend.table_columns(connection, MIGRATION_TABLE)
    if not columns:
        raise DatabaseMigrationError(
            "The PG-3.3 migration ledger is missing. Apply and validate the PG-3.3 schema before PG-3.4."
        )
    missing = sorted(_REQUIRED_LEDGER_COLUMNS - columns)
    if missing:
        raise DatabaseMigrationError(
            "The PostgreSQL migration ledger has an incompatible shape; missing columns: "
            + ", ".join(missing)
        )


def _read_records(connection: DatabaseConnection) -> tuple[PostgreSQLMigrationRecord, ...]:
    rows = connection.execute(
        "SELECT version, name, checksum, applied_at, execution_time_ms "
        + "FROM " + MIGRATION_TABLE + " ORDER BY version"
    ).fetchall()
    return tuple(
        PostgreSQLMigrationRecord(
            version=str(row["version"]),
            name=str(row["name"]),
            checksum=str(row["checksum"]),
            applied_at=str(row["applied_at"]),
            execution_time_ms=int(row["execution_time_ms"]),
        )
        for row in rows
    )


def postgresql_migration_status(
    connection: DatabaseConnection,
    backend: Any,
    migrations: Sequence[PostgreSQLMigration] = POSTGRESQL_MIGRATIONS,
) -> PostgreSQLMigrationStatus:
    """Read migration history; this method never creates or changes schema."""
    registry = tuple(migrations)
    _validate_registry(registry)
    # xaciona_migrator is NOINHERIT and receives managed-schema privileges
    # only through SET ROLE xaciona_owner. Establish that transaction-local
    # role before checking current_schema(); otherwise PostgreSQL may skip the
    # xaciona schema in search_path and resolve current_schema() to public.
    _require_migrator_role(connection)
    backend.prepare_database(connection)
    _validate_ledger(backend, connection)
    records = _read_records(connection)
    applied_by_version = {record.version: record for record in records}
    known_by_version = {migration.version: migration for migration in registry}
    unknown = sorted(set(applied_by_version) - set(known_by_version))
    if unknown:
        raise DatabaseMigrationError(
            "The database contains PostgreSQL migrations unknown to this XACIONA build: "
            + ", ".join(unknown)
            + ". Upgrade the application or restore a compatible backup."
        )

    pending: list[PostgreSQLMigration] = []
    for migration in registry:
        record = applied_by_version.get(migration.version)
        if record is None:
            pending.append(migration)
            continue
        expected = _postgresql_migration_checksum(migration)
        if record.name != migration.name or record.checksum != expected:
            raise DatabaseMigrationError(
                f"Applied PostgreSQL migration {migration.version} ({migration.name}) does not match "
                "the migration code/schema checksum in this build. Never edit an applied migration; "
                "add a new version instead."
            )

    ordered = tuple(sorted(records, key=lambda record: record.version))
    return PostgreSQLMigrationStatus(
        applied=ordered,
        pending=tuple(pending),
        current_version=ordered[-1].version if ordered else None,
    )


def _record_postgresql_migration(
    connection: DatabaseConnection,
    migration: PostgreSQLMigration,
    execution_time_ms: int,
) -> None:
    connection.execute(
        "INSERT INTO " + MIGRATION_TABLE + " (version, name, checksum, execution_time_ms) "
        + "VALUES (?, ?, ?, ?)",
        (
            migration.version,
            migration.name,
            _postgresql_migration_checksum(migration),
            max(0, int(execution_time_ms)),
        ),
    )


def initialize_postgresql_schema_and_migrations(
    connection: DatabaseConnection,
    backend: Any,
    migrations: Sequence[PostgreSQLMigration] = POSTGRESQL_MIGRATIONS,
) -> PostgreSQLMigrationStatus:
    """Apply pending PostgreSQL migrations once, atomically and under a DB lock.

    The caller owns the surrounding connection transaction. PostgreSQL
    transaction-level advisory locking serializes concurrent migration runners.
    The PG-3.3 baseline is a validation-and-ledger operation, not a second DDL
    deployment, so existing application rows are never touched.
    """
    registry = tuple(migrations)
    _validate_registry(registry)
    # The migrator role is NOINHERIT. Its access to schema xaciona is granted
    # through its permitted SET ROLE relationship to xaciona_owner. Switch
    # roles first so current_schema() resolves to xaciona during validation.
    _require_migrator_role(connection)
    backend.prepare_database(connection)
    _validate_ledger(backend, connection)
    connection.execute("SELECT pg_advisory_xact_lock(?, ?)", (_LOCK_KEY_1, _LOCK_KEY_2))

    status = postgresql_migration_status_after_role_set(connection, backend, registry)
    pending_versions = {migration.version for migration in status.pending}

    for migration in registry:
        if migration.version not in pending_versions:
            continue
        started = time.perf_counter()
        savepoint = "xaciona_pg_mig_" + hashlib.sha256(
            migration.version.encode("utf-8")
        ).hexdigest()[:12]
        connection.execute("SAVEPOINT " + savepoint)
        try:
            migration.apply(connection, backend)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            _record_postgresql_migration(connection, migration, elapsed_ms)
            connection.execute("RELEASE SAVEPOINT " + savepoint)
        except BaseException:
            try:
                connection.execute("ROLLBACK TO SAVEPOINT " + savepoint)
                connection.execute("RELEASE SAVEPOINT " + savepoint)
            except Exception:
                pass
            raise

    return postgresql_migration_status_after_role_set(connection, backend, registry)


def postgresql_migration_status_after_role_set(
    connection: DatabaseConnection,
    backend: Any,
    migrations: Sequence[PostgreSQLMigration],
) -> PostgreSQLMigrationStatus:
    """Internal status check after SET LOCAL ROLE has already succeeded."""
    _validate_ledger(backend, connection)
    registry = tuple(migrations)
    _validate_registry(registry)
    records = _read_records(connection)
    applied_by_version = {record.version: record for record in records}
    known_by_version = {migration.version: migration for migration in registry}
    unknown = sorted(set(applied_by_version) - set(known_by_version))
    if unknown:
        raise DatabaseMigrationError(
            "The database contains PostgreSQL migrations unknown to this XACIONA build: "
            + ", ".join(unknown)
        )
    pending: list[PostgreSQLMigration] = []
    for migration in registry:
        record = applied_by_version.get(migration.version)
        if record is None:
            pending.append(migration)
        elif record.name != migration.name or record.checksum != _postgresql_migration_checksum(migration):
            raise DatabaseMigrationError(
                f"Applied PostgreSQL migration {migration.version} ({migration.name}) checksum mismatch."
            )
    ordered = tuple(sorted(records, key=lambda record: record.version))
    return PostgreSQLMigrationStatus(ordered, tuple(pending), ordered[-1].version if ordered else None)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI used by the Windows DPAPI wrapper; prints sanitized JSON only."""
    parser = argparse.ArgumentParser(description="Apply XACIONA PostgreSQL versioned migrations")
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable result")
    args = parser.parse_args(argv)
    try:
        settings = load_database_settings()
        if settings.backend != "postgresql":
            raise DatabaseInitializationError("Set XACIONA_DB_BACKEND=postgresql for the migration runner.")
        if settings.postgres_user != MIGRATOR_ROLE:
            raise DatabaseInitializationError("The migration runner must connect as xaciona_migrator.")
        from .postgresql import PostgreSQLBackend

        backend = PostgreSQLBackend(settings)
        with backend.transaction() as connection:
            status = initialize_postgresql_schema_and_migrations(connection, backend)
        result = {
            "Status": "UpToDate" if status.is_up_to_date else "Pending",
            "Database": settings.postgres_database,
            "Schema": "xaciona",
            "CurrentVersion": status.current_version,
            "AppliedVersions": [record.version for record in status.applied],
            "PendingVersions": [migration.version for migration in status.pending],
            "SchemaBaselineChecksum": _PG33_BASELINE_CHECKSUM,
            "ApplicationRowsImported": False,
            "SQLiteChanged": False,
        }
        print(json.dumps(result, indent=2))
        return 0 if status.is_up_to_date else 2
    except Exception as exc:
        print(json.dumps({"Status": "Failed", "ErrorType": type(exc).__name__, "Error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - exercised by the installed CLI
    raise SystemExit(main())


__all__ = [
    "PostgreSQLMigration",
    "PostgreSQLMigrationRecord",
    "PostgreSQLMigrationStatus",
    "POSTGRESQL_MIGRATIONS",
    "PG6_REQUIRED_INDEXES",
    "postgresql_migration_status",
    "initialize_postgresql_schema_and_migrations",
]
