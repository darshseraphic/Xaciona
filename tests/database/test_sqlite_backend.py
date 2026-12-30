from __future__ import annotations

import sqlite3

import pytest

from app.database.backends.sqlite import SQLiteBackend
from app.database.config import load_database_settings
from app.database.contracts import DatabaseBackend, DatabaseConnection, DatabaseCursor, DatabaseRow


def _backend(tmp_path):
    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path), "XACIONA_DB_TIMEOUT": "4.5"})
    return SQLiteBackend(settings)


def test_sqlite_backend_satisfies_database_backend_contract(tmp_path):
    backend = _backend(tmp_path)
    assert isinstance(backend, DatabaseBackend)
    assert backend.name == "sqlite"


def test_connect_returns_contract_compatible_connection_with_row_access(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    try:
        assert isinstance(connection, DatabaseConnection)
        cursor = connection.execute("SELECT 7 AS value")
        assert isinstance(cursor, DatabaseCursor)
        row = cursor.fetchone()
        assert isinstance(row, DatabaseRow)
        assert row["value"] == 7
        assert row[0] == 7
        assert row.keys() == ["value"]
    finally:
        connection.close()


def test_connect_enables_foreign_keys_on_every_connection(tmp_path):
    backend = _backend(tmp_path)
    for _ in range(2):
        connection = backend.connect()
        try:
            assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        finally:
            connection.close()


def test_prepare_database_preserves_wal_mode(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    try:
        backend.prepare_database(connection)
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        connection.close()


def test_table_columns_returns_names_and_rejects_unsafe_identifiers(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    try:
        connection.execute("CREATE TABLE sample_table (id INTEGER PRIMARY KEY, label TEXT)")
        assert backend.table_columns(connection, "sample_table") == frozenset({"id", "label"})
        with pytest.raises(ValueError, match="Invalid database table identifier"):
            backend.table_columns(connection, "sample_table; DROP TABLE users")
    finally:
        connection.close()


def test_health_check_reports_available_database(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    connection.close()
    assert backend.health_check() is True


def test_health_check_does_not_create_missing_database(tmp_path):
    backend = _backend(tmp_path)
    assert backend.health_check() is False
    assert not backend.database_path.exists()


def test_close_is_safe_and_idempotent(tmp_path):
    backend = _backend(tmp_path)
    backend.close()
    backend.close()


def test_database_row_integrity_and_generated_id_behaviour_is_preserved(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    try:
        connection.execute("CREATE TABLE generated (id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
        cursor = connection.execute("INSERT INTO generated(label) VALUES (?)", ("created",))
        assert cursor.lastrowid == 1
        assert cursor.rowcount == 1
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO generated(id,label) VALUES (1,'duplicate')")
    finally:
        connection.close()


def test_application_init_db_uses_backend_and_preserves_wal_and_schema(tmp_path, monkeypatch):
    from app import db as db_module

    data_dir = tmp_path / "xaciona-data"
    monkeypatch.setattr(db_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(db_module, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(db_module, "TMP_DIR", data_dir / "uploads_tmp")
    monkeypatch.setattr(db_module, "DB_PATH", data_dir / "officechat.db")
    monkeypatch.setattr(db_module, "DATABASE_TIMEOUT", 3.0)

    db_module.init_db()

    assert (data_dir / "officechat.db").exists()
    with db_module.db() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()


def test_database_context_rolls_back_failed_transactions(tmp_path, monkeypatch):
    from app import db as db_module

    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "rollback.db")
    monkeypatch.setattr(db_module, "DATABASE_TIMEOUT", 4.5)
    with db_module.db() as connection:
        connection.execute("CREATE TABLE rollback_check (value TEXT)")

    with pytest.raises(RuntimeError, match="force rollback"):
        with db_module.db() as connection:
            connection.execute("INSERT INTO rollback_check(value) VALUES (?)", ("not committed",))
            raise RuntimeError("force rollback")

    with db_module.db() as connection:
        assert connection.execute("SELECT COUNT(*) FROM rollback_check").fetchone()[0] == 0


def test_backend_transaction_commits_and_closes_connection(tmp_path):
    backend = _backend(tmp_path)
    with backend.transaction() as connection:
        connection.execute("CREATE TABLE transaction_check (value TEXT)")
        connection.execute("INSERT INTO transaction_check(value) VALUES (?)", ("committed",))

    verify = backend.connect()
    try:
        assert verify.execute("SELECT value FROM transaction_check").fetchone()[0] == "committed"
    finally:
        verify.close()


def test_backend_transaction_rolls_back_on_error(tmp_path):
    backend = _backend(tmp_path)
    with backend.transaction() as connection:
        connection.execute("CREATE TABLE rollback_check (value TEXT)")

    with pytest.raises(RuntimeError, match="rollback transaction"):
        with backend.transaction() as connection:
            connection.execute("INSERT INTO rollback_check(value) VALUES (?)", ("not committed",))
            raise RuntimeError("rollback transaction")

    with backend.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM rollback_check").fetchone()[0] == 0


def test_execute_schema_script_is_owned_by_backend(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    try:
        backend.execute_schema_script(
            connection,
            "CREATE TABLE schema_script_check (id INTEGER PRIMARY KEY, label TEXT);",
        )
        assert backend.table_columns(connection, "schema_script_check") == frozenset({"id", "label"})
    finally:
        connection.close()


def test_execute_schema_script_rejects_empty_script(tmp_path):
    backend = _backend(tmp_path)
    connection = backend.connect()
    try:
        with pytest.raises(ValueError, match="non-empty"):
            backend.execute_schema_script(connection, "  ")
    finally:
        connection.close()


def test_sqlite_backend_strips_postgresql_returning_id_marker_and_preserves_lastrowid(tmp_path):
    backend = _backend(tmp_path)
    with backend.transaction() as connection:
        connection.execute(
            "CREATE TABLE returning_marker_check (id INTEGER PRIMARY KEY, label TEXT NOT NULL)"
        )
        cursor = connection.execute(
            "INSERT INTO returning_marker_check(label) VALUES (?) RETURNING id",
            ("created",),
        )
        assert cursor.lastrowid == 1
        assert cursor.rowcount == 1

    # The native SQLite RETURNING result must be consumed/not left active when
    # the transaction context commits. Re-open and verify the inserted row.
    verify = backend.connect()
    try:
        row = verify.execute(
            "SELECT id, label FROM returning_marker_check"
        ).fetchone()
        assert row["id"] == 1
        assert row["label"] == "created"
    finally:
        verify.close()
