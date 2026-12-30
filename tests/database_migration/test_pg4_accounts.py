from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.database.backends.sqlite_schema import SCHEMA
from app.database.config import DatabaseSettings
from cryptography.fernet import Fernet
from tools.database_migration import pg4_accounts as pg42
from tools.database_migration.pg4_preflight import run_preflight


NOW = int(datetime.now(timezone.utc).timestamp())


def _source(path: Path) -> Path:
    key_path = path.parent / "totp.key"
    key = Fernet.generate_key()
    key_path.write_bytes(key)
    if hasattr(key_path, "chmod"):
        key_path.chmod(0o600)
    fernet = Fernet(key)
    current_secret = fernet.encrypt(b"JBSWY3DPEHPK3PXP")
    pending_secret = fernet.encrypt(b"KRSXG5DSNFXGOIDB")
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA)
        connection.execute(
            "INSERT INTO security_state(key,value,updated_at) VALUES('bootstrap_completed','1',?)",
            (NOW - 100,),
        )
        connection.execute(
            "INSERT INTO users(id,username,display_name,bio,avatar_mime,avatar_blob,password_hash,"
            "is_admin,is_active,created_at,username_updated_at,deactivated_until,totp_enabled,"
            "totp_secret_enc,totp_pending_secret_enc,totp_last_counter) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (7, "account-seven", "Seven", "Bio", "image/png", b"avatar", "$argon2id$test-hash",
             1, 1, NOW - 500, NOW - 200, None, 1, current_secret, pending_secret, 91),
        )
        connection.commit()
    finally:
        connection.close()
    return path


def _accepted_report(source: Path, target_database: str, path: Path) -> Path:
    current = run_preflight(sqlite_path=source, totp_key_path=source.parent / "totp.key")
    assert current["status"] == "passed"
    report = {
        "report_version": 1,
        "phase": "PG-4.1",
        # Match the test's fixed clock even when earlier suite tests take minutes.
        "generated_at": datetime.fromtimestamp(NOW, timezone.utc).isoformat().replace("+00:00", "Z"),
        "status": "passed",
        "source": {"backend": "sqlite", "file_name": source.name, "read_only": True, "snapshot_started": True},
        "source_preflight": current["source_preflight"],
        "postgresql_target": {
            "status": "passed", "database": target_database, "role": "xaciona_app",
            "transaction_read_only": True, "schema": {"valid": True},
        },
        "writes_performed": False,
        "cutover_authorized": False,
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


class _FakeRow:
    def __init__(self, columns, values):
        self.columns = tuple(columns)
        self.values = tuple(values)
        self.lookup = dict(zip(self.columns, self.values))

    def __getitem__(self, key):
        return self.lookup[key] if isinstance(key, str) else self.values[key]

    def __iter__(self):
        return iter(self.values)


class _FakeCursor:
    def __init__(self, rows=(), rowcount=0):
        self.rows = list(rows)
        self.rowcount = rowcount

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def __iter__(self):
        return iter(self.rows)


class _FakePGConnection:
    def __init__(self, state):
        self.state = state
        self.read_only = False
        self.snapshot = None
        self.closed = False
        self.committed = False

    def execute(self, sql, parameters=()):
        normalized = " ".join(sql.casefold().split())
        if normalized == "set transaction read only":
            self.read_only = True
            self.snapshot = (list(self.state["users"]), dict(self.state["security_state"]))
            return _FakeCursor()
        if normalized.startswith("set local role") or normalized.startswith("set local search_path"):
            if self.snapshot is None:
                self.snapshot = (list(self.state["users"]), dict(self.state["security_state"]))
            return _FakeCursor()
        if normalized.startswith("select pg_advisory_xact_lock"):
            return _FakeCursor()
        if "current_database() as database_name" in normalized:
            return _FakeCursor([_FakeRow(
                ("database_name", "session_role", "effective_role", "read_only"),
                ("xaciona_pg42_test", "xaciona_migrator", "xaciona_owner", "on" if self.read_only else "off"),
            )])
        if normalized == "select count(*) from xaciona.users":
            return _FakeCursor([_FakeRow(("count",), (len(self.state["users"]),))])
        if normalized.startswith("select count(*) from xaciona."):
            return _FakeCursor([_FakeRow(("count",), (0,))])
        if normalized == "select key,value,updated_at from xaciona.security_state order by key":
            rows = [_FakeRow(("key", "value", "updated_at"), (key, value[0], value[1]))
                    for key, value in sorted(self.state["security_state"].items())]
            return _FakeCursor(rows)
        if "from xaciona.security_state where key" in normalized:
            value = self.state["security_state"].get(str(parameters[0]))
            return _FakeCursor([] if value is None else [_FakeRow(("value", "updated_at"), value)])
        if normalized.startswith("insert into xaciona.security_state"):
            key, value, updated_at = parameters
            self.state["security_state"][str(key)] = (str(value), int(updated_at))
            return _FakeCursor(rowcount=1)
        if normalized.startswith("select setval("):
            self.state["sequence_reset"] = True
            return _FakeCursor([_FakeRow(("setval",), (1,))])
        if normalized.startswith("select ") and "from xaciona.users order by id" in normalized:
            columns = tuple(column.strip() for column in normalized.split("select ", 1)[1].split(" from ", 1)[0].split(","))
            rows = []
            for record in sorted(self.state["users"], key=lambda item: item[0]):
                mapping = dict(zip(pg42.USER_COLUMNS, record))
                rows.append(_FakeRow(columns, tuple(mapping[column] for column in columns)))
            return _FakeCursor(rows)
        raise AssertionError(f"Unexpected SQL in fake PostgreSQL connection: {sql}")

    def executemany(self, sql, records):
        if "insert into xaciona.users" not in sql.casefold():
            raise AssertionError("Unexpected executemany statement")
        if self.read_only:
            raise AssertionError("A read-only PostgreSQL transaction attempted a write")
        added = [tuple(record) for record in records]
        self.state["users"].extend(added)
        return _FakeCursor(rowcount=len(added))

    def commit(self):
        self.committed = True

    def rollback(self):
        if self.snapshot is not None:
            self.state["users"] = list(self.snapshot[0])
            self.state["security_state"] = dict(self.snapshot[1])

    def close(self):
        self.closed = True


class _FakeBackend:
    def __init__(self, settings):
        self.settings = settings
        self.state = {"users": [], "security_state": {}, "sequence_reset": False}
        self.connection = None
        self.closed = False

    def connect(self):
        self.connection = _FakePGConnection(self.state)
        return self.connection

    def validate_application_schema(self, connection):
        return None

    def close(self):
        self.closed = True


def _fake_settings() -> DatabaseSettings:
    return DatabaseSettings(
        backend="postgresql", data_dir=Path("."), sqlite_path=Path("officechat.db"),
        sqlite_timeout=15.0, postgres_host="127.0.0.1", postgres_port=5432,
        postgres_database="xaciona_pg42_test", postgres_user="xaciona_migrator",
        postgres_password="not-a-real-secret", postgres_pool_min_size=0,
        postgres_pool_max_size=1, postgres_pool_timeout=2.0,
    )


def test_pg42_preflight_requires_matching_recent_pg41_report(tmp_path: Path):
    source = _source(tmp_path / "officechat.db")
    report_path = _accepted_report(source, "xaciona_pg42_test", tmp_path / "pg41.json")
    report = pg42._load_preflight_report(
        report_path, source_path=source, target_database="xaciona_pg42_test", now_epoch=NOW
    )
    assert report["phase"] == "PG-4.1"

    with pytest.raises(pg42.MigrationError, match="different PostgreSQL target"):
        pg42._load_preflight_report(
            report_path, source_path=source, target_database="xaciona_pg42_other", now_epoch=NOW
        )


def test_pg42_rejects_warning_or_modified_preflight_report(tmp_path: Path):
    source = _source(tmp_path / "officechat.db")
    report_path = _accepted_report(source, "xaciona_pg42_test", tmp_path / "pg41.json")
    data = json.loads(report_path.read_text())
    data["status"] = "passed_with_warnings"
    report_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(pg42.MigrationError, match="not accepted"):
        pg42._load_preflight_report(
            report_path, source_path=source, target_database="xaciona_pg42_test", now_epoch=NOW
        )

    data["status"] = "passed"
    data["writes_performed"] = True
    report_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(pg42.MigrationError, match="read-only/no-cutover"):
        pg42._load_preflight_report(
            report_path, source_path=source, target_database="xaciona_pg42_test", now_epoch=NOW
        )


@pytest.mark.parametrize("offset", [-86401, 301])
def test_pg42_rejects_stale_or_future_preflight_report(tmp_path: Path, offset: int):
    source = _source(tmp_path / "officechat.db")
    report_path = _accepted_report(source, "xaciona_pg42_test", tmp_path / "pg41.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["generated_at"] = datetime.fromtimestamp(NOW + offset, timezone.utc).isoformat()
    report_path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(pg42.MigrationError, match="24 hours old"):
        pg42._load_preflight_report(
            report_path, source_path=source, target_database="xaciona_pg42_test", now_epoch=NOW
        )


def test_pg42_rejects_symlink_preflight_report(tmp_path: Path):
    source = _source(tmp_path / "officechat.db")
    accepted = _accepted_report(source, "xaciona_pg42_test", tmp_path / "accepted.json")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(accepted)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    with pytest.raises(pg42.MigrationError, match="symbolic link"):
        pg42._load_preflight_report(link, source_path=source, target_database="xaciona_pg42_test", now_epoch=NOW)


def test_record_hash_is_deterministic_and_binary_sensitive():
    import hashlib
    first = hashlib.sha256()
    second = hashlib.sha256()
    third = hashlib.sha256()
    pg42._hash_record(first, (7, "user", b"avatar", None))
    pg42._hash_record(second, (7, "user", b"avatar", None))
    pg42._hash_record(third, (7, "user", b"changed", None))
    assert first.digest() == second.digest()
    assert first.digest() != third.digest()


def test_pg42_dry_run_never_writes_and_apply_preserves_user_fields(tmp_path: Path, monkeypatch):
    source = _source(tmp_path / "officechat.db")
    report_path = _accepted_report(source, "xaciona_pg42_test", tmp_path / "pg41.json")
    settings = _fake_settings()
    backend = _FakeBackend(settings)
    monkeypatch.setattr(pg42, "load_database_settings", lambda: settings)
    monkeypatch.setattr(pg42, "PostgreSQLBackend", lambda value: backend)

    dry_report_path = tmp_path / "dry.json"
    dry_report = pg42.run_pg42_migration(
        sqlite_path=source, totp_key_path=None, preflight_report_path=report_path,
        report_path=dry_report_path, apply=False,
    )
    assert dry_report["status"] == "ready_for_apply"
    assert dry_report["writes_performed"] is False
    assert backend.state["users"] == []
    assert source.exists()

    apply_report_path = tmp_path / "apply.json"
    apply_report = pg42.run_pg42_migration(
        sqlite_path=source, totp_key_path=None, preflight_report_path=report_path,
        report_path=apply_report_path, apply=True,
    )
    assert apply_report["status"] == "passed"
    assert apply_report["writes_performed"] is True
    assert apply_report["reconciliation"]["users_match"] is True
    assert apply_report["reconciliation"]["bootstrap_marker_match"] is True
    assert apply_report["reconciliation"]["identity_sequence_reset"] is True
    assert len(backend.state["users"]) == 1
    migrated = dict(zip(pg42.USER_COLUMNS, backend.state["users"][0]))
    assert migrated["id"] == 7
    assert migrated["password_hash"] == "$argon2id$test-hash"
    assert migrated["avatar_blob"] == b"avatar"
    source_check = sqlite3.connect(source)
    try:
        expected_totp_ciphertext = source_check.execute(
            "SELECT totp_secret_enc FROM users WHERE id=7"
        ).fetchone()[0]
    finally:
        source_check.close()
    assert migrated["totp_secret_enc"] == expected_totp_ciphertext
    assert migrated["totp_last_counter"] == 91
    assert backend.state["security_state"]["bootstrap_completed"][0] == "1"
    encoded = apply_report_path.read_text(encoding="utf-8")
    assert "$argon2id$test-hash" not in encoded
    assert "account-seven" not in encoded
    assert "encrypted-totp" not in encoded
    assert "JBSWY3DPEHPK3PXP" not in encoded


def test_pg42_verify_only_compares_existing_import_without_writes(tmp_path: Path, monkeypatch):
    source = _source(tmp_path / "officechat.db")
    report_path = _accepted_report(source, "xaciona_pg42_test", tmp_path / "pg41.json")
    settings = _fake_settings()
    backend = _FakeBackend(settings)
    monkeypatch.setattr(pg42, "load_database_settings", lambda: settings)
    monkeypatch.setattr(pg42, "PostgreSQLBackend", lambda value: backend)

    pg42.run_pg42_migration(
        sqlite_path=source, totp_key_path=None, preflight_report_path=report_path,
        report_path=tmp_path / "apply.json", apply=True,
    )
    before = list(backend.state["users"])
    verified = pg42.run_pg42_migration(
        sqlite_path=source, totp_key_path=None, preflight_report_path=report_path,
        report_path=tmp_path / "verify.json", verify_only=True,
    )
    assert verified["status"] == "passed"
    assert verified["writes_performed"] is False
    assert backend.state["users"] == before


def test_pg42_apply_refuses_nonisolated_target(monkeypatch):
    from dataclasses import replace
    bad = replace(_fake_settings(), postgres_database="xaciona")
    monkeypatch.setattr(pg42, "load_database_settings", lambda: bad)
    with pytest.raises(pg42.MigrationError, match="isolated database"):
        pg42.run_pg42_migration(
            sqlite_path=Path("missing.db"), totp_key_path=None,
            preflight_report_path=Path("missing.json"), report_path=Path("report.json"),
        )
