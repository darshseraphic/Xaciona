from __future__ import annotations

import sqlite3

import pytest

from app.database.backends.sqlite import SQLiteBackend
from app.database.backends.sqlite_migrations import (
    MIGRATION_TABLE,
    SQLiteMigration,
    apply_sqlite_migrations,
    get_sqlite_migration_status,
    initialize_sqlite_schema_and_migrations,
)
from app.database.config import load_database_settings
from app.database.errors import DatabaseMigrationError


def _backend(tmp_path):
    return SQLiteBackend(load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path)}))


def test_fresh_database_records_legacy_baseline_and_is_idempotent(tmp_path):
    backend = _backend(tmp_path)

    with backend.transaction() as connection:
        first = initialize_sqlite_schema_and_migrations(connection, backend)
    with backend.transaction() as connection:
        second = initialize_sqlite_schema_and_migrations(connection, backend)

    assert first.current_version == "0001"
    assert first.is_up_to_date is True
    assert second.current_version == "0001"
    assert second.is_up_to_date is True
    assert len(second.applied) == 1
    assert second.applied[0].name == "legacy_sqlite_schema_baseline"
    assert second.applied[0].checksum


def test_existing_sqlite_records_survive_legacy_baseline_adoption(tmp_path):
    backend = _backend(tmp_path)

    # Create an existing database/schema once, then remove only the new ledger
    # to model a database created by a pre-PG-1 build.
    with backend.transaction() as connection:
        initialize_sqlite_schema_and_migrations(connection, backend)
        connection.execute(
            "INSERT INTO users (username, display_name, password_hash, created_at) "
            "VALUES (?, ?, ?, ?)",
            ("migration_safety_user", "Migration Safety", "hash-placeholder", 123),
        )
    with backend.transaction() as connection:
        connection.execute(f"DROP TABLE {MIGRATION_TABLE}")

    with backend.transaction() as connection:
        result = initialize_sqlite_schema_and_migrations(connection, backend)
        user = connection.execute(
            "SELECT username, password_hash, created_at FROM users WHERE username=?",
            ("migration_safety_user",),
        ).fetchone()

    assert result.current_version == "0001"
    assert user["username"] == "migration_safety_user"
    assert user["password_hash"] == "hash-placeholder"
    assert user["created_at"] == 123


def test_future_migration_runs_once_and_status_reports_applied_and_pending(tmp_path, monkeypatch):
    from app.database.backends import sqlite_migrations as migration_module

    backend = _backend(tmp_path)
    calls = []

    def add_test_table(connection):
        calls.append("run")
        connection.execute("CREATE TABLE migration_test (value TEXT NOT NULL)")
        connection.execute("INSERT INTO migration_test(value) VALUES (?)", ("done",))

    migration = SQLiteMigration(
        version="0002",
        name="create_migration_test_table",
        apply=add_test_table,
        checksum="test-migration-0002-v1",
    )
    monkeypatch.setattr(migration_module, "SQLITE_MIGRATIONS", (migration,))

    with backend.transaction() as connection:
        before = migration_module.get_sqlite_migration_status(connection, backend)
        assert [item.version for item in before.pending] == ["0001", "0002"]
        initialized = initialize_sqlite_schema_and_migrations(connection, backend)
        row = connection.execute("SELECT value FROM migration_test").fetchone()
        assert row[0] == "done"

    with backend.transaction() as connection:
        after = migration_module.get_sqlite_migration_status(connection, backend)

    assert calls == ["run"]
    assert after.current_version == "0002"
    assert after.is_up_to_date is True
    assert [record.version for record in after.applied] == ["0001", "0002"]


def test_interrupted_migration_rolls_back_and_can_be_retried(tmp_path, monkeypatch):
    from app.database.backends import sqlite_migrations as migration_module

    backend = _backend(tmp_path)
    attempts = []

    def flaky_migration(connection):
        attempts.append("attempt")
        connection.execute("CREATE TABLE retry_migration (value TEXT NOT NULL)")
        connection.execute("INSERT INTO retry_migration(value) VALUES (?)", ("partial",))
        if len(attempts) == 1:
            raise RuntimeError("simulated process interruption")

    migration = SQLiteMigration(
        version="0002",
        name="retryable_migration",
        apply=flaky_migration,
        checksum="retryable-migration-v1",
    )
    with backend.transaction() as connection:
        initialize_sqlite_schema_and_migrations(connection, backend)

    monkeypatch.setattr(migration_module, "SQLITE_MIGRATIONS", (migration,))
    with backend.transaction() as connection:
        with pytest.raises(RuntimeError, match="simulated process interruption"):
            initialize_sqlite_schema_and_migrations(connection, backend)
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='retry_migration'"
        ).fetchone() is None
        assert connection.execute(
            f"SELECT 1 FROM {MIGRATION_TABLE} WHERE version='0002'"
        ).fetchone() is None

    with backend.transaction() as connection:
        completed = initialize_sqlite_schema_and_migrations(connection, backend)
        assert completed.current_version == "0002"
        assert connection.execute("SELECT value FROM retry_migration").fetchone()[0] == "partial"

    assert len(attempts) == 2


def test_applied_migration_checksum_drift_is_rejected(tmp_path, monkeypatch):
    from app.database.backends import sqlite_migrations as migration_module

    backend = _backend(tmp_path)

    def create_table(connection):
        connection.execute("CREATE TABLE checksum_test (value TEXT)")

    original = SQLiteMigration(
        version="0002", name="checksum_test", apply=create_table, checksum="checksum-v1"
    )
    changed = SQLiteMigration(
        version="0002", name="checksum_test", apply=create_table, checksum="checksum-v2"
    )
    monkeypatch.setattr(migration_module, "SQLITE_MIGRATIONS", (original,))

    with backend.transaction() as connection:
        initialize_sqlite_schema_and_migrations(connection, backend)

    with backend.transaction() as connection:
        with pytest.raises(DatabaseMigrationError, match="does not match"):
            migration_module.sqlite_migration_status(
                connection,
                migration_module._registry_for_backend(backend)[:-1] + (changed,),
            )


def test_unknown_applied_migration_is_rejected(tmp_path):
    backend = _backend(tmp_path)
    with backend.transaction() as connection:
        initialize_sqlite_schema_and_migrations(connection, backend)
        connection.execute(
            f"INSERT INTO {MIGRATION_TABLE} (version,name,checksum) VALUES (?,?,?)",
            ("9999", "future_migration", "future-checksum"),
        )
        with pytest.raises(DatabaseMigrationError, match="unknown to this XACIONA build"):
            get_sqlite_migration_status(connection, backend)


def test_migration_versions_must_be_unique_and_ordered(tmp_path):
    backend = _backend(tmp_path)

    def noop(connection):
        return None

    duplicates = (
        SQLiteMigration("0002", "one", noop, checksum="one"),
        SQLiteMigration("0002", "two", noop, checksum="two"),
    )
    out_of_order = (
        SQLiteMigration("0003", "three", noop, checksum="three"),
        SQLiteMigration("0002", "two", noop, checksum="two"),
    )
    with backend.transaction() as connection:
        with pytest.raises(DatabaseMigrationError, match="duplicate"):
            apply_sqlite_migrations(connection, duplicates)
        with pytest.raises(DatabaseMigrationError, match="ascending"):
            apply_sqlite_migrations(connection, out_of_order)


def test_migration_table_uses_only_application_owned_schema_metadata(tmp_path):
    backend = _backend(tmp_path)
    with backend.transaction() as connection:
        status = initialize_sqlite_schema_and_migrations(connection, backend)
        columns = backend.table_columns(connection, MIGRATION_TABLE)
    assert status.is_up_to_date
    assert columns == frozenset(
        {"version", "name", "checksum", "applied_at", "execution_time_ms"}
    )
