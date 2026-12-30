from __future__ import annotations

import sqlite3
from contextlib import nullcontext

import pytest

from app.database.errors import (
    DatabaseConnectionError,
    DatabaseInitializationError,
)


def _patch_database_paths(monkeypatch, module, data_dir):
    monkeypatch.setattr(module, "DATA_DIR", data_dir)
    monkeypatch.setattr(module, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(module, "TMP_DIR", data_dir / "uploads_tmp")
    monkeypatch.setattr(module, "DB_PATH", data_dir / "officechat.db")


def test_explicit_initializer_creates_schema_and_reports_health(tmp_path, monkeypatch):
    from app import db as db_module

    data_dir = tmp_path / "data"
    _patch_database_paths(monkeypatch, db_module, data_dir)

    db_module.initialize_database()

    assert (data_dir / "officechat.db").is_file()
    assert (data_dir / "files").is_dir()
    assert (data_dir / "uploads_tmp").is_dir()
    assert db_module.database_health_check() is True
    with db_module.db() as connection:
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
        ).fetchone() is not None


def test_init_db_remains_backward_compatible_alias(monkeypatch):
    from app import db as db_module

    called = []
    monkeypatch.setattr(db_module, "initialize_database", lambda: called.append(True))

    db_module.init_db()

    assert called == [True]


def test_database_initialization_wraps_sqlite_startup_errors(tmp_path, monkeypatch):
    from app import db as db_module

    class FailingBackend:
        name = "sqlite"

        def transaction(self):
            class FailingTransaction:
                def __enter__(self):
                    raise sqlite3.OperationalError("database is locked")

                def __exit__(self, exc_type, exc, traceback):
                    return False
            return FailingTransaction()

        def health_check(self):
            return False

    data_dir = tmp_path / "data"
    _patch_database_paths(monkeypatch, db_module, data_dir)
    monkeypatch.setattr(db_module, "get_database_backend", lambda: FailingBackend())

    with pytest.raises(DatabaseInitializationError, match="database is locked") as captured:
        db_module.initialize_database()

    assert isinstance(captured.value.original, sqlite3.OperationalError)


def test_database_initialization_fails_when_post_init_health_check_fails(tmp_path, monkeypatch):
    from app import db as db_module

    class UnhealthyBackend:
        name = "sqlite"

        def transaction(self):
            return nullcontext(object())

        def health_check(self):
            return False

    data_dir = tmp_path / "data"
    _patch_database_paths(monkeypatch, db_module, data_dir)
    monkeypatch.setattr(db_module, "get_database_backend", lambda: UnhealthyBackend())
    monkeypatch.setattr(db_module, "_initialize_schema_and_migrations", lambda connection, backend=None: None)

    with pytest.raises(DatabaseConnectionError, match="post-initialization health check"):
        db_module.initialize_database()


def test_database_backend_compatibility_facade_exposes_lifecycle_helpers(tmp_path, monkeypatch):
    from app import db as db_module

    data_dir = tmp_path / "data"
    _patch_database_paths(monkeypatch, db_module, data_dir)
    db_module.initialize_database()

    assert db_module.get_database_backend().name == "sqlite"
    assert db_module.database_health_check() is True
    db_module.close_database_backend()
    # A new backend instance can be created safely after shutdown.
    assert db_module.database_health_check() is True


def test_schema_introspection_is_delegated_to_backend_not_connection_sql(tmp_path):
    from pathlib import Path

    from app.database.backends.sqlite import SQLiteBackend
    from app.database.config import load_database_settings

    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path)})
    backend = SQLiteBackend(settings)
    connection = backend.connect()
    try:
        backend.execute_schema_script(connection, "CREATE TABLE introspection_check (id INTEGER PRIMARY KEY);")
        assert backend.table_columns(connection, "introspection_check") == frozenset({"id"})
    finally:
        connection.close()

    source = Path("app/db.py").read_text(encoding="utf-8")
    assert "PRAGMA table_info" not in source
    assert ".executescript(" not in source


def test_application_facade_reports_migration_status(tmp_path, monkeypatch):
    from app import db as db_module

    data_dir = tmp_path / "data"
    _patch_database_paths(monkeypatch, db_module, data_dir)
    db_module.initialize_database()

    status = db_module.get_database_migration_status()

    assert status.current_version == "0001"
    assert status.is_up_to_date is True
    assert [record.name for record in status.applied] == [
        "legacy_sqlite_schema_baseline"
    ]
    assert status.pending == ()
