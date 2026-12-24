from __future__ import annotations

import json
import sqlite3
import hashlib
import hmac
from pathlib import Path

import pytest

from tools.database_migration.pg7_preflight import (
    KEYS,
    KeyMaterial,
    _audit_chain_status,
    _validate_pending_pg75_import_guard,
    _hash_record,
    _read_key,
    _validate_pg6_reports,
    _source_semantics,
    _sequence_high_water_safe,
    PROTECTED_AUDIT_SEQUENCE_TABLES,
    BLOCKING_SOURCE_SEMANTICS,
    open_source_readonly,
)


def test_source_sqlite_connection_is_read_only(tmp_path: Path) -> None:
    path = tmp_path / "officechat.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO sample VALUES (1)")
    conn.commit()
    conn.close()

    readonly = open_source_readonly(path)
    try:
        assert readonly.execute("PRAGMA query_only").fetchone()[0] == 1
        assert readonly.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            readonly.execute("INSERT INTO sample VALUES (2)")
    finally:
        readonly.rollback()
        readonly.close()

    check = sqlite3.connect(path)
    try:
        assert check.execute("SELECT COUNT(*) FROM sample").fetchone()[0] == 1
    finally:
        check.close()


def test_hash_record_is_deterministic_and_binary_safe() -> None:
    import hashlib

    first = hashlib.sha256()
    second = hashlib.sha256()
    _hash_record(first, (1, "safe", b"\x00\xff", None))
    _hash_record(second, (1, "safe", memoryview(b"\x00\xff"), None))
    assert first.hexdigest() == second.hexdigest()


def test_key_reader_checks_format_without_returning_key_to_report(tmp_path: Path) -> None:
    path = tmp_path / "audit.key"
    path.write_bytes(b"A" * 32)
    key = _read_key(path, "audit")
    assert key.present is True
    assert key.valid_format is True
    assert key.size_bytes == 32
    assert key.data == b"A" * 32

    path.write_bytes(b"short")
    invalid = _read_key(path, "audit")
    assert invalid.present is True
    assert invalid.valid_format is False
    assert invalid.size_bytes == 5


def test_uninitialized_audit_is_not_reported_as_integrity_failure() -> None:
    class EmptyConnection:
        def execute(self, sql, params=()):
            class Cursor:
                def fetchone(self):
                    return (0,)
            return Cursor()

    key = KeyMaterial("audit", Path("audit.key"), False, False, None, None, False)
    result = _audit_chain_status(EmptyConnection(), key, None, allow_legacy_unanchored=True)
    assert result["status"] == "not_initialized"




def test_empty_target_audit_chain_is_pending_only_with_valid_pg75_guard(tmp_path: Path) -> None:
    class EmptyConnection:
        def execute(self, sql, params=()):
            class Cursor:
                def fetchone(self):
                    return (0,)
            return Cursor()

    key_data = b"k" * 32
    key_path = tmp_path / "audit.key"
    key_path.write_bytes(key_data)
    key = KeyMaterial("audit", key_path, True, True, key_data, len(key_data), False)
    marker = hmac.new(key_data, KEYS["audit"]["marker_domain"], hashlib.sha256).hexdigest()

    # Without explicit PG-7.5 pending-guard validation, an empty chain plus a
    # key marker remains blocked rather than being silently accepted.
    blocked = _audit_chain_status(EmptyConnection(), key, marker, allow_legacy_unanchored=True)
    assert blocked["status"] == "blocked_incomplete_chain_state"

    accepted = _audit_chain_status(
        EmptyConnection(), key, marker,
        allow_legacy_unanchored=True,
        allow_empty_pending_import=True,
    )
    assert accepted["status"] == "pending_pg7_5_import"
    assert accepted["events"] == accepted["checkpoints"] == accepted["chain_state_rows"] == 0


def test_pending_pg75_guard_requires_matching_descriptor_and_pending_marker(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / ".xaciona-pg7-staging").write_text(json.dumps({
        "format_version": 1,
        "target_database": "xaciona_pg42_test",
        "audit_chain_state": "pending_pg7_5",
    }), encoding="utf-8")
    (staging / ".xaciona-pg7-audit-chain-import-pending").write_text(
        "target_database=xaciona_pg42_test\nrequired_phase=PG-7.5\n", encoding="utf-8"
    )

    result = _validate_pending_pg75_import_guard(staging, "xaciona_pg42_test")
    assert result == {"valid": True, "reason": "verified_pending_pg7_5_import"}

    (staging / ".xaciona-pg7-audit-chain-ready").write_text("released", encoding="utf-8")
    result = _validate_pending_pg75_import_guard(staging, "xaciona_pg42_test")
    assert result["valid"] is False


def test_pending_pg75_guard_rejects_wrong_database_or_phase(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / ".xaciona-pg7-staging").write_text(json.dumps({
        "format_version": 1,
        "target_database": "xaciona_pg42_other",
        "audit_chain_state": "pending_pg7_5",
    }), encoding="utf-8")
    (staging / ".xaciona-pg7-audit-chain-import-pending").write_text(
        "target_database=xaciona_pg42_other\nrequired_phase=PG-7.6\n", encoding="utf-8"
    )
    result = _validate_pending_pg75_import_guard(staging, "xaciona_pg42_test")
    assert result["valid"] is False


def test_legacy_only_audit_prefix_is_reported_for_baseline_not_rewritten() -> None:
    class LegacyConnection:
        def execute(self, sql, params=()):
            class Cursor:
                def fetchone(self):
                    if "COUNT(*) FROM security_audit_events WHERE event_hash" in sql:
                        return (0,)
                    if "COUNT(*) FROM security_audit_events" in sql:
                        return (4,)
                    return (0,)
            return Cursor()

    key = KeyMaterial("audit", Path("audit.key"), False, False, None, None, False)
    result = _audit_chain_status(LegacyConnection(), key, None, allow_legacy_unanchored=True)
    assert result["status"] == "legacy_unanchored_baseline_required"
    assert result["events"] == 4


def test_pg6_report_gate_requires_passed_runtime_and_metadata_scope(tmp_path: Path) -> None:
    data = tmp_path / "data.json"
    runtime = tmp_path / "runtime.json"
    data.write_text(json.dumps({
        "phase": "PG-6.1-6.6", "mode": "verify_only", "status": "passed_with_scope_exclusions",
        "metadata_only": True, "target": {"database": "xaciona_pg42_test"},
        "source": {"file_name": "officechat.db"}, "writes_performed": False,
        "sqlite_source_modified": False, "cutover_authorized": False,
        "generated_at": "2026-12-16T00:00:00Z",
    }), encoding="utf-8")
    runtime.write_text(json.dumps({
        "phase": "PG-6.7", "status": "passed", "target": {"database": "xaciona_pg42_test"},
        "production_cutover_authorized": False, "generated_at": "2026-12-16T00:00:01Z",
    }), encoding="utf-8")
    result = _validate_pg6_reports(data, runtime, "xaciona_pg42_test", Path("officechat.db"))
    assert result["metadata_only_legacy_blob_exclusion"] is True

    payload = json.loads(runtime.read_text(encoding="utf-8"))
    payload["status"] = "blocked"
    runtime.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(Exception):
        _validate_pg6_reports(data, runtime, "xaciona_pg42_test", Path("officechat.db"))


def test_operational_security_inventory_is_not_treated_as_integrity_failure() -> None:
    # Active grants, unused/consumed recovery codes, alerts and retention-age
    # counts are inventory for PG-7.2/7.3/7.4/7.5, not malformed source rows.
    operational = {
        "expired_rate_limit_buckets": 3,
        "security_events_older_than_retention": 2,
        "audit_events_older_than_retention": 1,
        "active_verification_grants": 4,
        "expired_or_consumed_verification_grants": 7,
        "unused_totp_recovery_codes": 5,
        "consumed_totp_recovery_codes": 6,
        "open_audit_alerts": 2,
        "acknowledged_audit_alerts": 8,
    }
    assert not (set(operational) & BLOCKING_SOURCE_SEMANTICS)
    assert BLOCKING_SOURCE_SEMANTICS == {
        "invalid_rate_limit_fingerprints",
        "invalid_security_event_fingerprints",
        "malformed_security_event_metadata",
        "invalid_totp_recovery_code_hashes",
        "invalid_verification_grant_hashes",
        "invalid_verification_grant_windows",
        "invalid_audit_results",
        "malformed_audit_metadata",
        "invalid_audit_severity",
        "malformed_audit_alert_details",
        "totp_enabled_without_secret",
        "totp_secret_without_enabled_flag",
    }


def test_security_event_fingerprint_uses_runtime_20_hex_prefix() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE rate_limit_buckets (scope TEXT,key_hash TEXT,updated_at INTEGER,blocked_until INTEGER);
        CREATE TABLE security_events (key_fingerprint TEXT,metadata_json TEXT,created_at INTEGER);
        CREATE TABLE totp_recovery_codes (code_hash TEXT,used_at INTEGER,created_at INTEGER);
        CREATE TABLE security_verification_grants (token_hash TEXT,expires_at INTEGER,issued_at INTEGER,consumed_at INTEGER);
        CREATE TABLE security_audit_events (result TEXT,metadata_json TEXT,severity TEXT,created_at INTEGER);
        CREATE TABLE users (totp_enabled INTEGER,totp_secret_enc TEXT);
        CREATE TABLE security_audit_alerts (details_json TEXT,status TEXT);
        INSERT INTO security_events VALUES ('0123456789abcdef0123','{}',1700000000);
        INSERT INTO security_events VALUES ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','{}',1700000000);
        INSERT INTO totp_recovery_codes VALUES ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',NULL,1700000000);
        INSERT INTO security_verification_grants VALUES ('bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',1700000100,1700000000,NULL);
        INSERT INTO security_audit_events VALUES ('success','{}','informational',1700000000);
        INSERT INTO security_audit_alerts VALUES ('{}','open');
    """)
    try:
        report = _source_semantics(conn)
        assert report["invalid_security_event_fingerprints"] == 1
        assert report["malformed_security_event_metadata"] == 0
        assert report["invalid_totp_recovery_code_hashes"] == 0
        assert report["invalid_verification_grant_hashes"] == 0
        assert report["invalid_verification_grant_windows"] == 0
        assert report["invalid_audit_results"] == 0
        assert report["malformed_audit_metadata"] == 0
        assert report["invalid_audit_severity"] == 0
        assert report["malformed_audit_alert_details"] == 0
    finally:
        conn.close()


def test_sequence_high_water_check_accounts_for_is_called_semantics() -> None:
    assert _sequence_high_water_safe(5, True, 5) is True
    assert _sequence_high_water_safe(4, True, 5) is False
    assert _sequence_high_water_safe(6, False, 5) is True
    assert _sequence_high_water_safe(5, False, 5) is False
    assert _sequence_high_water_safe(1, False, 0) is True


def test_only_audit_chain_sequences_are_forbidden_to_runtime_role() -> None:
    assert PROTECTED_AUDIT_SEQUENCE_TABLES == {
        "security_audit_events",
        "security_audit_checkpoints",
        "security_audit_alerts",
    }
    assert "security_events" not in PROTECTED_AUDIT_SEQUENCE_TABLES
    assert "totp_recovery_codes" not in PROTECTED_AUDIT_SEQUENCE_TABLES


def test_target_privilege_preflight_handles_full_acl_inventory_without_ledger_gaps() -> None:
    from tools.database_migration.pg7_preflight import _target_privileges

    class FakeConnection:
        def execute(self, sql, params=()):
            class Result:
                def __init__(self, row=None, rows=None):
                    self.row = row or {}
                    self.rows = rows or []

                def fetchone(self):
                    return self.row

                def fetchall(self):
                    return self.rows

            if "rolcanlogin" in sql:
                return Result({
                    "rolcanlogin": True, "rolsuper": False, "rolcreatedb": False,
                    "rolcreaterole": False, "rolreplication": False,
                    "rolbypassrls": False, "rolinherit": False, "has_memberships": False,
                })
            if "has_database_privilege" in sql:
                return Result({
                    "database_connect": True, "database_create": False,
                    "database_temp": False, "schema_usage": True, "schema_create": False,
                    "ledger_select": False, "ledger_insert": False,
                    "ledger_update": False, "ledger_delete": False,
                })
            if "has_column_privilege('xaciona_app','xaciona.server_settings','key','SELECT')" in sql:
                return Result({
                    "key_select": True, "value_select": True,
                    "insert_priv": False, "update_priv": False, "delete_priv": False,
                })
            if "SELECT a.attname" in sql:
                return Result(rows=[
                    {"attname": "key", "can_select": True},
                    {"attname": "value", "can_select": True},
                    {"attname": "updated_at", "can_select": False},
                    {"attname": "updated_by_user_id", "can_select": False},
                ])
            if "has_table_privilege('xaciona_app','xaciona.server_settings','SELECT')" in sql:
                return Result({"value": False})
            if "has_any_column_privilege('xaciona_app','xaciona.xaciona_schema_migrations'" in sql:
                return Result({"select_priv": False, "insert_priv": False, "update_priv": False, "references_priv": False})
            if "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations'" in sql:
                return Result({"truncate_priv": False, "references_priv": False, "trigger_priv": False})
            if "has_table_privilege('xaciona_app','xaciona.server_settings','TRUNCATE')" in sql:
                return Result({"truncate_priv": False, "references_priv": False, "trigger_priv": False})
            if "has_any_column_privilege('xaciona_app','xaciona.server_settings'" in sql:
                return Result({"insert_priv": False, "update_priv": False, "references_priv": False})
            if "has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','TRUNCATE')" in sql:
                return Result({"truncate_priv": False, "references_priv": False, "trigger_priv": False})
            if "has_table_privilege('xaciona_app','xaciona." in sql and "AS p_" in sql:
                table = next(name for name in (
                    "rate_limit_buckets", "security_events", "totp_recovery_codes",
                    "security_verification_grants", "security_audit_events",
                    "security_audit_checkpoints", "security_audit_chain_state",
                    "security_audit_alerts", "security_state",
                ) if f"xaciona.{name}" in sql)
                if table == "rate_limit_buckets":
                    return Result({"p_select": True, "p_insert": True, "p_update": True, "p_delete": True})
                return Result({"p_select": False, "p_insert": False, "p_update": False, "p_delete": False,
                               "p_truncate": False, "p_references": False, "p_trigger": False})
            if "has_any_column_privilege('xaciona_app','xaciona." in sql and "AS p_" in sql:
                return Result({"p_select": False, "p_insert": False, "p_update": False, "p_references": False})
            raise AssertionError(f"Unexpected SQL in privilege test: {sql}")

    result = _target_privileges(FakeConnection())
    assert result["role_restricted"] is True
    assert result["migration_ledger_access"] is False
    assert result["rate_limit_runtime_crud_ready"] is True
    assert result["rate_limit_extra_privileges_absent"] is True
    assert result["server_settings"]["read_access_is_narrow"] is True
    assert result["audit_privileges_absent"] is True


def test_digest_table_supports_pg4_users_totp_continuity() -> None:
    import hashlib
    from tools.database_migration.pg7_preflight import _digest_table

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            totp_enabled INTEGER NOT NULL,
            totp_secret_enc BLOB,
            totp_pending_secret_enc BLOB,
            totp_last_counter INTEGER
        )
    """)
    conn.executemany(
        "INSERT INTO users VALUES (?, ?, ?, ?, ?)",
        [
            (2, 1, b"ciphertext-b", None, 8),
            (1, 0, None, b"pending-a", -1),
        ],
    )
    columns = ("id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter")
    try:
        count, digest = _digest_table(conn, "users", columns)
        expected = hashlib.sha256()
        _hash_record(expected, (1, 0, None, b"pending-a", -1))
        _hash_record(expected, (2, 1, b"ciphertext-b", None, 8))
        assert count == 2
        assert digest == expected.hexdigest()
    finally:
        conn.close()
