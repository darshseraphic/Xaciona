"""Security Layer 6 audit logging, integrity, privacy and admin API tests."""
from __future__ import annotations

import json

import pytest

from app.db import db
from app.audit import AUDIT_KEY_PATH, archive_expired_events, verify_chain, write_event


def test_audit_chain_records_privacy_filtered_event_and_verifies(admin):
    me = admin.get("/api/me").json()
    with db() as conn:
        event_id = write_event(
            conn,
            event_type="test_sensitive_action",
            result="success",
            actor_user_id=int(me["id"]),
            action_scope="test.audit.write",
            source_hint="198.51.100.187",
            session_token="this-is-a-test-session-token-that-must-never-be-stored",
            correlation_id="test-correlation-123",
            metadata={
                "reason": "unit_test",
                "password": "must-not-be-stored",
                "authenticator_code": "123456",
                "count": 3,
            },
        )
        row = conn.execute("SELECT * FROM security_audit_events WHERE id=?", (event_id,)).fetchone()
        assert row["severity"] == "informational"
        assert row["source_hint"] == "198.51.100.0"
        assert row["actor_username"]
        assert row["session_fingerprint"]
        assert "must-not-be-stored" not in row["metadata_json"]
        assert "123456" not in row["metadata_json"]
        metadata = json.loads(row["metadata_json"])
        assert metadata == {"count": 3, "reason": "unit_test"}
        assert "this-is-a-test-session-token" not in str(dict(row))
        assert verify_chain(conn)["status"] == "verified"


def test_audit_preserves_already_masked_ipv6_source_prefix(admin):
    with db() as conn:
        event_id = write_event(
            conn, event_type="audit_ipv6_source_probe", result="success",
            source_hint="2001:db8:abcd:1234::/64",
        )
        row = conn.execute("SELECT source_hint FROM security_audit_events WHERE id=?", (event_id,)).fetchone()
        assert row["source_hint"] == "2001:db8:abcd:1234::/64"
        assert verify_chain(conn)["status"] == "verified"


def test_audit_integrity_verification_detects_and_recovers_from_record_tampering(admin):
    me = admin.get("/api/me").json()
    with db() as conn:
        event_id = write_event(
            conn, event_type="audit_test_integrity_probe", result="success",
            actor_user_id=int(me["id"]), metadata={"marker": "original"},
        )
        original = conn.execute("SELECT metadata_json FROM security_audit_events WHERE id=?", (event_id,)).fetchone()[0]
        conn.execute("UPDATE security_audit_events SET metadata_json=? WHERE id=?", ('{"marker":"tampered"}', event_id))
    with db() as conn:
        result = verify_chain(conn)
        assert result["status"] == "failed"
        assert result["reason"] == "event_hash_mismatch"
    with db() as conn:
        conn.execute("UPDATE security_audit_events SET metadata_json=? WHERE id=?", (original, event_id))
        assert verify_chain(conn)["status"] == "verified"


def test_audit_key_replacement_is_detected(admin):
    original = AUDIT_KEY_PATH.read_bytes()
    try:
        AUDIT_KEY_PATH.write_bytes(b"z" * 32)
        with db() as conn:
            with pytest.raises(RuntimeError, match="audit key does not match this database"):
                write_event(conn, event_type="test_audit_key", result="success")
    finally:
        AUDIT_KEY_PATH.write_bytes(original)
    with db() as conn:
        assert verify_chain(conn)["status"] == "verified"


def test_admin_audit_api_lists_events_integrity_and_alerts(admin):
    me = admin.get("/api/me").json()
    with db() as conn:
        write_event(
            conn, event_type="administrator_permission_probe", result="denied",
            actor_user_id=int(me["id"]), action_scope="test.audit.alert",
            metadata={"reason": "test_alert"}, severity="high",
        )
    response = admin.get("/api/admin/security/audit?limit=20")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] >= 1
    assert any(item["event_type"] == "administrator_permission_probe" for item in data["events"])

    integrity = admin.get("/api/admin/security/audit/integrity")
    assert integrity.status_code == 200, integrity.text
    assert integrity.json()["status"] == "verified"

    alerts = admin.get("/api/admin/security/audit/alerts?status=open")
    assert alerts.status_code == 200, alerts.text
    matching = next(item for item in alerts.json() if item["event_type"] == "administrator_permission_probe")
    acknowledged = admin.post(f"/api/admin/security/audit/alerts/{matching['id']}/acknowledge", json={})
    assert acknowledged.status_code == 200, acknowledged.text


def test_audit_export_is_available_to_global_admin(admin):
    response = admin.get("/api/admin/security/audit/export?format=csv")
    assert response.status_code == 200, response.text
    assert "text/csv" in response.headers.get("content-type", "")
    assert "attachment;" in response.headers.get("content-disposition", "")


def test_audit_retention_keeps_chain_verifiable_and_never_reuses_event_ids(admin):
    with db() as conn:
        first_id = write_event(conn, event_type="audit_retention_probe", result="success", metadata={"probe": 1})
        archived = archive_expired_events(conn, timestamp=first_future_retention_time())
        assert archived >= 1
        assert conn.execute("SELECT COUNT(*) FROM security_audit_events WHERE id<=?", (first_id,)).fetchone()[0] == 0
        assert verify_chain(conn)["status"] == "verified"
        next_id = write_event(conn, event_type="audit_after_retention_probe", result="success", metadata={"probe": 2})
        assert next_id > first_id
        assert verify_chain(conn)["status"] == "verified"


def first_future_retention_time():
    # More than one retention period beyond the current event timestamps.
    import time
    return int(time.time()) + 400 * 86400


def test_non_admin_attempt_to_open_admin_audit_api_is_recorded(admin):
    from tests.helpers import PW, login

    created = admin.post("/api/admin/users", json={"username": "auditreader", "password": PW})
    assert created.status_code == 200, created.text
    member, logged_in = login("auditreader")
    assert logged_in.status_code == 200, logged_in.text
    denied = member.get("/api/admin/security/audit")
    assert denied.status_code == 403
    with db() as conn:
        event = conn.execute(
            "SELECT * FROM security_audit_events WHERE event_type='administrator_route_access_denied' "
            "AND actor_id_snapshot=? ORDER BY id DESC LIMIT 1",
            (created.json()["id"],),
        ).fetchone()
        assert event is not None
        assert event["result"] == "denied"
        assert event["severity"] == "high"
        assert verify_chain(conn)["status"] == "verified"


def test_concurrent_audit_appends_are_serialized_without_forking_chain(admin):
    from concurrent.futures import ThreadPoolExecutor

    def append_event(index: int) -> int:
        with db() as conn:
            return write_event(
                conn, event_type="concurrent_audit_probe", result="success",
                metadata={"worker": index},
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        event_ids = list(pool.map(append_event, range(8)))
    assert len(set(event_ids)) == 8
    with db() as conn:
        assert verify_chain(conn)["status"] == "verified"


def test_retention_checkpoint_detects_rows_reinserted_into_archived_prefix(admin):
    with db() as conn:
        write_event(conn, event_type="audit_archived_prefix_probe", result="success")
        archive_expired_events(conn, timestamp=first_future_retention_time())
        checkpoint = conn.execute("SELECT last_event_id FROM security_audit_checkpoints ORDER BY id DESC LIMIT 1").fetchone()
        assert checkpoint is not None
        conn.execute(
            "INSERT INTO security_audit_events (id,created_at,event_type,action_scope,result,source_hint,metadata_json,severity) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (int(checkpoint["last_event_id"]), 1, "resurrected_probe", "", "success", "unknown", "{}", "informational"),
        )
        assert verify_chain(conn)["reason"] == "retained_prefix_contains_archived_rows"


def test_init_db_migrates_legacy_audit_table_before_creating_severity_index(tmp_path, monkeypatch):
    """Existing databases must add Layer 6 columns before indexing them."""
    import sqlite3
    from pathlib import Path
    import app.db as db_module

    database_path = tmp_path / "legacy-xaciona.db"
    data_dir = tmp_path / "data"
    files_dir = data_dir / "files"
    temp_dir = data_dir / "uploads_tmp"
    data_dir.mkdir(parents=True)

    # This represents the audit table schema used before Security Layer 6.
    with sqlite3.connect(database_path) as legacy:
        legacy.execute(
            """CREATE TABLE security_audit_events (
                id INTEGER PRIMARY KEY,
                created_at INTEGER NOT NULL,
                actor_user_id INTEGER,
                target_user_id INTEGER,
                event_type TEXT NOT NULL,
                action_scope TEXT NOT NULL DEFAULT '',
                result TEXT NOT NULL,
                source_hint TEXT NOT NULL DEFAULT 'unknown',
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )"""
        )
        legacy.execute(
            "INSERT INTO security_audit_events "
            "(created_at,event_type,result,metadata_json) VALUES (1,'legacy_probe','success','{}')"
        )

    monkeypatch.setattr(db_module, "DB_PATH", Path(database_path))
    monkeypatch.setattr(db_module, "DATA_DIR", Path(data_dir))
    monkeypatch.setattr(db_module, "FILES_DIR", Path(files_dir))
    monkeypatch.setattr(db_module, "TMP_DIR", Path(temp_dir))

    # Must complete rather than failing while SCHEMA creates an index on severity.
    db_module.init_db()

    with sqlite3.connect(database_path) as migrated:
        columns = {row[1] for row in migrated.execute("PRAGMA table_info(security_audit_events)")}
        assert "severity" in columns
        assert "event_hash" in columns
        assert migrated.execute(
            "SELECT severity FROM security_audit_events WHERE event_type='legacy_probe'"
        ).fetchone()[0] == "informational"
        indexes = {row[1] for row in migrated.execute("PRAGMA index_list(security_audit_events)")}
        assert "idx_security_audit_severity_created" in indexes
        assert migrated.execute("SELECT COUNT(*) FROM security_audit_events").fetchone()[0] == 1
