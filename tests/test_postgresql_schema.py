from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.database.backends.postgresql_schema import (
    REQUIRED_INDEXES,
    REQUIRED_TABLE_COLUMNS,
    SCHEMA_SQL,
    PostgreSQLSchemaValidation,
    validate_postgresql_schema,
)
from app.database.errors import DatabaseInitializationError


class Row(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


class CatalogConnection:
    def __init__(self, *, missing_table: str | None = None, missing_index: str | None = None):
        self.calls: list[str] = []
        self.missing_table = missing_table
        self.missing_index = missing_index

    def execute(self, sql: str, parameters=()):
        self.calls.append(sql)
        if "current_schema()" in sql and "SELECT current_schema()" in sql:
            return CatalogCursor([("xaciona",)])
        if "pg_catalog.pg_attribute" in sql:
            rows = []
            for table, columns in REQUIRED_TABLE_COLUMNS.items():
                if table == self.missing_table:
                    continue
                for column in columns:
                    rows.append(Row(table_name=table, column_name=column))
            return CatalogCursor(rows)
        if "pg_catalog.pg_index" in sql:
            rows = [Row(indexname=name) for name in REQUIRED_INDEXES if name != self.missing_index]
            return CatalogCursor(rows)
        raise AssertionError(f"Unexpected SQL in test: {sql}")


class CatalogCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return tuple(self.rows)


def _table_columns_from_ddl(sql: str) -> dict[str, set[str]]:
    """Extract table column names from this constrained, project-owned DDL."""
    result: dict[str, set[str]] = {}
    pattern = re.compile(r"CREATE TABLE IF NOT EXISTS xaciona\.([a-z_]+)\s*\(", re.I)
    for match in pattern.finditer(sql):
        table = match.group(1)
        start = match.end()
        depth = 1
        index = start
        quote: str | None = None
        while index < len(sql) and depth:
            char = sql[index]
            if quote:
                if char == quote:
                    if index + 1 < len(sql) and sql[index + 1] == quote:
                        index += 2
                        continue
                    quote = None
            elif char in "'\"":
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            index += 1
        body = sql[start:index - 1]
        parts: list[str] = []
        part_start = 0
        depth = 0
        quote = None
        pos = 0
        while pos < len(body):
            char = body[pos]
            if quote:
                if char == quote:
                    if pos + 1 < len(body) and body[pos + 1] == quote:
                        pos += 2
                        continue
                    quote = None
            elif char in "'\"":
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 0:
                parts.append(body[part_start:pos].strip())
                part_start = pos + 1
            pos += 1
        parts.append(body[part_start:].strip())
        columns = set()
        for part in parts:
            first = part.split(None, 1)[0].strip().strip('"').lower()
            if first not in {"primary", "unique", "constraint", "foreign", "check"}:
                columns.add(first)
        result[table] = columns
    return result


def test_postgresql_schema_declares_every_supplied_sqlite_table_and_column():
    ddl_columns = _table_columns_from_ddl(SCHEMA_SQL)
    assert set(ddl_columns) == set(REQUIRED_TABLE_COLUMNS)
    for table, expected_columns in REQUIRED_TABLE_COLUMNS.items():
        assert ddl_columns[table] == set(expected_columns), table


def test_postgresql_schema_contains_all_required_indexes():
    declared = set(
        re.findall(
            r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+([a-z_]+)",
            SCHEMA_SQL,
            flags=re.I,
        )
    )
    assert declared == set(REQUIRED_INDEXES)


def test_ddl_is_idempotent_non_destructive_and_uses_the_migrator_role():
    assert SCHEMA_SQL.lstrip().startswith("-- XACIONA PostgreSQL application schema")
    assert re.search(r"\bBEGIN\s*;", SCHEMA_SQL, flags=re.I)
    assert re.search(r"\bSET\s+ROLE\s+xaciona_owner\s*;", SCHEMA_SQL, flags=re.I)
    assert re.search(r"\bCOMMIT\s*;\s*$", SCHEMA_SQL, flags=re.I)
    assert "CREATE TABLE IF NOT EXISTS" in SCHEMA_SQL
    assert "CREATE INDEX IF NOT EXISTS" in SCHEMA_SQL
    assert not re.search(r"\b(DROP|TRUNCATE|DELETE FROM)\b", SCHEMA_SQL, flags=re.I)
    assert "CREATE SCHEMA" not in SCHEMA_SQL
    assert "CREATE EXTENSION" not in SCHEMA_SQL


def test_schema_keeps_sqlite_compatibility_types_and_extra_legacy_message_column():
    assert "avatar_blob BYTEA" in SCHEMA_SQL
    assert "totp_secret_enc BYTEA" in SCHEMA_SQL
    assert "tokens DOUBLE PRECISION" in SCHEMA_SQL
    assert "deleted_for_everyone BIGINT NOT NULL DEFAULT 0" in SCHEMA_SQL
    assert "lower(username)" in SCHEMA_SQL


def test_schema_validation_passes_when_all_objects_are_present():
    validation = validate_postgresql_schema(CatalogConnection())
    assert validation.is_valid
    assert validation.missing_tables == ()
    assert validation.missing_columns == ()
    assert validation.missing_indexes == ()


def test_schema_validation_reports_missing_table_column_and_index():
    connection = CatalogConnection(missing_table="users", missing_index="idx_messages_group")
    validation = validate_postgresql_schema(connection)
    assert not validation.is_valid
    assert "users" in validation.missing_tables
    assert validation.missing_columns == ()
    assert "idx_messages_group" in validation.missing_indexes


def test_backend_schema_validation_uses_managed_schema_and_fails_with_clear_diagnostic(tmp_path):
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.config import load_database_settings

    settings = load_database_settings(
        {
            "XACIONA_DB_BACKEND": "postgresql",
            "XACIONA_DB_HOST": "127.0.0.1",
            "XACIONA_DB_USER": "xaciona_migrator",
            "XACIONA_DB_NAME": "xaciona",
            "XACIONACHAT_DATA": str(tmp_path),
        }
    )
    backend = PostgreSQLBackend(settings)
    complete_connection = CatalogConnection()
    assert backend.validate_application_schema(complete_connection).is_valid
    assert complete_connection.calls[0] == "SELECT current_schema()"

    incomplete_connection = CatalogConnection(missing_table="users")
    with pytest.raises(DatabaseInitializationError, match="missing tables: users"):
        backend.validate_application_schema(incomplete_connection)


def test_runtime_application_role_validates_schema_without_migration_access(tmp_path):
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.config import load_database_settings

    settings = load_database_settings(
        {
            "XACIONA_DB_BACKEND": "postgresql",
            "XACIONA_DB_HOST": "127.0.0.1",
            "XACIONA_DB_USER": "xaciona_app",
            "XACIONA_DB_NAME": "xaciona",
            "XACIONACHAT_DATA": str(tmp_path),
        }
    )
    backend = PostgreSQLBackend(settings)
    connection = CatalogConnection()

    # App startup performs metadata validation only; it does not invoke the
    # migration runner or query/read the migration ledger contents.
    assert backend.initialize_schema(connection) is None
    assert connection.calls[0] == "SELECT current_schema()"
    assert any("pg_catalog.pg_attribute" in call for call in connection.calls)
    assert any("pg_catalog.pg_index" in call for call in connection.calls)
    assert not any("SELECT version, name, checksum" in call for call in connection.calls)


def test_runtime_application_schema_initialization_rejects_missing_schema_objects(tmp_path):
    from app.database.backends.postgresql import PostgreSQLBackend
    from app.database.config import load_database_settings

    settings = load_database_settings(
        {
            "XACIONA_DB_BACKEND": "postgresql",
            "XACIONA_DB_HOST": "127.0.0.1",
            "XACIONA_DB_USER": "xaciona_app",
            "XACIONA_DB_NAME": "xaciona",
            "XACIONACHAT_DATA": str(tmp_path),
        }
    )
    backend = PostgreSQLBackend(settings)
    with pytest.raises(DatabaseInitializationError, match="missing tables: users"):
        backend.initialize_schema(CatalogConnection(missing_table="users"))


def test_schema_sql_is_read_from_the_adjacent_source_file():
    sql_path = Path(__file__).parents[1] / "app" / "database" / "backends" / "postgresql_schema.sql"
    assert sql_path.read_text(encoding="utf-8") == SCHEMA_SQL
