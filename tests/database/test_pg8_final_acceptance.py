from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.database.pg8_final_acceptance import (
    EvidenceError,
    build_final_report,
)

TARGET = {
    "database": "xaciona_pg42_test",
    "host": "127.0.0.1",
    "port": 5432,
    "role": "xaciona_app",
}
BASE_POOL = {
    "minimum_size": 2,
    "maximum_size": 10,
    "checkout_timeout_seconds": 10.0,
    "max_waiting_requests": 20,
    "connection_timeout_seconds": 10,
    "reconnect_timeout_seconds": 30.0,
    "close_timeout_seconds": 5.0,
}
HEALTH_CONFIG = {
    "minimum_size": 2,
    "maximum_size": 10,
    "checkout_timeout_seconds": 10.0,
    "maximum_waiting_requests": 20,
    "connection_timeout_seconds": 10,
    "reconnect_timeout_seconds": 30.0,
    "shutdown_timeout_seconds": 5.0,
    "maximum_connection_lifetime_seconds": 3600.0,
    "maximum_idle_seconds": 600.0,
    "checkout_connection_check_enabled": True,
    "background_reconnection_enabled": True,
}
LOAD_CONFIG = {
    "minimum_size": 2,
    "maximum_size": 10,
    "checkout_timeout_seconds": 10.0,
    "max_waiting_requests": 20,
    "connection_timeout_seconds": 10,
    "max_lifetime_seconds": 3600.0,
    "max_idle_seconds": 600.0,
}
SAFETY = {
    "application_data_writes_performed": False,
    "schema_or_migration_changes_performed": False,
    "sqlite_source_modified": False,
    "sqlite_source_accessed_or_modified": False,
    "key_files_modified": False,
    "production_cutover_authorized": False,
}


def _write(directory: Path, filename: str, content: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_text(json.dumps(content), encoding="utf-8")


def _make_valid_evidence(directory: Path) -> None:
    _write(directory, "PG81-performance-baseline-20261225-000248.json", {
        "phase": "PG-8.1", "status": "passed", "target": TARGET,
        "configured_pool": BASE_POOL,
        "safety": {**SAFETY, "transactions_confirmed_read_only": True},
        "pool_shutdown": {"status": "passed"},
    })
    _write(directory, "PG83-connection-lifecycle-20261225-002819.json", {
        "phase": "PG-8.3", "status": "passed", "target": TARGET,
        "checks": {
            "successful_read_only_transaction_commit": True,
            "application_exception_rollback": True,
            "direct_lease_rollback_and_release": True,
            "connection_reuse_after_release": True,
            "backend_health_check": True,
            "pool_shutdown": True,
        },
        "safety": {**SAFETY, "transactions_confirmed_read_only": True},
    })
    _write(directory, "PG84-85-health-observability-20261225-004202.json", {
        "phases": ["PG-8.4", "PG-8.5"], "status": "passed", "target": TARGET,
        "checks": {
            "pool_recycling_configuration": True,
            "pool_connection_quality_check": True,
            "backend_health_check": True,
            "background_reconnection_configuration": True,
            "read_only_transaction_probe": True,
            "pool_statistics_available": True,
            "application_metrics_available": True,
            "diagnostics_sanitized": True,
            "pool_shutdown": True,
        },
        "pool_diagnostics": {"configuration": HEALTH_CONFIG},
        "restart_recovery_simulation_performed": False,
        "safety": {**SAFETY, "transactions_confirmed_read_only": True},
    })
    _write(directory, "PG86-87-query-index-load-20261225-005408.json", {
        "phases": ["PG-8.6", "PG-8.7"], "status": "passed", "target": TARGET,
        "checks": {
            "target_is_local_staging": True,
            "runtime_role_is_xaciona_app": True,
            "read_only_transactions_confirmed": True,
            "catalog_profile_captured": True,
            "query_plans_captured_without_analyze": True,
            "representative_query_timings_captured": True,
            "all_concurrency_levels_completed": True,
            "pool_saturation_and_queueing_completed": True,
            "pool_shutdown_confirmed": True,
        },
        "configured_pool": LOAD_CONFIG,
        "pg87_load_acceptance": {"concurrency_scenarios": [
            {"requested_workers": 1}, {"requested_workers": 4},
            {"requested_workers": 8}, {"requested_workers": 16},
        ]},
        "safety": SAFETY,
    })


def test_builds_passed_final_report_from_consistent_evidence(tmp_path):
    _make_valid_evidence(tmp_path)

    report = build_final_report(
        tmp_path,
        pytest_passed_count=452,
        pytest_command="pytest -q tests/database tests/database_migration tests/app/test_pg7_startup_guard.py",
    )

    assert report["status"] == "passed"
    assert all(value == "passed" for value in report["phases"].values())
    assert report["target"]["database"] == "xaciona_pg42_test"
    assert report["regression_tests"]["passed_count"] == 452
    assert report["resolved_configuration"]["maximum_size"] == 10
    assert report["safety"]["production_cutover_authorized"] is False
    assert report["limitations"]["controlled_postgresql_restart_recovery_drill"].startswith("not_performed")
    assert all("sha256" in evidence for evidence in report["evidence"].values())


def test_rejects_missing_phase_report(tmp_path):
    _make_valid_evidence(tmp_path)
    (tmp_path / "PG83-connection-lifecycle-20261225-002819.json").unlink()

    with pytest.raises(EvidenceError, match="No report found"):
        build_final_report(tmp_path, pytest_passed_count=1, pytest_command="pytest")


def test_newer_failed_report_is_not_hidden_by_older_pass(tmp_path):
    _make_valid_evidence(tmp_path)
    _write(tmp_path, "PG83-connection-lifecycle-99999999-999999.json", {
        "status": "failed", "target": TARGET,
    })
    # Ensure the failed report is unambiguously the newest candidate.
    newest = tmp_path / "PG83-connection-lifecycle-99999999-999999.json"
    os.utime(newest, (2_000_000_000, 2_000_000_000))

    with pytest.raises(EvidenceError, match="status is not 'passed'"):
        build_final_report(tmp_path, pytest_passed_count=1, pytest_command="pytest")


def test_rejects_reports_for_different_databases(tmp_path):
    _make_valid_evidence(tmp_path)
    path = tmp_path / "PG86-87-query-index-load-20261225-005408.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["target"]["database"] = "xaciona_pg43_test"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(EvidenceError, match="same staging target"):
        build_final_report(tmp_path, pytest_passed_count=1, pytest_command="pytest")


def test_rejects_inconsistent_pool_configuration(tmp_path):
    _make_valid_evidence(tmp_path)
    path = tmp_path / "PG86-87-query-index-load-20261225-005408.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["configured_pool"]["maximum_size"] = 12
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(EvidenceError, match="Resolved pool settings changed"):
        build_final_report(tmp_path, pytest_passed_count=1, pytest_command="pytest")


def test_rejects_unsafe_report(tmp_path):
    _make_valid_evidence(tmp_path)
    path = tmp_path / "PG81-performance-baseline-20261225-000248.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["safety"]["sqlite_source_modified"] = True
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(EvidenceError, match="SQLite safety flag"):
        build_final_report(tmp_path, pytest_passed_count=1, pytest_command="pytest")


def test_rejects_zero_regression_test_count(tmp_path):
    _make_valid_evidence(tmp_path)

    with pytest.raises(EvidenceError, match="non-zero pytest passed count"):
        build_final_report(tmp_path, pytest_passed_count=0, pytest_command="pytest")
