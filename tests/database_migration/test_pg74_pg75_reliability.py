from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tools.database_migration.pg7_bulk_common import (
    acquire_advisory_xact_lock,
    validate_pg72_marker_bootstrap_contract,
)
from tools.database_migration.pg7_recovery import (
    ADVISORY_LOCK as PG74_LOCK,
    _validate_prerequisites as validate_pg74_prerequisites,
)
from tools.database_migration.pg7_audit import (
    ADVISORY_LOCK as PG75_LOCK,
    _validate_prerequisites as validate_pg75_prerequisites,
)


class _ExecuteSpy:
    def __init__(self):
        self.calls = []

    def execute(self, statement, parameters):
        self.calls.append((statement, parameters))


def test_pg74_and_pg75_use_distinct_valid_two_integer_advisory_locks():
    assert len(PG74_LOCK) == len(PG75_LOCK) == 2
    assert PG74_LOCK != PG75_LOCK
    for lock_key in (PG74_LOCK, PG75_LOCK):
        spy = _ExecuteSpy()
        acquire_advisory_xact_lock(spy, lock_key)
        assert spy.calls == [("SELECT pg_advisory_xact_lock(?, ?)", lock_key)]


def test_advisory_lock_rejects_invalid_key_shape_before_database_access():
    spy = _ExecuteSpy()
    with pytest.raises(ValueError, match="pair of signed 32-bit integers"):
        acquire_advisory_xact_lock(spy, (1, 2, 3))  # type: ignore[arg-type]
    assert spy.calls == []


def _report(phase: str, mode: str, *, status: str = "passed", **fields):
    return {
        "phase": phase, "mode": mode, "status": status,
        "generated_at": "2026-12-23T00:00:00Z",
        "target": {"database": "xaciona_pg42_test"},
        "sqlite_source_modified": False, "production_cutover_authorized": False,
        **fields,
    }


def test_pg75_prerequisites_accept_pg72_verify_only_report_mode(tmp_path, monkeypatch):
    shared_digest = {"rows": 1, "sha256": hashlib.sha256(b"unchanged").hexdigest()}
    pg71 = _report("PG-7.1", "read_only_preflight", status="ready_for_pg7_2_with_warnings",
        source={"read_only": True, "keys_and_integrity": {
            "audit_chain": {"status": "verified"},
            "key_marker_validation": {"audit": "verified", "rate_limit": "verified"},
        }}, writes_performed=False)
    pg72_marker = _report("PG-7.2", "apply", data_transaction_committed=True,
        key_files_modified=False, key_files_copied=False, audit_chain_initialized=False,
        source_markers={
            "audit_key_check": "verified_against_original_audit_key",
            "rate_limit_key_check": "verified_against_original_rate_limit_key",
        },
        target={
            "database": "xaciona_pg42_test",
            "bootstrap_completed_matches_source": True,
            "marker_results": {
                "audit_key_check": "verified",
                "rate_limit_key_check": "verified",
                "bootstrap_completed": "preserved",
            },
            "audit_chain_rows": {
                "security_audit_events": 0,
                "security_audit_checkpoints": 0,
                "security_audit_chain_state": 0,
            },
        })

    def key_report(mode: str, staged_status: str):
        return _report("PG-7.2-key-provisioning", mode, keys_rotated=False,
            key_continuity={
                "audit_chain_staged_key_status": "verified_with_staged_key",
                "rate_limit_fingerprint_compatibility": "verified",
                "totp_source_target_material_matches": True,
                "staged_keys": {name: staged_status for name in ("audit", "rate_limit", "totp")},
            },
            startup_guard={"application_startup_blocked_until_pg75": True,
                           "pending_marker_present": True, "ready_marker_present": False})

    pg73 = _report("PG-7.3", "verify_only",
        prior_apply_reference={"status": "passed"},
        reconciliation={name: {"matches": True} for name in
                        ("rate_limit_buckets", "security_events", "rate_limit_last_cleanup_at")},
        retention={"expired_buckets_deleted_during_migration": 0,
                   "security_events_deleted_during_migration": 0,
                   "all_source_rows_preserved": True})
    pg74 = _report("PG-7.4", "verify_only", prior_report_reference={"status": "passed"},
        active_verification_grants=0,
        source_inventory={"tables": {"totp_recovery_codes": shared_digest,
                                      "security_verification_grants": shared_digest}},
        target_inventory={"totp_recovery_codes": shared_digest,
                          "security_verification_grants": shared_digest})
    reports = {
        "pg71": pg71,
        "pg72_marker": pg72_marker,
        "pg72_apply": key_report("apply", "copied_and_verified"),
        "pg72_verify": key_report("verify_only", "verified_match"),
        "pg73": pg73,
        "pg74": pg74,
    }
    monkeypatch.setattr(
        "tools.database_migration.pg7_audit.read_json",
        lambda path, label: reports[Path(path).name],
    )
    paths = {name: tmp_path / name for name in reports}
    accepted = validate_pg75_prerequisites(
        "xaciona_pg42_test", paths["pg71"], paths["pg72_marker"], paths["pg72_apply"],
        paths["pg72_verify"], paths["pg73"], paths["pg74"],
    )
    assert accepted["pg72_key_verify"] == "2026-12-23T00:00:00Z"


def _canonical_pg72_marker_report():
    return _report("PG-7.2", "apply", data_transaction_committed=True,
        key_files_modified=False, key_files_copied=False, audit_chain_initialized=False,
        source_markers={
            "audit_key_check": "verified_against_original_audit_key",
            "rate_limit_key_check": "verified_against_original_rate_limit_key",
        },
        target={
            "database": "xaciona_pg42_test",
            "bootstrap_completed_matches_source": True,
            "marker_results": {
                "audit_key_check": "verified",
                "rate_limit_key_check": "verified",
                "bootstrap_completed": "preserved",
            },
            "audit_chain_rows": {
                "security_audit_events": 0,
                "security_audit_checkpoints": 0,
                "security_audit_chain_state": 0,
            },
        })


def test_pg72_marker_bootstrap_validator_accepts_actual_emitted_report_shape():
    validate_pg72_marker_bootstrap_contract(_canonical_pg72_marker_report())


def test_pg72_marker_bootstrap_validator_rejects_obsolete_report_shape():
    report = _report("PG-7.2", "apply", data_transaction_committed=True,
        target_marker_checks={"audit_key_check": "verified"})
    with pytest.raises(RuntimeError, match="target.marker_results"):
        validate_pg72_marker_bootstrap_contract(report)


def test_pg72_marker_bootstrap_validator_rejects_unverified_audit_marker():
    report = _canonical_pg72_marker_report()
    report["target"]["marker_results"]["audit_key_check"] = "missing_or_mismatch"
    with pytest.raises(RuntimeError, match="does not prove committed"):
        validate_pg72_marker_bootstrap_contract(report)


def test_pg72_marker_bootstrap_validator_rejects_nonempty_target_audit_chain():
    report = _canonical_pg72_marker_report()
    report["target"]["audit_chain_rows"]["security_audit_events"] = 1
    with pytest.raises(RuntimeError, match="does not prove committed"):
        validate_pg72_marker_bootstrap_contract(report)


def test_pg74_prerequisites_accept_the_real_pg72_marker_bootstrap_contract(tmp_path, monkeypatch):
    pg71 = _report("PG-7.1", "read_only_preflight", status="ready_for_pg7_2_with_warnings",
        source={"backend": "sqlite", "read_only": True}, writes_performed=False)

    def key_report(mode: str, staged_totp: str):
        return _report("PG-7.2-key-provisioning", mode,
            key_continuity={"staged_keys": {"totp": staged_totp}})

    pg73 = _report("PG-7.3", "verify_only",
        reconciliation={"rate_limit_buckets": {"matches": True}})
    reports = {
        "pg71": pg71,
        "pg72_marker": _canonical_pg72_marker_report(),
        "pg72_apply": key_report("apply", "copied_and_verified"),
        "pg72_verify": key_report("verify_only", "verified_match"),
        "pg73": pg73,
    }
    monkeypatch.setattr(
        "tools.database_migration.pg7_recovery.read_json",
        lambda path, label: reports[Path(path).name],
    )
    paths = {name: tmp_path / name for name in reports}

    accepted = validate_pg74_prerequisites(
        target_database="xaciona_pg42_test",
        pg71=paths["pg71"],
        pg72_marker=paths["pg72_marker"],
        pg72_key_apply=paths["pg72_apply"],
        pg72_key_verify=paths["pg72_verify"],
        pg73_verify=paths["pg73"],
    )

    assert accepted["pg72_marker_apply"] == "2026-12-23T00:00:00Z"


def test_pg74_prerequisites_reject_pg72_marker_report_with_missing_audit_marker(tmp_path, monkeypatch):
    pg71 = _report("PG-7.1", "read_only_preflight", status="ready_for_pg7_2_with_warnings",
        source={"backend": "sqlite", "read_only": True}, writes_performed=False)
    marker_report = _canonical_pg72_marker_report()
    marker_report["target"]["marker_results"]["audit_key_check"] = "missing_or_mismatch"

    def key_report(mode: str, staged_totp: str):
        return _report("PG-7.2-key-provisioning", mode,
            key_continuity={"staged_keys": {"totp": staged_totp}})

    reports = {
        "pg71": pg71,
        "pg72_marker": marker_report,
        "pg72_apply": key_report("apply", "copied_and_verified"),
        "pg72_verify": key_report("verify_only", "verified_match"),
        "pg73": _report("PG-7.3", "verify_only",
            reconciliation={"rate_limit_buckets": {"matches": True}}),
    }
    monkeypatch.setattr(
        "tools.database_migration.pg7_recovery.read_json",
        lambda path, label: reports[Path(path).name],
    )
    paths = {name: tmp_path / name for name in reports}

    with pytest.raises(RuntimeError, match="committed audit/rate-limit marker continuity"):
        validate_pg74_prerequisites(
            target_database="xaciona_pg42_test",
            pg71=paths["pg71"],
            pg72_marker=paths["pg72_marker"],
            pg72_key_apply=paths["pg72_apply"],
            pg72_key_verify=paths["pg72_verify"],
            pg73_verify=paths["pg73"],
        )
