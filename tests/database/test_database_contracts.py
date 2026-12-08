from __future__ import annotations

import sqlite3

import pytest

from app.database.contracts import (
    DatabaseBackend,
    DatabaseConnection,
    DatabaseCursor,
    DatabaseRow,
    DatabaseTransaction,
)
from app.database.errors import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseError,
    DatabaseIntegrityError,
    DatabaseInitializationError,
    DatabaseOperationalError,
    DatabaseProgrammingError,
    DatabaseTransactionError,
    is_database_integrity_error,
    normalize_database_error,
    register_database_driver_errors,
)


def test_sqlite_connection_and_cursor_satisfy_shared_contracts():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        assert isinstance(connection, DatabaseConnection)
        cursor = connection.execute("SELECT 1 AS value")
        assert isinstance(cursor, DatabaseCursor)
        row = cursor.fetchone()
        assert isinstance(row, DatabaseRow)
        assert row["value"] == 1
        assert row[0] == 1
        assert "value" in row.keys()
    finally:
        connection.close()


def test_existing_database_context_manager_satisfies_transaction_contract(tmp_path, monkeypatch):
    from app import db as db_module

    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "contract.db")
    monkeypatch.setattr(db_module, "DATABASE_TIMEOUT", 2.0)

    transaction = db_module.db()
    assert isinstance(transaction, DatabaseTransaction)

    with transaction as connection:
        assert isinstance(connection, DatabaseConnection)
        connection.execute("CREATE TABLE contract_check (id INTEGER PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO contract_check(value) VALUES (?)", ("committed",))

    verify = sqlite3.connect(tmp_path / "contract.db")
    try:
        assert verify.execute("SELECT value FROM contract_check").fetchone()[0] == "committed"
    finally:
        verify.close()


def test_backend_protocol_describes_expected_lifecycle():
    class FakeBackend:
        name = "fake"

        def connect(self):
            return sqlite3.connect(":memory:")

        def transaction(self):
            from contextlib import nullcontext
            return nullcontext(self.connect())

        def prepare_database(self, connection):
            return None

        def execute_schema_script(self, connection, script):
            return None

        def initialize_schema(self, connection):
            from types import SimpleNamespace
            return SimpleNamespace(applied=(), pending=(), current_version=None, is_up_to_date=True)

        def migration_status(self, connection):
            return self.initialize_schema(connection)

        def table_columns(self, connection, table_name):
            return frozenset()

        def health_check(self) -> bool:
            return True

        def close(self) -> None:
            return None

    assert isinstance(FakeBackend(), DatabaseBackend)


def test_sqlite_integrity_error_normalizes_to_backend_neutral_error():
    original = sqlite3.IntegrityError("unique constraint failed")

    normalized = normalize_database_error(original)

    assert isinstance(normalized, DatabaseIntegrityError)
    assert normalized.original is original
    assert is_database_integrity_error(original)


def test_sqlite_operational_error_normalizes_to_operational_error():
    normalized = normalize_database_error(sqlite3.OperationalError("database is locked"))
    assert isinstance(normalized, DatabaseOperationalError)


def test_sqlite_programming_error_normalizes_to_programming_error():
    normalized = normalize_database_error(sqlite3.ProgrammingError("bad binding"))
    assert isinstance(normalized, DatabaseProgrammingError)


def test_generic_sqlite_database_error_normalizes_to_base_database_error():
    normalized = normalize_database_error(sqlite3.DatabaseError("database error"))
    assert type(normalized) is DatabaseError


def test_unknown_exception_is_not_misclassified_as_database_error():
    error = ValueError("not a database error")
    assert normalize_database_error(error) is None
    assert not is_database_integrity_error(error)


def test_existing_normalized_error_is_returned_unchanged():
    error = DatabaseIntegrityError("duplicate", original=sqlite3.IntegrityError("duplicate"))
    assert normalize_database_error(error) is error


def test_configuration_error_remains_a_runtime_error_and_database_error():
    error = DatabaseConfigurationError("invalid backend")
    assert isinstance(error, RuntimeError)
    assert isinstance(error, DatabaseError)


def test_future_driver_exception_types_can_be_registered():
    class FakeDriverIntegrityError(Exception):
        pass

    register_database_driver_errors(integrity=(FakeDriverIntegrityError,))
    error = FakeDriverIntegrityError("duplicate key")

    normalized = normalize_database_error(error)
    assert isinstance(normalized, DatabaseIntegrityError)
    assert normalized.original is error
    assert is_database_integrity_error(error)


def test_future_driver_transaction_error_can_be_registered():
    class FakeDriverTransactionError(Exception):
        pass

    register_database_driver_errors(transaction=(FakeDriverTransactionError,))
    normalized = normalize_database_error(FakeDriverTransactionError("serialization failure"))
    assert isinstance(normalized, DatabaseTransactionError)


def test_registering_non_exception_type_is_rejected():
    with pytest.raises(TypeError, match="exception classes"):
        register_database_driver_errors(integrity=(str,))


def test_connection_error_is_more_specific_than_operational_error():
    class FakeDriverConnectionError(Exception):
        pass

    register_database_driver_errors(connection=(FakeDriverConnectionError,))
    normalized = normalize_database_error(FakeDriverConnectionError("unavailable"))
    assert isinstance(normalized, DatabaseConnectionError)
    assert isinstance(normalized, DatabaseOperationalError)


def test_database_initialization_error_is_operational_and_preserves_cause():
    original = sqlite3.OperationalError("database is locked")
    error = DatabaseInitializationError("startup failed", original=original)
    assert isinstance(error, DatabaseOperationalError)
    assert isinstance(error, DatabaseError)
    assert error.original is original
