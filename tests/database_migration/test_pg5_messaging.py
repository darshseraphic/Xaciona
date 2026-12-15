from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tools.database_migration.pg5_messaging import (
    FILE_COLUMNS,
    MAX_BATCH_ROWS,
    MessagingMigrationError,
    _insert_rows,
    _report_base,
    _reset_sequence,
    _restore_reply_links,
    _sequence_is_safe,
    _target_app_is_restricted,
    _write_report,
)
from tools.database_migration.pg5_preflight import PG5_TABLES, RUNTIME_TABLE_PRIVILEGES


class FakeCursor:
    def __init__(self, rowcount: int = 1):
        self.rowcount = rowcount


class FakeTarget:
    def __init__(self):
        self.calls: list[tuple[str, Any]] = []
        self.executemany_calls: list[tuple[str, list[tuple[Any, ...]]]] = []
        self.next_rows: list[Any] = []

    def execute(self, sql: str, params: Any = ()):
        self.calls.append((sql, params))
        if "COALESCE(MAX(id),0)" in sql:
            return FakeCursorResult((7,))
        if "SELECT last_value,is_called" in sql:
            return FakeCursorResult((8, False), ("last_value", "is_called"))
        if "FROM pg_catalog.pg_roles" in sql:
            return FakeCursorResult((True, False, False, False, False, False, False, False),
                                    ("rolcanlogin", "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit", "has_memberships"))
        if "UPDATE xaciona.messages" in sql:
            return FakeCursor(rowcount=1)
        return FakeCursor()

    def executemany(self, sql: str, rows: list[tuple[Any, ...]]):
        self.executemany_calls.append((sql, list(rows)))
        return FakeCursor(rowcount=len(rows))


class FakeCursorResult(FakeCursor):
    def __init__(self, values: tuple[Any, ...], names: tuple[str, ...] = ()):
        super().__init__(1)
        self.values = values
        self.names = names

    def fetchone(self):
        if self.names:
            return {name: value for name, value in zip(self.names, self.values)}
        return self.values


def _sqlite_messages(tmp_path: Path) -> sqlite3.Connection:
    path = tmp_path / "source.db"
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT, reply_to_id INTEGER)")
    connection.executemany(
        "INSERT INTO messages (id,body,reply_to_id) VALUES (?,?,?)",
        [(1, "private-body-one", None), (2, "private-body-two", 1)],
    )
    connection.commit()
    return connection


def test_pg5_scope_matches_architecture_and_file_dependency_is_minimal() -> None:
    assert len(PG5_TABLES) == 11
    assert set(RUNTIME_TABLE_PRIVILEGES) == {*PG5_TABLES, "files"}
    assert FILE_COLUMNS == ("id", "group_id", "uploader_id", "name", "size", "mime", "created_at")


def test_message_insert_digest_preserves_source_reply_but_defers_target_link(tmp_path: Path) -> None:
    source = _sqlite_messages(tmp_path)
    target = FakeTarget()
    try:
        rows, digest = _insert_rows(
            source,
            target,
            table="messages",
            columns=("id", "body", "reply_to_id"),
            order_by=("id",),
            null_reply_reference=True,
        )
    finally:
        source.close()

    assert rows == 2
    assert len(digest) == 64
    inserted = [row for _, batch in target.executemany_calls for row in batch]
    assert inserted == [(1, "private-body-one", None), (2, "private-body-two", None)]
    assert all("private-body" not in repr(call) for call in target.calls)


def test_message_insert_batches_are_bounded(tmp_path: Path) -> None:
    source = _sqlite_messages(tmp_path)
    target = FakeTarget()
    # Add enough deterministic rows to cross the row limit.
    source.executemany(
        "INSERT INTO messages (id,body,reply_to_id) VALUES (?,?,NULL)",
        [(value, f"body-{value}",) for value in range(3, MAX_BATCH_ROWS + 5)],
    )
    source.commit()
    try:
        count, _ = _insert_rows(source, target, table="messages", columns=("id", "body", "reply_to_id"), order_by=("id",))
    finally:
        source.close()
    assert count == MAX_BATCH_ROWS + 4
    assert len(target.executemany_calls) >= 2
    assert max(len(batch) for _, batch in target.executemany_calls) <= MAX_BATCH_ROWS


def test_reply_links_are_restored_after_message_ids_exist(tmp_path: Path) -> None:
    source = _sqlite_messages(tmp_path)
    target = FakeTarget()
    try:
        restored = _restore_reply_links(source, target)
    finally:
        source.close()
    assert restored == 1
    assert target.calls == [("UPDATE xaciona.messages SET reply_to_id=? WHERE id=?", (1, 2))]


def test_reply_restore_failure_blocks_transaction(tmp_path: Path) -> None:
    source = _sqlite_messages(tmp_path)

    class MissingReplyTarget(FakeTarget):
        def execute(self, sql: str, params: Any = ()):
            self.calls.append((sql, params))
            return FakeCursor(rowcount=0)

    try:
        with pytest.raises(MessagingMigrationError):
            _restore_reply_links(source, MissingReplyTarget())
    finally:
        source.close()


def test_identity_sequence_reset_uses_transactional_restart() -> None:
    target = FakeTarget()
    assert _reset_sequence(target, "groups") is True
    assert target.calls[1][0] == "ALTER TABLE xaciona.groups ALTER COLUMN id RESTART WITH 8"
    assert target.calls[2][0] == "SELECT last_value,is_called FROM xaciona.groups_id_seq"


def test_identity_sequence_reset_rejects_unapproved_table() -> None:
    with pytest.raises(MessagingMigrationError):
        _reset_sequence(FakeTarget(), "users")


def test_runtime_role_check_rejects_membership_or_elevated_attribute() -> None:
    class RestrictedConnection:
        def __init__(self, row):
            self.row = row

        def execute(self, _sql):
            names = ("rolcanlogin", "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit", "has_memberships")
            return FakeCursorResult(tuple(self.row), names)

    assert _target_app_is_restricted(RestrictedConnection((True, False, False, False, False, False, False, False)))
    assert not _target_app_is_restricted(RestrictedConnection((True, False, False, False, False, False, False, True)))
    assert not _target_app_is_restricted(RestrictedConnection((True, True, False, False, False, False, False, False)))


def test_report_writer_refuses_overwrite_and_report_has_no_message_content(tmp_path: Path) -> None:
    path = tmp_path / "pg5.json"
    report = _report_base("dry_run", Path("officechat.db"), "xaciona_pg42_test")
    _write_report(path, report)
    rendered = path.read_text(encoding="utf-8")
    assert "private-body" not in rendered
    assert "cutover_authorized" in rendered
    with pytest.raises(MessagingMigrationError):
        _write_report(path, report)


def test_empty_digest_is_sha256_empty() -> None:
    assert hashlib.sha256(b"").hexdigest() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
