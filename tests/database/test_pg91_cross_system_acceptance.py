from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.database.pg9_cross_system_acceptance import (
    TARGET_DATABASE_RE,
    compare_counts,
    fingerprint_rows,
    evaluate_admin_account_permissions,
    summarize_migration_ledger,
    validate_staging_target,
    verify_phase_evidence,
)


def test_staging_target_requires_local_test_database_and_migrator_role():
    validate_staging_target("xaciona_pg42_test", "127.0.0.1", "xaciona_migrator")
    assert TARGET_DATABASE_RE.fullmatch("xaciona_pg42_test")
    with pytest.raises(ValueError):
        validate_staging_target("xaciona", "127.0.0.1", "xaciona_migrator")
    with pytest.raises(ValueError):
        validate_staging_target("xaciona_pg42_test", "db.example.com", "xaciona_migrator")
    with pytest.raises(ValueError):
        validate_staging_target("xaciona_pg42_test", "127.0.0.1", "postgres")


def test_migration_ledger_verifies_all_immutable_registered_checksums():
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS, _postgresql_migration_checksum
    records = [
        {
            "version": migration.version,
            "name": migration.name,
            "checksum": _postgresql_migration_checksum(migration),
        }
        for migration in POSTGRESQL_MIGRATIONS
    ]
    result = summarize_migration_ledger(records)
    expected_versions = [migration.version for migration in POSTGRESQL_MIGRATIONS]
    assert result["status"] == "passed"
    assert result["applied_versions"] == expected_versions
    assert result["expected_versions"] == expected_versions
    assert result["missing_versions"] == []
    assert result["unknown_versions"] == []
    assert result["checksum_or_name_mismatches"] == []


def test_migration_ledger_blocks_missing_unknown_duplicate_or_changed_records():
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS, _postgresql_migration_checksum
    records = [
        {"version": m.version, "name": m.name, "checksum": _postgresql_migration_checksum(m)}
        for m in POSTGRESQL_MIGRATIONS
    ]
    incomplete = summarize_migration_ledger(records[:-1])
    assert incomplete["status"] == "blocked"
    assert incomplete["missing_versions"] == [POSTGRESQL_MIGRATIONS[-1].version]
    changed = [dict(record) for record in records]
    changed[2]["checksum"] = "0" * 64
    mismatch = summarize_migration_ledger(changed)
    assert mismatch["status"] == "blocked"
    assert "0003:checksum" in mismatch["checksum_or_name_mismatches"]
    duplicate = summarize_migration_ledger(records + [records[0]])
    assert duplicate["status"] == "blocked"
    assert duplicate["duplicate_versions"] == ["0001"]
    unknown = summarize_migration_ledger(records + [{"version": "9999", "name": "unknown", "checksum": "x"}])
    assert unknown["unknown_versions"] == ["9999"]


def test_fingerprint_is_deterministic_and_does_not_return_row_data():
    first = fingerprint_rows([(1, "admin", True), (2, "member", False)])
    second = fingerprint_rows([(1, "admin", True), (2, "member", False)])
    reordered = fingerprint_rows([(2, "member", False), (1, "admin", True)])
    assert first == second
    assert first == reordered
    assert first[0] == 2
    assert len(first[1]) == 64


def test_current_snapshot_differences_are_reported_as_informational():
    result = compare_counts({"users": 4, "groups": 2}, {"users": 5, "groups": 2})
    assert result["classification"] == "informational_current_snapshot_comparison"
    assert result["matching_table_count"] == 1
    assert result["differing_tables"] == ["users"]
    assert result["tables"]["users"]["delta_postgresql_minus_sqlite"] == 1


def test_evidence_verification_preserves_pg6_metadata_only_scope(tmp_path: Path):
    dirs = {
        "PG41-Preflight": [
            ("PG41-preflight-source.json", "PG-4.1", None, "passed", {"source_preflight": {"status": "passed"}, "writes_performed": False, "cutover_authorized": False})
        ],
        "PG42-Reports": [
            ("PG42-users-verify.json", "PG-4.2", "verify_only", "passed", {"sqlite_source_modified": False, "cutover_authorized": False, "reconciliation": {"users_match": True, "bootstrap_marker_match": True}})
        ],
        "PG43-46-Reports": [
            ("PG43-46-account-state-verify.json", "PG-4.3-4.6", "verify_only", "passed", {}),
            ("PG46-runtime-verify.json", "PG-4.6", "runtime_acceptance", "passed", {"production_cutover_authorized": False, "probe": {"temporary_sessions_created": 2, "temporary_sessions_removed": 2, "temporary_sessions_remaining": 0}})
        ],
        "PG5-Reports": [
            ("PG5-messaging-verify-run.json", "PG-5.2-5.6", "verify_only", "passed", {}),
            ("PG5-runtime-run.json", "PG-5.6", "runtime_acceptance", "passed", {}),
        ],
        "PG6-Reports": [
            ("PG6-files-polls-verify-run.json", "PG-6.1-6.6", "verify_only", "passed_with_scope_exclusions", {
                "metadata_only": True,
                "migration_scope": "metadata_only_legacy_file_payloads_excluded",
                "subphases": {"PG-6.3": {"status": "waived_by_operator", "legacy_file_payloads_transferred": 0}},
            }),
            ("PG6-runtime-run.json", "PG-6.7", "runtime_acceptance", "passed", {}),
        ],
        "PG7-Reports": [
            ("PG7-final-acceptance-run.json", "PG-7.5_to_PG-7.8", "full_staging_acceptance", "passed", {"stages": [{"status": "passed"}], "sqlite_source_modified": False, "production_cutover_authorized": False})
        ],
        "PG8-Reports": [
            ("PG8-final-acceptance-run.json", "PG-8 Final", "offline_phase_evidence_consolidation", "passed", {
                "phases": {f"PG-8.{i}": "passed" for i in range(1, 8)},
                "target": {"database": "xaciona_pg42_test", "classification": "local_staging_only"},
                "evidence": {},
                "safety": {
                    "application_data_writes_performed": False,
                    "schema_or_migration_changes_performed": False,
                    "sqlite_source_modified": False,
                    "key_files_modified": False,
                    "production_cutover_authorized": False,
                },
            })
        ],
    }
    for folder, reports in dirs.items():
        (tmp_path / folder).mkdir()
        for filename, phase, mode, status, extra in reports:
            payload = {"phase": phase, "status": status, **extra}
            if mode is not None:
                payload["mode"] = mode
            if phase != "PG-4.1" and "target" not in extra:
                payload["target"] = {"database": "xaciona_pg42_test"}
            (tmp_path / folder / filename).write_text(json.dumps(payload), encoding="utf-8")
    result = verify_phase_evidence(tmp_path, "xaciona_pg42_test")
    assert result["status"] == "passed"
    assert result["pg6_scope_exclusion"]["documented_unavailable_historical_payload_count"] == 5


def test_evidence_verification_blocks_wrong_target_or_missing_pg8_phase(tmp_path: Path):
    result = verify_phase_evidence(tmp_path, "xaciona_pg42_test")
    assert result["status"] == "blocked"
    assert len(result["issues"]) >= 7


def test_sqlite_readonly_uri_cannot_mutate_source(tmp_path: Path):
    path = tmp_path / "officechat.db"
    writer = sqlite3.connect(path)
    writer.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    writer.execute("INSERT INTO users(id) VALUES (1)")
    writer.commit()
    writer.close()

    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only = ON")
    assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("INSERT INTO users(id) VALUES (2)")
    connection.close()


def test_report_scope_excludes_secret_material_from_digest_spec():
    from scripts.database.pg9_cross_system_acceptance import FINGERPRINT_SPECS
    joined = " ".join(" ".join(columns) for columns in FINGERPRINT_SPECS.values()).lower()
    for forbidden in ("password_hash", "totp_secret_enc", "token_hash", "csrf_token_hash", "body", "avatar_blob", "metadata_json"):
        assert forbidden not in joined


def test_admin_permission_report_identifies_privilege_gap_without_mutating_database():
    route = (
        "core.create_user(c, ...)\n"
        "SELECT xaciona.pg9_admin_update_account(...)\n"
        "SELECT xaciona.pg9_admin_reset_account_password(...)\n"
        "SELECT xaciona.pg9_admin_delete_account(...)\n"
        "SELECT xaciona.pg9_create_member_for_admin(...)\n"
    )
    privileges = {
        "users_select": True,
        "users_create_member_function_execute": False,
        "users_admin_delete_function_execute": False,
        "users_admin_update_function_execute": False,
        "users_admin_password_reset_function_execute": False,
        "users_is_active_update": True,
        "users_deactivated_until_update": True,
        "users_totp_last_counter_update": True,
        "users_admin_functions_security_definer": True,
        "users_admin_helper_execute_privilege": False,
        "users_direct_insert_privilege": False,
        "users_direct_delete_privilege": False,
        "users_direct_sequence_usage": False,
        "users_direct_is_admin_update": False,
        "users_direct_display_name_update": False,
        "users_direct_password_hash_update": False,
    }
    result = evaluate_admin_account_permissions(privileges, route)
    assert result["status"] == "blocked"
    assert any("update function" in item for item in result["findings"])
    assert any("creation function" in item for item in result["findings"])
    assert any("deletion function" in item for item in result["findings"])


def test_admin_permission_report_flags_unavailable_route_source():
    result = evaluate_admin_account_permissions({"users_select": True}, "", route_present=False)
    assert result["status"] == "blocked"
    assert result["route_source_present"] is False


def test_admin_permission_report_accepts_narrow_scoped_functions_without_table_write_grants():
    route = (
        "SELECT xaciona.pg9_create_member_for_admin(...)\n"
        "SELECT xaciona.pg9_admin_delete_account(...)\n"
        "SELECT xaciona.pg9_admin_update_account(...)\n"
        "SELECT xaciona.pg9_admin_reset_account_password(...)\n"
    )
    privileges = {
        "users_select": True,
        "users_create_member_function_execute": True,
        "users_admin_delete_function_execute": True,
        "users_admin_update_function_execute": True,
        "users_admin_password_reset_function_execute": True,
        "users_is_active_update": True,
        "users_deactivated_until_update": True,
        "users_totp_last_counter_update": True,
        "users_admin_functions_security_definer": True,
        "users_admin_helper_execute_privilege": False,
        "users_direct_insert_privilege": False,
        "users_direct_delete_privilege": False,
        "users_direct_sequence_usage": False,
        "users_direct_is_admin_update": False,
        "users_direct_display_name_update": False,
        "users_direct_password_hash_update": False,
    }
    result = evaluate_admin_account_permissions(privileges, route)
    assert result["status"] == "passed"
    assert result["authorization_model"] == "scoped_security_definer_functions; no broad users-table write grants"
