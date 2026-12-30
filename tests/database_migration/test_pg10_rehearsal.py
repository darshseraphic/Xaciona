"""Focused tests for PG-10 preparation and reconciliation.

The SQLite target adapter below tests comparison logic only. PostgreSQL is
covered separately by the opt-in disposable-cluster rehearsal.
"""
from __future__ import annotations

import sqlite3
import hashlib
from contextlib import closing
from types import SimpleNamespace

import pytest

from tools.database_migration import pg10_rehearsal as pg10
from tools.database_migration.exclusive_publication import publish_exclusive


class Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.cursor = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.cursor:
            self.cursor.close()

    def execute(self, sql, params=()):
        self.cursor = self.conn.execute(sql.replace("xaciona.", "").replace("%s", "?"), params)

    def __iter__(self):
        return iter(self.cursor)


class Target:
    def __init__(self, conn):
        self.conn = conn

    def cursor(self, *, name):
        return Cursor(self.conn)

    def execute(self, sql, params=()):
        return self.conn.execute(sql.replace("xaciona.", "").replace("%s", "?"), params)


def make_tables():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    for table, columns in pg10.SPECS.items():
        conn.execute(f"CREATE TABLE {table} ({','.join(columns)})")
    return conn


def test_snapshot_is_new_and_source_is_readonly(tmp_path):
    source, snapshot = tmp_path / "source.db", tmp_path / "copy.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO messages VALUES (1,'synthetic')")
        conn.commit()
    original = source.read_bytes()
    result = pg10.prepare_snapshot(source, snapshot)
    assert result["status"] == "passed"
    assert result["transformations"][0]["column"] == "deleted_for_everyone"
    assert source.read_bytes() == original
    with closing(pg10.open_source(snapshot)) as conn:
        assert conn.execute("SELECT deleted_for_everyone FROM messages").fetchone()[0] == 0
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM messages")
    with pytest.raises(FileExistsError):
        pg10.create_snapshot(source, snapshot)


def test_existing_legacy_column_is_preserved(tmp_path):
    source = tmp_path / "source.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, deleted_for_everyone INTEGER)")
        conn.execute("INSERT INTO messages VALUES (1,1)")
        conn.commit()
    result = pg10.prepare_snapshot(source, tmp_path / "copy.db")
    assert result["transformations"] == []
    with closing(pg10.open_source(tmp_path / "copy.db")) as conn:
        assert conn.execute("SELECT deleted_for_everyone FROM messages").fetchone()[0] == 1


@pytest.mark.parametrize("host,port,db", [
    ("localhost", 5432, "xaciona_pg42_rehearsal_12345678_test"),
    ("192.0.2.1", 5432, "xaciona_pg42_rehearsal_12345678_test"),
    ("127.0.0.1", 0, "xaciona_pg42_rehearsal_12345678_test"),
    ("127.0.0.1", 5432, "xaciona"),
    ("127.0.0.1", 5432, "xaciona_pg42_staging_test"),
])
def test_target_rejects_ambiguous_selection(host, port, db):
    with pytest.raises(pg10.RehearsalError):
        pg10.validate_target(host, port, db)


def test_target_requires_tls_and_explicit_credentials(monkeypatch):
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.delenv("PGSERVICEFILE", raising=False)
    monkeypatch.delenv("PGOPTIONS", raising=False)
    db = "xaciona_pg42_rehearsal_12345678_test"
    with pytest.raises(pg10.RehearsalError):
        pg10.connect_target("127.0.0.1", 5432, db, "", "ca")
    monkeypatch.setenv("PGOPTIONS", "-c search_path=other")
    with pytest.raises(pg10.RehearsalError):
        pg10.connect_target("127.0.0.1", 5432, db, "synthetic", "ca")


def test_reconciliation_detects_values_keys_duplicates_and_unknown_tables():
    with closing(make_tables()) as source, closing(make_tables()) as destination:
        source.execute("INSERT INTO users(id,username) VALUES (1,'synthetic')")
        destination.execute("INSERT INTO users(id,username) VALUES (1,'synthetic')")
        source.execute("INSERT INTO sessions(token_hash,expires_at) VALUES ('expired',5)")
        assert pg10.reconcile(source, Target(destination), session_cutoff=5)["status"] == "passed"
        destination.execute("UPDATE users SET username='changed' WHERE id=1")
        result = pg10.reconcile(source, Target(destination), session_cutoff=5)
        assert result["tables"]["users"]["classification"] == "value_mismatch"
        destination.execute("INSERT INTO users(id,username) VALUES (1,'changed')")
        result = pg10.reconcile(source, Target(destination), session_cutoff=5)
        assert result["tables"]["users"]["target_duplicate_rows"] == 1
        destination.execute("DELETE FROM users")
        source.execute("CREATE TABLE unknown_table(id INTEGER)")
        result = pg10.reconcile(source, Target(destination), session_cutoff=5)
        assert result["status"] == "blocked"
        assert result["unclassified_tables"] == ["unknown_table"]
        assert result["tables"]["users"]["classification"] == "key_coverage_mismatch"


def test_multiset_preserves_types_and_duplicates():
    assert pg10.multiset([(1,), ("1",)]) == pg10.multiset([("1",), (1,)])
    assert pg10.multiset([(1,)]) != pg10.multiset([(1,), (1,)])
    assert pg10.multiset([(1,)]) != pg10.multiset([("1",)])


def test_publication_never_overwrites_existing_file(tmp_path):
    temp, dest = tmp_path / "temp", tmp_path / "dest"
    temp.write_bytes(b"new")
    dest.write_bytes(b"existing")
    with pytest.raises(OSError):
        publish_exclusive(temp, dest)
    assert dest.read_bytes() == b"existing"
    assert temp.read_bytes() == b"new"


def test_report_does_not_remove_a_reused_temporary_name(tmp_path, monkeypatch):
    from tools.database_migration import pg4_accounts

    def moved_then_reused(temporary, destination):
        temporary.rename(destination)
        temporary.write_text("another writer", encoding="utf-8")
        return False

    monkeypatch.setattr(pg4_accounts, "publish_exclusive", moved_then_reused)
    report = tmp_path / "report.json"
    pg4_accounts._write_report(report, {"status": "passed"})
    assert report.is_file()
    assert (tmp_path / "report.json.partial").read_text(encoding="utf-8") == "another writer"


def test_invalid_cutoff_is_rejected():
    with pytest.raises(pg10.RehearsalError):
        pg10.reconcile(None, None, session_cutoff=True)


class SettingTarget:
    def __init__(self, conn, *, database="xaciona_pg42_rehearsal_12345678_test"):
        self.conn, self.database = conn, database
        self.writes = 0

    def execute(self, sql, params=()):
        if "current_database() AS db" in sql:
            return SimpleNamespace(fetchone=lambda: {"db": self.database, "role": "xaciona_migrator",
                "address": "127.0.0.1", "port": 5432, "read_only": "off", "version": 180000})
        if "current_user AS role" in sql:
            return SimpleNamespace(fetchone=lambda: {"role": "xaciona_owner", "schema": "xaciona"})
        if "xaciona_schema_migrations" in sql:
            return SimpleNamespace(fetchall=lambda: [])
        if sql.startswith(("SET LOCAL", "SELECT pg_advisory")):
            return None
        if sql.startswith("INSERT"):
            self.writes += 1
        return self.conn.execute(sql.replace("xaciona.", "").replace("%s", "?"), params)


def test_storage_setting_is_idempotent_and_conflicts_fail_closed(monkeypatch):
    monkeypatch.setattr(pg10, "validate_postgresql_schema", lambda _: SimpleNamespace(is_valid=True))
    monkeypatch.setattr(pg10, "summarize_migration_ledger", lambda _: {"status": "passed"})
    db = "xaciona_pg42_rehearsal_12345678_test"
    with closing(make_tables()) as source, closing(make_tables()) as dest:
        source.execute("INSERT INTO server_settings VALUES ('storage_limit_gb','12',1,NULL)")
        target = SettingTarget(dest)
        assert pg10.migrate_storage_setting(source, target, "127.0.0.1", 5432, db)["action"] == "inserted"
        assert pg10.migrate_storage_setting(source, target, "127.0.0.1", 5432, db)["action"] == "already_identical"
        dest.execute("UPDATE server_settings SET value='13'")
        with pytest.raises(pg10.RehearsalError):
            pg10.migrate_storage_setting(source, target, "127.0.0.1", 5432, db)
        assert target.writes == 1
        assert dest.execute("SELECT value FROM server_settings").fetchone()[0] == "13"
        wrong = SettingTarget(dest, database="production")
        with pytest.raises(pg10.RehearsalError):
            pg10.migrate_storage_setting(source, wrong, "127.0.0.1", 5432, db)
        assert wrong.writes == 0


def test_backup_inventory_distinguishes_checksum_and_restore(tmp_path):
    backup = tmp_path / "synthetic.dump"
    backup.write_bytes(b"PGDMPsynthetic archive content")
    checksum = hashlib.sha256(backup.read_bytes()).hexdigest()
    assert pg10.inventory_custom_backup(backup)["checksum_verified"] is False
    verified = pg10.inventory_custom_backup(backup, checksum)
    assert verified["checksum_verified"] is True
    assert verified["restore_verified"] is False
    assert pg10.inventory_custom_backup(backup, "0" * 64)["status"] == "blocked"
    with pytest.raises(pg10.RehearsalError):
        pg10.inventory_custom_backup(backup, "invalid")
    backup.write_bytes(b"not a dump")
    with pytest.raises(pg10.RehearsalError):
        pg10.inventory_custom_backup(backup)
