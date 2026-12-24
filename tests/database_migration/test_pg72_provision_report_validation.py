from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.database_migration.pg7_key_provision import (
    PG72ProvisionError,
    _validate_reports,
)

TARGET_DB = "xaciona_pg42_test"
SOURCE_DB = Path("officechat.db")


def _valid_pg71() -> dict:
    return {
        "phase": "PG-7.1",
        "status": "ready_for_pg7_2_with_warnings",
        "writes_performed": False,
        "sqlite_source_modified": False,
        "postgresql_data_modified": False,
        "key_files_modified": False,
        "source": {
            "backend": "sqlite",
            "read_only": True,
            "database_file_name": SOURCE_DB.name,
            "integrity": {
                "integrity_check": "passed",
                "foreign_key_violations": 0,
            },
            "keys_and_integrity": {
                "audit_chain": {"status": "verified"},
                "key_marker_validation": {
                    "audit": "verified",
                    "rate_limit": "verified",
                },
                "totp_ciphertexts": {"status": "verified"},
            },
        },
        "target": {
            "database": TARGET_DB,
            "totp_user_material": {"matches_source": True},
        },
    }


def _valid_pg72_apply() -> dict:
    return {
        "phase": "PG-7.2",
        "mode": "apply",
        "status": "passed",
        "data_transaction_committed": True,
        "sqlite_source_modified": False,
        "key_files_modified": False,
        "key_files_copied": False,
        "audit_chain_initialized": False,
        "production_cutover_authorized": False,
        "source_markers": {
            "audit_key_check": "verified_against_original_audit_key",
            "rate_limit_key_check": "verified_against_original_rate_limit_key",
            "bootstrap_completed": "read_and_preserved",
            "source_server_settings_other_keys_modified": False,
        },
        "target": {
            "database": TARGET_DB,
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
            "totp_user_material": {"matches_source": True},
        },
    }


def _write_report(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _validate(tmp_path: Path, pg71: dict | None = None, pg72: dict | None = None) -> None:
    pg71_path = _write_report(tmp_path / "pg71.json", pg71 or _valid_pg71())
    pg72_path = _write_report(tmp_path / "pg72-apply.json", pg72 or _valid_pg72_apply())
    _validate_reports(pg71_path, pg72_path, TARGET_DB, SOURCE_DB)


def test_accepts_actual_pg72_marker_apply_report_contract(tmp_path: Path) -> None:
    # Regression: _validate_reports previously loaded the Apply report into
    # `apply` but then referenced the undefined name `pg72_apply`.
    _validate(tmp_path)


def test_rejects_pg71_for_a_different_postgresql_target(tmp_path: Path) -> None:
    pg71 = _valid_pg71()
    pg71["target"]["database"] = "xaciona_pg42_other"
    with pytest.raises(PG72ProvisionError, match="different PostgreSQL staging target"):
        _validate(tmp_path, pg71=pg71)


def test_rejects_pg71_without_verified_source_audit_chain(tmp_path: Path) -> None:
    pg71 = _valid_pg71()
    pg71["source"]["keys_and_integrity"]["audit_chain"]["status"] = "failed"
    with pytest.raises(PG72ProvisionError, match="source audit chain was verified"):
        _validate(tmp_path, pg71=pg71)


def test_rejects_pg71_with_sqlite_foreign_key_violations(tmp_path: Path) -> None:
    pg71 = _valid_pg71()
    pg71["source"]["integrity"]["foreign_key_violations"] = 1
    with pytest.raises(PG72ProvisionError, match="SQLite integrity and foreign-key"):
        _validate(tmp_path, pg71=pg71)


def test_rejects_pg72_apply_for_a_different_database(tmp_path: Path) -> None:
    pg72 = _valid_pg72_apply()
    pg72["target"]["database"] = "xaciona_pg42_other"
    with pytest.raises(PG72ProvisionError, match="not accepted for this target"):
        _validate(tmp_path, pg72=pg72)


def test_rejects_pg72_marker_mismatch(tmp_path: Path) -> None:
    pg72 = _valid_pg72_apply()
    pg72["target"]["marker_results"]["audit_key_check"] = "missing_or_mismatch"
    with pytest.raises(PG72ProvisionError, match="does not prove key-marker continuity"):
        _validate(tmp_path, pg72=pg72)


def test_rejects_pg72_if_audit_chain_was_initialized_early(tmp_path: Path) -> None:
    pg72 = _valid_pg72_apply()
    pg72["target"]["audit_chain_rows"]["security_audit_events"] = 1
    with pytest.raises(PG72ProvisionError, match="audit chain must remain empty"):
        _validate(tmp_path, pg72=pg72)


def test_rejects_pg72_if_keys_were_copied_during_marker_bootstrap(tmp_path: Path) -> None:
    pg72 = _valid_pg72_apply()
    pg72["key_files_copied"] = True
    with pytest.raises(PG72ProvisionError, match="safety contract"):
        _validate(tmp_path, pg72=pg72)


def test_rejects_malformed_report_root(tmp_path: Path) -> None:
    pg71_path = tmp_path / "pg71.json"
    pg71_path.write_text("[]", encoding="utf-8")
    pg72_path = _write_report(tmp_path / "pg72-apply.json", _valid_pg72_apply())
    with pytest.raises(PG72ProvisionError, match="not a JSON object"):
        _validate_reports(pg71_path, pg72_path, TARGET_DB, SOURCE_DB)
