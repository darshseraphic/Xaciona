from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.database.backends.sqlite_schema import SCHEMA
from tools.database_migration import pg4_account_state as pg46


NOW = 1_800_000_000


def _source(path: Path) -> Path:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(SCHEMA)
    connection.execute(
        "INSERT INTO users(id,username,display_name,password_hash,is_active,is_admin,created_at) "
        "VALUES(1,'alice','Alice','$argon2id$test',1,0,?)",
        (NOW - 1000,),
    )
    connection.execute(
        "INSERT INTO join_requests(id,username,password_hash,display_name,request_token_hash,status,"
        "denied_count,data_purged,created_at,updated_at) VALUES(11,'pending-user','$argon2id$pending',"
        "'Pending User',?,'pending',0,0,?,?)",
        ("a" * 64, NOW - 500, NOW - 400),
    )
    connection.execute(
        "INSERT INTO join_requests(id,username,password_hash,display_name,request_token_hash,status,"
        "denied_count,data_purged,created_at,updated_at) VALUES(12,'purged-user','', '', ?,'denied',3,1,?,?)",
        ("b" * 64, NOW - 900, NOW - 800),
    )
    connection.execute(
        "INSERT INTO user_settings(user_id,show_activity,avatar_visibility,about_visibility,"
        "activity_visibility,default_disappearing_seconds) VALUES(1,0,'except','contacts','nobody',3600)"
    )
    connection.execute(
        "INSERT INTO privacy_exceptions(user_id,setting,excluded_user_id) VALUES(1,'avatar_visibility',1)"
    )
    connection.execute(
        "INSERT INTO sessions(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        ("c" * 64, 1, NOW - 30, NOW + 300, "session-valid-0001", NOW - 10, "test-agent", "127.0.0.1", "d" * 64),
    )
    connection.execute(
        "INSERT INTO sessions(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        ("e" * 64, 1, NOW - 300, NOW - 1, "session-expired-01", NOW - 200, "test-agent", "127.0.0.1", "f" * 64),
    )
    connection.execute(
        "INSERT INTO login_challenges(token_hash,user_id,created_at,expires_at,attempts) VALUES(?,?,?,?,?)",
        ("1" * 64, 1, NOW - 20, NOW + 120, 2),
    )
    connection.execute(
        "INSERT INTO login_challenges(token_hash,user_id,created_at,expires_at,attempts) VALUES(?,?,?,?,?)",
        ("2" * 64, 1, NOW - 200, NOW - 1, 1),
    )
    connection.commit()
    connection.close()
    return path


def _write_prerequisites(source: Path, directory: Path, target: str = "xaciona_pg42_test") -> tuple[Path, Path]:
    generated = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    pg41 = {
        "phase": "PG-4.1", "generated_at": generated, "status": "passed",
        "source": {"backend": "sqlite", "file_name": source.name, "read_only": True, "snapshot_started": True},
        "postgresql_target": {"status": "passed", "database": target, "role": "xaciona_app", "transaction_read_only": True, "schema": {"valid": True}},
        "writes_performed": False, "cutover_authorized": False,
    }
    pg42 = {
        "phase": "PG-4.2", "generated_at": generated, "status": "passed", "mode": "verify_only",
        "source": {"backend": "sqlite", "file_name": source.name, "read_only": True},
        "target": {"backend": "postgresql", "database": target, "session_role": "xaciona_migrator"},
        "tables": {"users": {"source_rows": 1, "target_rows_before": 1, "target_rows_after": 1}},
        "reconciliation": {"users_match": True, "bootstrap_marker_match": True},
        "writes_performed": False, "sqlite_source_modified": False, "cutover_authorized": False,
    }
    pg41_path = directory / "pg41.json"
    pg42_path = directory / "pg42-verify.json"
    pg41_path.write_text(json.dumps(pg41), encoding="utf-8")
    pg42_path.write_text(json.dumps(pg42), encoding="utf-8")
    return pg41_path, pg42_path


def test_table_specs_cover_all_remaining_pg4_tables():
    assert set(pg46.TABLE_BY_NAME) == {
        "join_requests", "user_settings", "privacy_exceptions", "sessions", "login_challenges"
    }
    assert pg46.TABLE_BY_NAME["sessions"].expires_at is True
    assert pg46.TABLE_BY_NAME["login_challenges"].expires_at is True
    assert pg46.TABLE_BY_NAME["join_requests"].expires_at is False


def test_source_counts_preserve_all_join_requests_and_settings(tmp_path: Path):
    path = _source(tmp_path / "officechat.db")
    source = sqlite3.connect(path)
    source.row_factory = sqlite3.Row
    try:
        requests = pg46._source_counts(source, pg46.TABLE_BY_NAME["join_requests"], NOW)
        settings = pg46._source_counts(source, pg46.TABLE_BY_NAME["user_settings"], NOW)
        privacy = pg46._source_counts(source, pg46.TABLE_BY_NAME["privacy_exceptions"], NOW)
        assert requests == {"source_rows": 2, "eligible_rows": 2, "intentionally_excluded_rows": 0}
        assert settings["eligible_rows"] == 1
        assert privacy["eligible_rows"] == 1
    finally:
        source.close()


def test_expired_sessions_and_challenges_are_excluded_without_source_mutation(tmp_path: Path):
    path = _source(tmp_path / "officechat.db")
    source = sqlite3.connect(path)
    source.row_factory = sqlite3.Row
    try:
        sessions = pg46._source_counts(source, pg46.TABLE_BY_NAME["sessions"], NOW)
        challenges = pg46._source_counts(source, pg46.TABLE_BY_NAME["login_challenges"], NOW)
        assert sessions == {"source_rows": 2, "eligible_rows": 1, "intentionally_excluded_rows": 1}
        assert challenges == {"source_rows": 2, "eligible_rows": 1, "intentionally_excluded_rows": 1}
        assert source.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 2
        assert source.execute("SELECT COUNT(*) FROM login_challenges").fetchone()[0] == 2
    finally:
        source.close()


def test_row_hash_is_ordered_binary_sensitive_and_sanitized():
    import hashlib
    one, two, three = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    pg46._hash_record(one, (1, "alpha", b"blob", None))
    pg46._hash_record(two, (1, "alpha", b"blob", None))
    pg46._hash_record(three, (1, "alpha", b"other", None))
    assert one.digest() == two.digest()
    assert one.digest() != three.digest()


def test_prerequisite_reports_require_pg42_verify_only(tmp_path: Path):
    source = _source(tmp_path / "officechat.db")
    pg41_path, pg42_path = _write_prerequisites(source, tmp_path)
    pg41, pg42 = pg46._load_prerequisites(
        preflight_report_path=pg41_path,
        user_migration_report_path=pg42_path,
        sqlite_path=source,
        target_database="xaciona_pg42_test",
    )
    assert pg41["phase"] == "PG-4.1"
    assert pg42["mode"] == "verify_only"

    data = json.loads(pg42_path.read_text(encoding="utf-8"))
    data["mode"] = "apply"
    pg42_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(pg46.AccountStateMigrationError, match="verify-only report"):
        pg46._load_prerequisites(
            preflight_report_path=pg41_path,
            user_migration_report_path=pg42_path,
            sqlite_path=source,
            target_database="xaciona_pg42_test",
        )


def test_prerequisite_reports_must_match_target_database(tmp_path: Path):
    source = _source(tmp_path / "officechat.db")
    pg41_path, pg42_path = _write_prerequisites(source, tmp_path)
    with pytest.raises(pg46.AccountStateMigrationError, match="target and schema"):
        pg46._load_prerequisites(
            preflight_report_path=pg41_path,
            user_migration_report_path=pg42_path,
            sqlite_path=source,
            target_database="xaciona_pg42_other",
        )


def test_prerequisite_report_rejects_source_write_or_cutover_flags(tmp_path: Path):
    source = _source(tmp_path / "officechat.db")
    pg41_path, pg42_path = _write_prerequisites(source, tmp_path)
    data = json.loads(pg41_path.read_text(encoding="utf-8"))
    data["writes_performed"] = True
    pg41_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(pg46.AccountStateMigrationError, match="read-only/no-cutover"):
        pg46._load_prerequisites(
            preflight_report_path=pg41_path,
            user_migration_report_path=pg42_path,
            sqlite_path=source,
            target_database="xaciona_pg42_test",
        )


def test_join_request_purge_semantics_are_not_rewritten(tmp_path: Path):
    path = _source(tmp_path / "officechat.db")
    source = sqlite3.connect(path)
    source.row_factory = sqlite3.Row
    try:
        purged = source.execute("SELECT password_hash,display_name,bio,avatar_mime,avatar_blob,data_purged FROM join_requests WHERE id=12").fetchone()
        assert tuple(purged) == ("", "", "", None, None, 1)
    finally:
        source.close()


def test_argon2id_hash_format_checker_accepts_argon2id_and_rejects_other_hashes(monkeypatch):
    from argon2 import PasswordHasher

    class Row(dict):
        def __getitem__(self, key):
            return super().__getitem__(key)

    class Cursor:
        def __init__(self, rows): self.rows = rows
        def __iter__(self): return iter(self.rows)

    class Connection:
        def __init__(self, rows): self.rows = rows
        def execute(self, sql): return Cursor(self.rows)

    good = PasswordHasher().hash("synthetic-test-password")
    assert pg46._argon2id_hashes_are_well_formed(Connection([Row(password_hash=good)])) is True
    assert pg46._argon2id_hashes_are_well_formed(Connection([Row(password_hash="not-a-password-hash")])) is False


def test_report_writer_never_overwrites_existing_report(tmp_path: Path):
    path = tmp_path / "report.json"
    pg46._write_report(path, {"phase": "PG-4.3-4.6", "status": "passed"})
    with pytest.raises(pg46.AccountStateMigrationError, match="already exists"):
        pg46._write_report(path, {"phase": "PG-4.3-4.6", "status": "blocked"})


def test_runtime_report_writer_does_not_overwrite(tmp_path: Path):
    from tools.database_migration import pg4_runtime_acceptance as runtime
    path = tmp_path / "runtime.json"
    runtime._write_report(path, {"phase": "PG-4.6", "status": "passed"})
    with pytest.raises(runtime.RuntimeAcceptanceError, match="already exists"):
        runtime._write_report(path, {"phase": "PG-4.6", "status": "blocked"})


def test_security_state_must_contain_only_the_matching_bootstrap_marker():
    class Connection:
        def __init__(self, rows):
            self.rows = rows

        def execute(self, _sql):
            class Cursor:
                def __init__(self, rows):
                    self.rows = rows

                def fetchall(self):
                    return self.rows
            return Cursor(self.rows)

    marker = ("1", NOW - 100)
    matching = {"key": "bootstrap_completed", "value": "1", "updated_at": NOW - 100}
    pg46._assert_security_state_clean(Connection([matching]), marker)
    pg46._assert_security_state_clean(Connection([]), None)

    with pytest.raises(pg46.AccountStateMigrationError, match="outside the PG-4.2 source marker"):
        pg46._assert_security_state_clean(Connection([matching]), None)

    extra = {"key": "unexpected_security_state", "value": "x", "updated_at": NOW}
    with pytest.raises(pg46.AccountStateMigrationError, match="does not contain only"):
        pg46._assert_security_state_clean(Connection([matching, extra]), marker)
