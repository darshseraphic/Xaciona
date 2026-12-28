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

    def execute_script(self, sql):
        """Record transactional multi-statement DDL used by PG-7.6 migration 0003."""
        self.calls.append((sql, ()))
        tag = "pg7_auth_runtime_privileges" if "login_challenges" in sql else "pg7_security_functions"
        self.events.append(("execute_script", tag, self.current_user))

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

    assert status.current_version == "0008"
    assert status.is_up_to_date
    assert len(status.applied) == 8
    assert status.applied[0].name == "postgresql_pg33_application_schema_baseline"
    assert status.applied[1].name == "pg6_file_poll_workload_indexes"
    assert status.applied[2].name == "pg7_security_audit_runtime_hardening"
    assert status.applied[3].name == "pg7_authentication_runtime_privileges"
    assert status.applied[4].name == "pg91_scoped_administrator_account_operations"
    assert status.applied[5].name == "pg92_scoped_account_deletion_cleanup"
    assert status.applied[6].name == "pg92_scoped_member_security_operations"
    assert any(event[0] == "execute_script" and event[1] == "pg7_auth_runtime_privileges" and event[2] == "xaciona_owner" for event in connection.events)
    assert any(event[0] == "execute_script" and event[2] == "xaciona_owner" for event in connection.events)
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

    assert first.current_version == second.current_version == "0008"
    assert len(connection.records) == 8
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


def test_pg7_auth_runtime_permissions_are_a_new_forward_only_migration():
    from app.database.backends.postgresql_migrations import (
        PG7_AUTH_RUNTIME_PRIVILEGES_SQL,
        _PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM,
        _PG7_SECURITY_FUNCTIONS_CHECKSUM,
    )

    by_version = {migration.version: migration for migration in POSTGRESQL_MIGRATIONS}
    assert set(by_version) == {"0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008"}
    assert by_version["0003"].name == "pg7_security_audit_runtime_hardening"
    assert _PG7_SECURITY_FUNCTIONS_CHECKSUM == (
        "eee28c0ffc920e7acef49e5483c2a3b27f1ca5eb30a07dcee4cb101d8e1f268b"
    )
    assert by_version["0004"].name == "pg7_authentication_runtime_privileges"
    assert by_version["0004"].transactional is True
    assert by_version["0004"].checksum == _PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM

    sql = PG7_AUTH_RUNTIME_PRIVILEGES_SQL
    assert "GRANT SELECT ON TABLE xaciona.users TO xaciona_app" in sql
    assert "GRANT UPDATE (is_active, deactivated_until, totp_last_counter)" in sql
    assert "GRANT INSERT" not in sql.split("-- Authentication challenges", 1)[0]
    assert "GRANT DELETE" not in sql.split("-- Authentication challenges", 1)[0]
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.login_challenges TO xaciona_app" in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.sessions TO xaciona_app" in sql


def test_pg91_admin_operations_are_a_new_forward_only_security_definer_migration():
    from app.database.backends.postgresql_migrations import (
        PG9_ADMIN_ACCOUNT_OPERATIONS_SQL,
        _PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM,
    )
    by_version = {migration.version: migration for migration in POSTGRESQL_MIGRATIONS}
    migration = by_version["0005"]
    assert migration.name == "pg91_scoped_administrator_account_operations"
    assert migration.transactional is True
    assert migration.checksum == _PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM
    assert len(migration.checksum) == 64
    for function_name in (
        "pg9_require_admin_actor",
        "pg9_create_member_for_admin",
        "pg9_admin_update_account",
        "pg9_admin_reset_account_password",
        "pg9_admin_delete_account",
    ):
        assert f"FUNCTION xaciona.{function_name}" in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "SECURITY DEFINER" in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "SET search_path = pg_catalog, xaciona" in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "session_user <> 'xaciona_app'" in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "GRANT INSERT ON TABLE xaciona.users" not in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "GRANT DELETE ON TABLE xaciona.users" not in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "GRANT UPDATE ON TABLE xaciona.users" not in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "GRANT EXECUTE ON FUNCTION xaciona.pg9_create_member_for_admin" in PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
