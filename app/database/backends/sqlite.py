"""SQLite implementation of the XACIONA database backend contract."""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..config import DatabaseSettings
from ..contracts import DatabaseConnection, DatabaseMigrationStatus

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Shared application INSERT statements append RETURNING id for PostgreSQL's
# generated-ID compatibility. SQLite already exposes cursor.lastrowid; leaving
# RETURNING active would leave a result-producing statement unfinished when the
# surrounding transaction commits. Strip only this exact, known marker on the
# SQLite backend so its historical lastrowid behavior remains unchanged.
_SQLITE_RETURNING_ID_RE = re.compile(
    r"^(?P<insert>\s*INSERT\b[\s\S]*?)\s+RETURNING\s+id\s*;?\s*$",
    re.IGNORECASE,
)


class _XacionaSQLiteConnection(sqlite3.Connection):
    """Native SQLite connection with the shared INSERT RETURNING marker shim."""

    def execute(self, sql, parameters=(), /):
        if isinstance(sql, str):
            match = _SQLITE_RETURNING_ID_RE.match(sql)
            if match:
                sql = match.group("insert")
        return super().execute(sql, parameters)


class SQLiteBackend:
    """Create and configure native SQLite connections for XACIONA.

    Connections intentionally remain per-operation rather than pooled. SQLite
    WAL, foreign-key enforcement, row access and timeout behaviour are retained
    from the pre-PG-1.4 implementation.
    """

    name = "sqlite"

    def __init__(self, settings: DatabaseSettings):
        if settings.backend != self.name:
            raise ValueError("SQLiteBackend requires SQLite database settings")
        self.settings = settings
        self.database_path = Path(settings.sqlite_path)
        self.timeout = float(settings.sqlite_timeout)

    def connect(self) -> sqlite3.Connection:
        """Open a native SQLite connection with the application's invariants."""
        connection = sqlite3.connect(
            self.database_path, timeout=self.timeout, factory=_XacionaSQLiteConnection
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection
        except Exception:
            connection.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[DatabaseConnection]:
        """Open one connection and commit, roll back, and close deterministically."""
        connection = self.connect()
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def prepare_database(self, connection: DatabaseConnection) -> None:
        """Apply database-wide SQLite settings during schema initialization."""
        connection.execute("PRAGMA journal_mode=WAL")

    def execute_schema_script(self, connection: DatabaseConnection, script: str) -> None:
        """Execute a SQLite schema script using SQLite's native script API.

        Schema scripts are backend-owned because their DDL and execution rules
        are dialect-specific. Application migrations must not call
        ``sqlite3.Connection.executescript`` directly.
        """
        if not isinstance(script, str) or not script.strip():
            raise ValueError("Database schema script must be a non-empty string")
        execute_script = getattr(connection, "executescript", None)
        if not callable(execute_script):
            raise TypeError("SQLite schema execution requires a native SQLite connection")
        execute_script(script)

    def initialize_schema(self, connection: DatabaseConnection) -> DatabaseMigrationStatus:
        """Apply SQLite schema and versioned migrations through its own runner."""
        from .sqlite_migrations import initialize_sqlite_schema_and_migrations

        return initialize_sqlite_schema_and_migrations(connection, self)

    def migration_status(self, connection: DatabaseConnection) -> DatabaseMigrationStatus:
        """Report SQLite migration progress without applying pending changes."""
        from .sqlite_migrations import get_sqlite_migration_status

        return get_sqlite_migration_status(connection, self)

    def table_columns(self, connection: DatabaseConnection, table_name: str) -> frozenset[str]:
        """Return a table's columns without exposing PRAGMA to application code."""
        if not isinstance(table_name, str) or not _IDENTIFIER_RE.fullmatch(table_name):
            raise ValueError("Invalid database table identifier")
        rows = connection.execute(
            "SELECT name FROM pragma_table_info(?)", (table_name,)
        ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def health_check(self) -> bool:
        """Check that the configured database can be opened and queried."""
        if not self.database_path.exists():
            return False
        connection = None
        try:
            connection = self.connect()
            row = connection.execute("SELECT 1").fetchone()
            return bool(row and row[0] == 1)
        except sqlite3.Error:
            return False
        finally:
            if connection is not None:
                connection.close()

    def close(self) -> None:
        """SQLite has no persistent pool or backend-owned connection to close."""
        return None
