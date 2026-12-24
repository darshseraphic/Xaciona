from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.database_migration import pg7_rate_limit as pg73


def make_source(tmp_path: Path, *, malformed_bucket: bool = False, malformed_event: bool = False) -> tuple[Path, sqlite3.Connection]:
    path = tmp_path / "officechat.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE rate_limit_buckets (
            scope TEXT NOT NULL, key_hash TEXT NOT NULL, tokens REAL NOT NULL,
            updated_at INTEGER NOT NULL, window_started_at INTEGER NOT NULL,
            counter INTEGER NOT NULL, consecutive_failures INTEGER NOT NULL,
            blocked_until INTEGER NOT NULL, penalty_level INTEGER NOT NULL,
            PRIMARY KEY(scope,key_hash)
        );
        CREATE TABLE security_events (
            id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL, scope TEXT NOT NULL,
            event_type TEXT NOT NULL, key_fingerprint TEXT NOT NULL,
            source_hint TEXT NOT NULL DEFAULT 'unknown', retry_after INTEGER NOT NULL DEFAULT 0,
            actor_user_id INTEGER, metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE server_settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL,
            updated_by_user_id INTEGER
        );
    """)
    old_updated = 1_700_000_000
    valid_hash = "a" * 64
    conn.execute(
        "INSERT INTO rate_limit_buckets VALUES (?,?,?,?,?,?,?,?,?)",
        ("login_pair_failures", "z" * 64 if malformed_bucket else valid_hash,
         2.5, old_updated, old_updated, 3, 3, 1_800_000_000, 1),
    )
    conn.execute(
        "INSERT INTO rate_limit_buckets VALUES (?,?,?,?,?,?,?,?,?)",
        ("login_source", "b" * 64, 5.0, 1_799_999_000, 0, 0, 0, 0, 0),
    )
    fingerprint = "x" * 20 if malformed_event else "c" * 20
    conn.execute(
        "INSERT INTO security_events VALUES (?,?,?,?,?,?,?,?,?)",
        (7, 1_799_999_100, "login_pair_failures", "cooldown_started", fingerprint,
         "192.0.2.0", 60, None, json.dumps({"policy": "synthetic"})),
    )
    conn.execute(
        "INSERT INTO server_settings VALUES (?,?,?,?)",
        (pg73.SERVER_SETTING_KEY, "1799999000", 1_799_999_000, None),
    )
    conn.commit()
    return path, conn


def test_source_inventory_counts_and_retention_are_observational(tmp_path: Path):
    _, conn = make_source(tmp_path)
    try:
        inventory = pg73._source_inventory(conn, now=1_800_000_000)
        assert inventory["tables"]["rate_limit_buckets"]["rows"] == 2
        assert inventory["tables"]["security_events"]["rows"] == 1
        assert inventory["rate_limit_last_cleanup_at"]["rows"] == 1
        assert inventory["semantics"]["expired_buckets_eligible_for_retention"] == 1
        assert inventory["semantics"]["security_events_eligible_for_retention"] == 0
    finally:
        conn.close()


def test_source_inventory_rejects_malformed_rate_fingerprint(tmp_path: Path):
    _, conn = make_source(tmp_path, malformed_bucket=True)
    try:
        with pytest.raises(pg73.PG73MigrationError, match="invalid rate-limit bucket identity"):
            pg73._source_inventory(conn, now=1_800_000_000)
    finally:
        conn.close()


def test_source_inventory_rejects_unmasked_or_malformed_event_fingerprint(tmp_path: Path):
    _, conn = make_source(tmp_path, malformed_event=True)
    try:
        with pytest.raises(pg73.PG73MigrationError, match="invalid security telemetry fingerprint"):
            pg73._source_inventory(conn, now=1_800_000_000)
    finally:
        conn.close()


def test_source_setting_requires_single_nonnegative_integer_value(tmp_path: Path):
    _, conn = make_source(tmp_path)
    try:
        row = pg73._source_setting(conn)
        assert row[0] == "rate_limit_last_cleanup_at"
        assert row[1] == "1799999000"
        conn.execute("UPDATE server_settings SET value='not-a-time' WHERE key=?", (pg73.SERVER_SETTING_KEY,))
        with pytest.raises(pg73.PG73MigrationError, match="invalid value or timestamp"):
            pg73._source_setting(conn)
    finally:
        conn.close()


def test_digest_setting_is_deterministic_and_distinguishes_absence():
    row = ("rate_limit_last_cleanup_at", "123", 123, None)
    first = pg73._digest_setting(row)
    second = pg73._digest_setting(row)
    absent = pg73._digest_setting(None)
    assert first == second
    assert first[0] == 1
    assert absent[0] == 0
    assert first[1] != absent[1]


def test_plan_table_allows_exact_match_and_empty_target_only():
    digest = hashlib.sha256(b"source").hexdigest()
    assert pg73._plan_table({"rows": 2, "sha256": digest}, {"rows": 2, "sha256": digest}) == "already_matches_source"
    assert pg73._plan_table({"rows": 2, "sha256": digest}, {"rows": 0, "sha256": "empty"}) == "insert_source_snapshot"
    assert pg73._plan_table({"rows": 0, "sha256": "empty"}, {"rows": 0, "sha256": "empty"}) == "already_matches_source"


def test_plan_table_rejects_partial_or_conflicting_target():
    with pytest.raises(pg73.PG73MigrationError, match="conflicting partial or different"):
        pg73._plan_table({"rows": 3, "sha256": "source"}, {"rows": 1, "sha256": "partial"})


def test_plan_setting_is_insert_or_exact_noop_never_overwrite():
    source = ("rate_limit_last_cleanup_at", "123", 123, None)
    assert pg73._plan_setting(source, None) == "insert_source_value"
    assert pg73._plan_setting(source, source) == "already_matches_source"
    with pytest.raises(pg73.PG73MigrationError, match="conflicts with the source"):
        pg73._plan_setting(source, (source[0], "456", 456, None))


def test_migration_snapshot_fingerprint_is_order_independent_for_report_mapping():
    left = {
        "tables": {"rate_limit_buckets": {"rows": 1, "sha256": "aa"}, "security_events": {"rows": 2, "sha256": "bb"}},
        "rate_limit_last_cleanup_at": {"rows": 1, "sha256": "cc"},
        "semantics": {"expired_buckets_eligible_for_retention": 3},
    }
    right = {
        "tables": {"security_events": {"sha256": "bb", "rows": 2}, "rate_limit_buckets": {"sha256": "aa", "rows": 1}},
        "rate_limit_last_cleanup_at": {"sha256": "cc", "rows": 1},
        "semantics": {"expired_buckets_eligible_for_retention": 4},
    }
    assert pg73._migration_snapshot_fingerprint(left) == pg73._migration_snapshot_fingerprint(right)


def test_dry_run_report_validation_binds_target_and_source_snapshot(tmp_path: Path):
    snapshot = {
        "tables": {"rate_limit_buckets": {"rows": 2, "sha256": "aa"}, "security_events": {"rows": 0, "sha256": "ee"}},
        "rate_limit_last_cleanup_at": {"rows": 1, "sha256": "cc"},
    }
    report = {
        "phase": "PG-7.3", "mode": "dry_run", "status": "ready_for_apply",
        "generated_at": pg73._utc_now(), "writes_performed": False,
        "sqlite_source_modified": False, "postgresql_data_modified": False,
        "production_cutover_authorized": False, "target": {"database": "xaciona_pg42_test"},
        "source_inventory": snapshot,
    }
    path = tmp_path / "dry.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    validated = pg73._validate_dry_run_report(path, target_database="xaciona_pg42_test", current_snapshot=snapshot)
    assert validated["status"] == "ready_for_apply"
    with pytest.raises(pg73.PG73MigrationError, match="different PostgreSQL database"):
        pg73._validate_dry_run_report(path, target_database="xaciona_pg42_other", current_snapshot=snapshot)


def test_dry_run_report_validation_rejects_changed_source(tmp_path: Path):
    snapshot = {
        "tables": {"rate_limit_buckets": {"rows": 2, "sha256": "aa"}, "security_events": {"rows": 0, "sha256": "ee"}},
        "rate_limit_last_cleanup_at": {"rows": 1, "sha256": "cc"},
    }
    report = {
        "phase": "PG-7.3", "mode": "dry_run", "status": "ready_for_apply",
        "generated_at": pg73._utc_now(), "writes_performed": False,
        "sqlite_source_modified": False, "postgresql_data_modified": False,
        "production_cutover_authorized": False, "target": {"database": "xaciona_pg42_test"},
        "source_inventory": snapshot,
    }
    path = tmp_path / "dry.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    changed = {
        "tables": {"rate_limit_buckets": {"rows": 3, "sha256": "bb"}, "security_events": {"rows": 0, "sha256": "ee"}},
        "rate_limit_last_cleanup_at": {"rows": 1, "sha256": "cc"},
    }
    with pytest.raises(pg73.PG73MigrationError, match="source changed"):
        pg73._validate_dry_run_report(path, target_database="xaciona_pg42_test", current_snapshot=changed)


def test_apply_report_validation_requires_committed_matching_snapshot(tmp_path: Path):
    snapshot = {
        "tables": {"rate_limit_buckets": {"rows": 2, "sha256": "aa"}, "security_events": {"rows": 0, "sha256": "ee"}},
        "rate_limit_last_cleanup_at": {"rows": 1, "sha256": "cc"},
    }
    report = {
        "phase": "PG-7.3", "mode": "apply", "status": "passed",
        "data_transaction_committed": True, "generated_at": pg73._utc_now(),
        "sqlite_source_modified": False, "production_cutover_authorized": False,
        "target": {"database": "xaciona_pg42_test"}, "source_inventory": snapshot,
    }
    path = tmp_path / "apply.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert pg73._validate_apply_report(path, target_database="xaciona_pg42_test", current_snapshot=snapshot)["status"] == "passed"
    report["data_transaction_committed"] = False
    path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(pg73.PG73MigrationError, match="not accepted"):
        pg73._validate_apply_report(path, target_database="xaciona_pg42_test", current_snapshot=snapshot)


def test_open_sqlite_source_enforces_query_only(tmp_path: Path):
    path, conn = make_source(tmp_path)
    conn.close()
    readonly = pg73._open_sqlite_readonly(path)
    try:
        assert readonly.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            readonly.execute("DELETE FROM rate_limit_buckets")
    finally:
        readonly.rollback()
        readonly.close()


def test_insert_table_snapshot_uses_bounded_batches_and_preserves_ids(tmp_path: Path):
    _, source = make_source(tmp_path)

    class Target:
        def __init__(self):
            self.rows = []

        def executemany(self, sql, batch):
            assert sql.startswith("INSERT INTO xaciona.rate_limit_buckets")
            self.rows.extend(list(batch))

    target = Target()
    inserted = pg73._insert_table_snapshot(source, target, "rate_limit_buckets", pg73.RATE_LIMIT_COLUMNS)
    assert inserted == 2
    assert len(target.rows) == 2
    assert target.rows[0][0] == "login_pair_failures"
    assert target.rows[0][1] == "a" * 64
    source.close()


def test_safe_regular_file_rejects_symlink(tmp_path: Path):
    real = tmp_path / "real.key"
    real.write_bytes(b"x" * 32)
    link = tmp_path / "link.key"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are unavailable in this test environment")
    with pytest.raises(pg73.PG73MigrationError, match="symbolic link"):
        pg73._safe_regular_file(link, "test key")


def test_retention_policy_is_not_a_deletion_plan():
    # PG-7.3 only computes eligibility. No helper in the migration path issues
    # DELETE for expired buckets or old security events.
    source_text = Path(pg73.__file__).read_text(encoding="utf-8")
    assert "DELETE FROM xaciona.rate_limit_buckets" not in source_text
    assert "DELETE FROM xaciona.security_events" not in source_text
    assert "expired_buckets_deleted_during_migration\": 0" in source_text


def test_fingerprint_compatibility_uses_application_function_and_restores_key():
    from app import rate_limit as rate_limit_module

    previous = rate_limit_module._KEY
    try:
        assert pg73._verify_rate_limit_fingerprint_compatibility(b"a" * 32, b"a" * 32) is True
        assert rate_limit_module._KEY is previous
        assert pg73._verify_rate_limit_fingerprint_compatibility(b"a" * 32, b"b" * 32) is False
        assert rate_limit_module._KEY is previous
    finally:
        rate_limit_module._KEY = previous


def test_sequence_state_requires_pg76_application_sequence_access_to_remain_absent():
    class FakeConnection:
        def __init__(self, privileges):
            self.privileges = privileges
            self.calls = 0

        def execute(self, sql, params=()):
            self.calls += 1
            if "pg_get_serial_sequence" in sql:
                return FakeResult({"sequence_name": "xaciona.security_events_id_seq"})
            if "last_value,is_called" in sql:
                return FakeResult({"last_value": 1, "is_called": False})
            if "COALESCE(MAX(id),0)" in sql:
                return FakeResult({"max_id": 0})
            if "has_sequence_privilege" in sql:
                return FakeResult(self.privileges)
            raise AssertionError("Unexpected query in sequence-state test")

    class FakeResult:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    safe = pg73._sequence_state(FakeConnection({
        "usage_priv": False, "select_priv": False, "update_priv": False,
    }))
    assert safe["safe"] is True
    assert safe["application_role_access_absent_until_pg76"] is True

    unsafe = pg73._sequence_state(FakeConnection({
        "usage_priv": True, "select_priv": False, "update_priv": False,
    }))
    assert unsafe["application_role_access_absent_until_pg76"] is False


def test_runtime_permission_boundary_rejects_premature_security_events_access():
    class FakeResult:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class FakeConnection:
        def __init__(self, events_insert=False, settings_update=False):
            self.calls = 0
            self.events_insert = events_insert
            self.settings_update = settings_update

        def execute(self, sql, params=()):
            self.calls += 1
            if "has_table_privilege" in sql:
                return FakeResult({
                    "rate_select": True, "rate_insert": True,
                    "rate_update": True, "rate_delete": True,
                    "events_select": False, "events_insert": self.events_insert,
                    "events_update": False, "events_delete": False,
                })
            if "has_column_privilege" in sql:
                return FakeResult({
                    "key_insert": False, "value_insert": False,
                    "key_update": False, "value_update": self.settings_update,
                })
            raise AssertionError("Unexpected query in permission-boundary test")

    result = pg73._assert_runtime_permission_boundary(FakeConnection())
    assert result["pg76_grants_deferred"] is True

    with pytest.raises(pg73.PG73MigrationError, match="direct security telemetry access"):
        pg73._assert_runtime_permission_boundary(FakeConnection(events_insert=True))

    with pytest.raises(pg73.PG73MigrationError, match="direct server_settings write access"):
        pg73._assert_runtime_permission_boundary(FakeConnection(settings_update=True))


def test_audit_chain_guard_requires_pg75_pending_state(tmp_path: Path):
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

    class FakeResult:
        def fetchone(self):
            return {"n": 0}

    class FakeConnection:
        def execute(self, sql, params=()):
            assert "COUNT(*)" in sql
            return FakeResult()

    state = pg73._audit_guard_state(FakeConnection(), staging, "xaciona_pg42_test")
    assert state["application_startup_blocked_until_pg75"] is True

    (staging / ".xaciona-pg7-audit-chain-ready").write_text("ready\n", encoding="utf-8")
    with pytest.raises(pg73.PG73MigrationError, match="ready marker exists prematurely"):
        pg73._audit_guard_state(FakeConnection(), staging, "xaciona_pg42_test")


def test_semantic_validation_streams_rows_in_bounded_batches():
    class FakeCursor:
        def __init__(self, rows):
            self.rows = list(rows)
            self.calls = []

        def fetchmany(self, size):
            self.calls.append(size)
            batch, self.rows = self.rows[:size], self.rows[size:]
            return batch

    class FakeSource:
        def __init__(self):
            self.bucket_cursor = FakeCursor([
                {
                    "scope": "login_source", "key_hash": f"{i:064x}", "tokens": 1.5,
                    "updated_at": 1_799_999_000, "window_started_at": 1_799_999_000,
                    "counter": 0, "consecutive_failures": 0, "blocked_until": 0,
                    "penalty_level": 0,
                }
                for i in range(2505)
            ])
            self.event_cursor = FakeCursor([
                {
                    "id": i + 1, "created_at": 1_799_999_100, "scope": "login_source",
                    "event_type": "request_throttled", "key_fingerprint": f"{i:020x}",
                    "source_hint": "unknown", "retry_after": 1,
                    "actor_user_id": None, "metadata_json": "{}",
                }
                for i in range(2050)
            ])

        def execute(self, sql):
            if "FROM rate_limit_buckets" in sql:
                return self.bucket_cursor
            if "FROM security_events" in sql:
                return self.event_cursor
            raise AssertionError("Unexpected source query")

    source = FakeSource()
    result = pg73._validate_source_semantics(source, now=1_800_000_000)
    assert result["rate_limit_buckets"] == 2505
    assert result["security_events"] == 2050
    assert all(size == pg73.BATCH_SIZE for size in source.bucket_cursor.calls)
    assert all(size == pg73.BATCH_SIZE for size in source.event_cursor.calls)
