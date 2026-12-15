"""Structural contracts shared by XACIONA database backends.

These protocols describe the common connection and backend lifecycle surface
used by application services. Application connections do not expose native
schema-script execution or backend-specific metadata commands; those remain
responsibilities of a concrete backend. SQL dialects and connection-pool
details are not forced into a common implementation.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from types import TracebackType
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class DatabaseRow(Protocol):
    """A row supporting both named and positional access.

    SQLite's ``Row`` supports both forms. The PostgreSQL adapter preserves this
    application-facing behaviour while returning rows.
    """

    def __getitem__(self, key: str | int, /) -> Any: ...

    def keys(self) -> Sequence[str]: ...


@runtime_checkable
class DatabaseCursor(Protocol):
    """Result cursor returned by a database connection."""

    @property
    def rowcount(self) -> int: ...

    @property
    def lastrowid(self) -> int | None: ...

    def fetchone(self) -> DatabaseRow | None: ...

    def fetchall(self) -> Sequence[DatabaseRow]: ...

    def __iter__(self) -> Iterator[DatabaseRow]: ...


DatabaseParameters = Sequence[Any] | Mapping[str, Any]
DatabaseBatch = Iterable[DatabaseParameters]


@runtime_checkable
class DatabaseMigrationStatus(Protocol):
    """Backend-neutral view of schema migration progress."""

    @property
    def applied(self) -> Sequence[Any]: ...

    @property
    def pending(self) -> Sequence[Any]: ...

    @property
    def current_version(self) -> str | None: ...

    @property
    def is_up_to_date(self) -> bool: ...


@runtime_checkable
class DatabaseConnection(Protocol):
    """Application-facing connection contract.

    ``execute`` and ``executemany`` use bound parameters. Implementations must
    support explicit commit/rollback and deterministic close semantics.
    Native schema-script execution is deliberately a backend operation on
    ``DatabaseBackend`` rather than a connection method. This keeps
    SQLite's ``executescript`` out of the common connection surface.
    """

    def execute(
        self,
        sql: str,
        parameters: DatabaseParameters = (),
        /,
    ) -> DatabaseCursor: ...

    def executemany(
        self,
        sql: str,
        parameters: DatabaseBatch,
        /,
    ) -> DatabaseCursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class DatabaseTransaction(Protocol):
    """Context-manager contract for an atomic connection scope."""

    def __enter__(self) -> DatabaseConnection: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None: ...


@runtime_checkable
class DatabaseBackend(Protocol):
    """Lifecycle contract implemented by a concrete database backend."""

    @property
    def name(self) -> str: ...

    def connect(self) -> DatabaseConnection: ...

    def transaction(self) -> DatabaseTransaction: ...

    def prepare_database(self, connection: DatabaseConnection) -> None: ...

    def execute_schema_script(self, connection: DatabaseConnection, script: str) -> None:
        """Execute a schema script using the backend's native DDL mechanism."""
        ...

    def initialize_schema(
        self, connection: DatabaseConnection
    ) -> DatabaseMigrationStatus | None:
        """Apply or validate schema according to the configured database identity.

        Runtime-only identities may validate an already-migrated schema without
        being granted access to migration history or DDL privileges.
        """
        ...

    def migration_status(self, connection: DatabaseConnection) -> DatabaseMigrationStatus:
        """Report schema migration progress without changing the database."""
        ...

    def table_columns(self, connection: DatabaseConnection, table_name: str) -> frozenset[str]: ...

    def health_check(self) -> bool: ...

    def close(self) -> None: ...
