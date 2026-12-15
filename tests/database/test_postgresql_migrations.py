from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.database.backends.postgresql_migrations import (
    POSTGRESQL_MIGRATIONS,
    initialize_postgresql_schema_and_migrations,
    postgresql_migration_status,
)
from app.database.errors import DatabaseMigrationError


class Row(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


class Cursor:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return tuple(rows)


class Connection:
    def __init__(self, *, session_user="xaciona_migrator", current_user="xaciona_migrator", records=None):
        self.session_user = session_user
        self.current_user = current_user
        self.records = list(records or [])
        self.calls = []
        self.events = []

    def execute(self, sql, parameters=()):
        normalized = " ".join(sql.strip().split()).lower()
        self.calls.append((sql, parameters))
        self.events.append(("execute", normalized, self.current_user))
        if normalized == "select session_user, current_user":
            return Cursor([(self.session_user, self.current_user)])
        if normalized == "set local role xaciona_owner":
            self.current_user = "xaciona_owner"
            return Cursor()
        if normalized == "select pg_advisory_xact_lock(%s, %s)":
            return Cursor()
        if normalized.startswith("select version, name, checksum, applied_at, execution_time_ms"):
            return Cursor([Row(record) for record in self.records])
        if normalized.startswith("insert into xaciona_schema_migrations"):
            self.records.append({
                "version": parameters[0],
                "name": parameters[1],
                "checksum": parameters[2],
                "applied_at": "2026-12-12 00:00:00+00",
                "execution_time_ms": parameters[3],
            })
            return Cursor()
        return Cursor()


@dataclass
class Validation:
    missing_tables: tuple = ()
    missing_columns: tuple = ()
    missing_indexes: tuple = ()

    @property
    def is_valid(self):
        return not (self.missing_tables or self.missing_columns or self.missing_indexes)


class Backend:
    def __init__(self, *, valid=True):
        self.valid = valid
        self.prepared = 0
        self.prepared_users = []
        self.validated = 0

    def prepare_database(self, connection):
        self.prepared += 1
        self.prepared_users.append(connection.current_user)
        connection.events.append(("prepare_database", connection.current_user))
        if connection.current_user != "xaciona_owner":
            raise AssertionError(
                "Managed schema validation must run after SET ROLE xaciona_owner"
            )

    def table_columns(self, connection, table_name):
        if table_name == "xaciona_schema_migrations":
            return frozenset({"version", "name", "checksum", "applied_at", "execution_time_ms"})
        return frozenset()

    def validate_application_schema(self, connection):
        self.validated += 1
        if self.valid:
            return Validation()
        return Validation(missing_tables=("messages",), missing_indexes=("idx_messages_group",))


def test_pg33_baseline_is_recorded_only_after_schema_validation():
    connection = Connection()
    backend = Backend()

    status = initialize_postgresql_schema_and_migrations(connection, backend)

    assert status.current_version == "0002"
    assert status.is_up_to_date
    assert len(status.applied) == 2
    assert status.applied[0].name == "postgresql_pg33_application_schema_baseline"
    assert status.applied[1].name == "pg6_file_poll_workload_indexes"
    assert any("CREATE INDEX IF NOT EXISTS idx_files_group_id" in sql for sql, _ in connection.calls)
    assert backend.validated == 1
    assert backend.prepared_users == ["xaciona_owner"]
    assert any("pg_advisory_xact_lock" in sql for sql, _ in connection.calls)
    assert any("SET LOCAL ROLE xaciona_owner" in sql for sql, _ in connection.calls)
    role_set_index = next(
        index for index, event in enumerate(connection.events)
        if event[0] == "execute" and event[1] == "set local role xaciona_owner"
    )
    first_prepare_index = next(
        index for index, event in enumerate(connection.events)
        if event[0] == "prepare_database"
    )
    assert role_set_index < first_prepare_index


def test_pg34_baseline_is_idempotent():
    connection = Connection()
    backend = Backend()

    first = initialize_postgresql_schema_and_migrations(connection, backend)
    second = initialize_postgresql_schema_and_migrations(connection, backend)

    assert first.current_version == second.current_version == "0002"
    assert len(connection.records) == 2
    assert backend.validated == 1


def test_migration_runner_rejects_non_migrator_login():
    connection = Connection(session_user="xaciona_app", current_user="xaciona_app")
    backend = Backend()
    with pytest.raises(DatabaseMigrationError, match="must connect as xaciona_migrator"):
        initialize_postgresql_schema_and_migrations(connection, backend)
    assert backend.prepared == 0


def test_baseline_not_recorded_when_pg33_schema_is_incomplete():
    connection = Connection()
    with pytest.raises(DatabaseMigrationError, match="PG-3.3 schema validation failed"):
        initialize_postgresql_schema_and_migrations(connection, Backend(valid=False))
    assert connection.records == []


def test_read_only_migration_status_sets_owner_role_before_schema_validation():
    connection = Connection()
    backend = Backend()

    status = postgresql_migration_status(connection, backend)

    assert status.current_version is None
    assert backend.prepared_users == ["xaciona_owner"]
    role_set_index = next(
        index for index, event in enumerate(connection.events)
        if event[0] == "execute" and event[1] == "set local role xaciona_owner"
    )
    prepare_index = next(
        index for index, event in enumerate(connection.events)
        if event[0] == "prepare_database"
    )
    assert role_set_index < prepare_index


def test_status_rejects_unknown_versions():
    connection = Connection(records=[{
        "version": "9999", "name": "unknown", "checksum": "x",
        "applied_at": "now", "execution_time_ms": 1,
    }])
    with pytest.raises(DatabaseMigrationError, match="unknown to this XACIONA build"):
        postgresql_migration_status(connection, Backend())


def test_status_rejects_baseline_checksum_drift():
    connection = Connection(records=[{
        "version": POSTGRESQL_MIGRATIONS[0].version,
        "name": POSTGRESQL_MIGRATIONS[0].name,
        "checksum": "wrong-checksum",
        "applied_at": "now", "execution_time_ms": 1,
    }])
    with pytest.raises(DatabaseMigrationError, match="does not match"):
        postgresql_migration_status(connection, Backend())


def test_registry_rejects_non_transactional_migrations_until_runner_supports_them():
    from app.database.backends.postgresql_migrations import PostgreSQLMigration, _validate_registry

    migration = PostgreSQLMigration(
        version="0002", name="unsafe_non_transactional", apply=lambda connection, backend: None,
        transactional=False,
    )
    with pytest.raises(DatabaseMigrationError, match="transactional migrations only"):
        _validate_registry((migration,))


def test_pg6_file_and_upload_indexes_are_a_forward_only_migration():
    from app.database.backends.postgresql_migrations import PG6_REQUIRED_INDEXES

    assert tuple(migration.version for migration in POSTGRESQL_MIGRATIONS) == ("0001", "0002")
    connection = Connection()
    backend = Backend()

    status = initialize_postgresql_schema_and_migrations(connection, backend)

    executed_indexes = {
        sql.split("idx_")[1].split()[0]
        for sql, _ in connection.calls
        if "CREATE INDEX IF NOT EXISTS idx_" in sql
    }
    assert status.current_version == "0002"
    assert set(PG6_REQUIRED_INDEXES) == {"idx_" + name for name in executed_indexes}
    assert any("idx_files_group_id" in sql for sql, _ in connection.calls)
    assert any("idx_files_uploader_id" in sql for sql, _ in connection.calls)
    assert any("idx_uploads_user_created" in sql for sql, _ in connection.calls)
    assert any("idx_uploads_created" in sql for sql, _ in connection.calls)
    assert any("idx_poll_votes_poll_user" in sql for sql, _ in connection.calls)
