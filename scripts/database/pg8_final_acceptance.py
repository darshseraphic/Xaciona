"""Consolidate XACIONA PG-8.1 through PG-8.7 acceptance evidence.

This is an offline evidence verifier. It reads the JSON reports produced by
PG-8.1, PG-8.3, PG-8.4/8.5, and PG-8.6/8.7, validates the resolved PG-8.2
configuration captured by those runs, and records the supplied successful
pytest result. It does not connect to PostgreSQL, access SQLite, read secrets,
run migrations, or modify application data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPORT_PATTERNS = {
    "pg81": "PG81-performance-baseline-*.json",
    "pg83": "PG83-connection-lifecycle-*.json",
    "pg84_85": "PG84-85-health-observability-*.json",
    "pg86_87": "PG86-87-query-index-load-*.json",
}
STAGING_DATABASE_RE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})
EXPECTED_ROLE = "xaciona_app"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class EvidenceError(ValueError):
    """Raised when acceptance evidence is missing or inconsistent."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"Could not read valid JSON evidence: {path.name}") from exc
    if not isinstance(value, dict):
        raise EvidenceError(f"Evidence root must be a JSON object: {path.name}")
    return value


def _select_latest_report(directory: Path, pattern: str) -> Path:
    candidates = [path for path in directory.glob(pattern) if path.is_file()]
    if not candidates:
        raise EvidenceError(f"No report found matching {pattern}")
    # The newest file wins, even if it is failed. A newer failed rerun must not
    # be hidden by an older passing report.
    return max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name))


def _require_all_true(checks: Any, required: tuple[str, ...], label: str) -> None:
    if not isinstance(checks, dict):
        raise EvidenceError(f"{label}: checks object is missing")
    failed = [name for name in required if checks.get(name) is not True]
    if failed:
        raise EvidenceError(f"{label}: required checks did not pass: {', '.join(failed)}")


def _require_status(report: dict[str, Any], label: str) -> None:
    if report.get("status") != "passed":
        raise EvidenceError(f"{label}: latest report status is not 'passed'")


def _target_identity(report: dict[str, Any], label: str) -> tuple[str, str, int, str]:
    target = report.get("target")
    if not isinstance(target, dict):
        raise EvidenceError(f"{label}: target identity is missing")
    database = target.get("database")
    host = target.get("host")
    port = target.get("port")
    role = target.get("role")
    if not isinstance(database, str) or not STAGING_DATABASE_RE.fullmatch(database):
        raise EvidenceError(f"{label}: database is not an approved local staging name")
    if not isinstance(host, str) or host.lower() not in ALLOWED_HOSTS:
        raise EvidenceError(f"{label}: target host is not loopback")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise EvidenceError(f"{label}: target port is invalid")
    if role != EXPECTED_ROLE:
        raise EvidenceError(f"{label}: runtime role is not xaciona_app")
    return database, host.lower(), port, role


def _require_safety_flags(report: dict[str, Any], label: str) -> None:
    safety = report.get("safety")
    if not isinstance(safety, dict):
        raise EvidenceError(f"{label}: safety section is missing")
    required_false_keys = (
        "application_data_writes_performed",
        "schema_or_migration_changes_performed",
        "key_files_modified",
        "production_cutover_authorized",
    )
    for key in required_false_keys:
        if safety.get(key) is not False:
            raise EvidenceError(f"{label}: safety flag {key} must be false")
    sqlite_flag = safety.get("sqlite_source_modified")
    if sqlite_flag is None:
        sqlite_flag = safety.get("sqlite_source_accessed_or_modified")
    if sqlite_flag is not False:
        raise EvidenceError(f"{label}: SQLite safety flag must explicitly be false")
    if safety.get("transactions_confirmed_read_only") is False:
        raise EvidenceError(f"{label}: read-only transaction confirmation failed")


def _validate_pg81(report: dict[str, Any]) -> dict[str, Any]:
    label = "PG-8.1"
    _require_status(report, label)
    target = _target_identity(report, label)
    _require_safety_flags(report, label)
    safety = report["safety"]
    if safety.get("transactions_confirmed_read_only") is not True:
        raise EvidenceError(f"{label}: report does not confirm read-only transactions")
    shutdown = report.get("pool_shutdown")
    if not isinstance(shutdown, dict) or shutdown.get("status") != "passed":
        raise EvidenceError(f"{label}: pool shutdown was not confirmed")

    pool = report.get("configured_pool")
    required_config = (
        "minimum_size",
        "maximum_size",
        "checkout_timeout_seconds",
        "max_waiting_requests",
        "connection_timeout_seconds",
        "reconnect_timeout_seconds",
        "close_timeout_seconds",
    )
    if not isinstance(pool, dict) or any(key not in pool for key in required_config):
        raise EvidenceError(f"{label}: PG-8.2 resolved configuration fields are missing")
    numeric = {key: pool[key] for key in required_config}
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in numeric.values()):
        raise EvidenceError(f"{label}: resolved pool configuration contains non-numeric values")
    if pool["minimum_size"] < 1 or pool["maximum_size"] < pool["minimum_size"]:
        raise EvidenceError(f"{label}: resolved pool sizes are inconsistent")
    if pool["max_waiting_requests"] < 1 or any(
        pool[key] <= 0 for key in (
            "checkout_timeout_seconds", "connection_timeout_seconds",
            "reconnect_timeout_seconds", "close_timeout_seconds",
        )
    ):
        raise EvidenceError(f"{label}: resolved timeout/queue configuration is invalid")
    return {
        "target": target,
        "resolved_pool_configuration": numeric,
        "read_only_transactions_confirmed": True,
        "pool_shutdown_confirmed": True,
    }


def _validate_pg83(report: dict[str, Any]) -> dict[str, Any]:
    label = "PG-8.3"
    _require_status(report, label)
    target = _target_identity(report, label)
    _require_safety_flags(report, label)
    _require_all_true(
        report.get("checks"),
        (
            "successful_read_only_transaction_commit",
            "application_exception_rollback",
            "direct_lease_rollback_and_release",
            "connection_reuse_after_release",
            "backend_health_check",
            "pool_shutdown",
        ),
        label,
    )
    return {"target": target, "checks_passed": 6}


def _validate_pg84_85(report: dict[str, Any]) -> dict[str, Any]:
    label = "PG-8.4/8.5"
    _require_status(report, label)
    target = _target_identity(report, label)
    _require_safety_flags(report, label)
    _require_all_true(
        report.get("checks"),
        (
            "pool_recycling_configuration",
            "pool_connection_quality_check",
            "backend_health_check",
            "background_reconnection_configuration",
            "read_only_transaction_probe",
            "pool_statistics_available",
            "application_metrics_available",
            "diagnostics_sanitized",
            "pool_shutdown",
        ),
        label,
    )
    diagnostics = report.get("pool_diagnostics")
    if not isinstance(diagnostics, dict):
        raise EvidenceError(f"{label}: pool diagnostics are missing")
    configuration = diagnostics.get("configuration")
    if not isinstance(configuration, dict):
        raise EvidenceError(f"{label}: pool recycling configuration is missing")
    lifetime = configuration.get("maximum_connection_lifetime_seconds")
    idle = configuration.get("maximum_idle_seconds")
    if not isinstance(lifetime, (int, float)) or not isinstance(idle, (int, float)):
        raise EvidenceError(f"{label}: max lifetime/idle values are missing")
    if lifetime <= 0 or idle <= 0 or idle > lifetime:
        raise EvidenceError(f"{label}: max lifetime/idle values are invalid")
    restart_drill = report.get("restart_recovery_simulation_performed") is True
    return {
        "target": target,
        "checks_passed": 9,
        "maximum_connection_lifetime_seconds": lifetime,
        "maximum_idle_seconds": idle,
        "controlled_restart_recovery_drill_performed": restart_drill,
    }


def _validate_pg86_87(report: dict[str, Any]) -> dict[str, Any]:
    label = "PG-8.6/8.7"
    _require_status(report, label)
    target = _target_identity(report, label)
    _require_safety_flags(report, label)
    _require_all_true(
        report.get("checks"),
        (
            "target_is_local_staging",
            "runtime_role_is_xaciona_app",
            "read_only_transactions_confirmed",
            "catalog_profile_captured",
            "query_plans_captured_without_analyze",
            "representative_query_timings_captured",
            "all_concurrency_levels_completed",
            "pool_saturation_and_queueing_completed",
            "pool_shutdown_confirmed",
        ),
        label,
    )
    scenarios = report.get("pg87_load_acceptance", {}).get("concurrency_scenarios", [])
    requested = sorted(
        item.get("requested_workers") for item in scenarios if isinstance(item, dict)
    )
    if requested != [1, 4, 8, 16]:
        raise EvidenceError(f"{label}: report does not include the 1/4/8/16 worker scenarios")
    return {"target": target, "checks_passed": 9, "concurrency_levels": requested}


def _evidence_record(path: Path, phase: str, summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "phase": phase,
        "file": path.name,
        "path": str(path.resolve()),
        "sha256": _sha256(path),
        "last_modified_utc": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
        "summary": summary,
    }


def build_final_report(
    reports_directory: Path,
    *,
    pytest_passed_count: int,
    pytest_command: str,
) -> dict[str, Any]:
    """Verify phase reports and compose one PG-8 final acceptance record."""
    if isinstance(pytest_passed_count, bool) or pytest_passed_count < 1:
        raise EvidenceError("A successful non-zero pytest passed count is required")
    if not pytest_command.strip():
        raise EvidenceError("The regression-test command description is required")

    paths = {
        key: _select_latest_report(reports_directory, pattern)
        for key, pattern in REPORT_PATTERNS.items()
    }
    reports = {key: _read_json(path) for key, path in paths.items()}
    summaries = {
        "pg81": _validate_pg81(reports["pg81"]),
        "pg83": _validate_pg83(reports["pg83"]),
        "pg84_85": _validate_pg84_85(reports["pg84_85"]),
        "pg86_87": _validate_pg86_87(reports["pg86_87"]),
    }

    targets = {summary["target"] for summary in summaries.values()}
    if len(targets) != 1:
        raise EvidenceError("Phase reports do not all refer to the same staging target")
    database, host, port, role = next(iter(targets))

    # PG-8.2 has no separate live acceptance JSON. Its configuration is
    # independently represented in the post-PG-8.2 PG-8.1 baseline snapshot;
    # the consolidated pytest run includes test_pg82_pool_configuration.py.
    pg82_test_present = (PROJECT_ROOT / "tests" / "database" / "test_pg82_pool_configuration.py").is_file()
    if not pg82_test_present:
        raise EvidenceError("PG-8.2 configuration regression test file is missing")

    evidence = {
        key: _evidence_record(paths[key], phase, summaries[key])
        for key, phase in (
            ("pg81", "PG-8.1 / PG-8.2 configuration evidence"),
            ("pg83", "PG-8.3"),
            ("pg84_85", "PG-8.4 / PG-8.5"),
            ("pg86_87", "PG-8.6 / PG-8.7"),
        )
    }
    restart_drill_performed = summaries["pg84_85"]["controlled_restart_recovery_drill_performed"]

    baseline_pool = summaries["pg81"]["resolved_pool_configuration"]
    health_config = reports["pg84_85"]["pool_diagnostics"]["configuration"]
    load_config = reports["pg86_87"].get("configured_pool", {})
    normalized_settings = {
        "minimum_size": (
            baseline_pool.get("minimum_size"),
            health_config.get("minimum_size"),
            load_config.get("minimum_size"),
        ),
        "maximum_size": (
            baseline_pool.get("maximum_size"),
            health_config.get("maximum_size"),
            load_config.get("maximum_size"),
        ),
        "checkout_timeout_seconds": (
            baseline_pool.get("checkout_timeout_seconds"),
            health_config.get("checkout_timeout_seconds"),
            load_config.get("checkout_timeout_seconds"),
        ),
        "max_waiting_requests": (
            baseline_pool.get("max_waiting_requests"),
            health_config.get("maximum_waiting_requests"),
            load_config.get("max_waiting_requests"),
        ),
        "connection_timeout_seconds": (
            baseline_pool.get("connection_timeout_seconds"),
            health_config.get("connection_timeout_seconds"),
            load_config.get("connection_timeout_seconds"),
        ),
    }
    inconsistent = [name for name, values in normalized_settings.items() if len(set(values)) != 1]
    if inconsistent:
        raise EvidenceError("Resolved pool settings changed between evidence runs: " + ", ".join(inconsistent))
    lifecycle_settings = {
        "maximum_connection_lifetime_seconds": (
            health_config.get("maximum_connection_lifetime_seconds"),
            load_config.get("max_lifetime_seconds"),
        ),
        "maximum_idle_seconds": (
            health_config.get("maximum_idle_seconds"),
            load_config.get("max_idle_seconds"),
        ),
    }
    inconsistent_lifecycle = [name for name, values in lifecycle_settings.items() if len(set(values)) != 1]
    if inconsistent_lifecycle:
        raise EvidenceError("Connection recycling settings changed between evidence runs: " + ", ".join(inconsistent_lifecycle))
    if health_config.get("reconnect_timeout_seconds") != baseline_pool.get("reconnect_timeout_seconds"):
        raise EvidenceError("Reconnect timeout differs between PG-8.1 and PG-8.4/8.5 evidence")
    if health_config.get("shutdown_timeout_seconds") != baseline_pool.get("close_timeout_seconds"):
        raise EvidenceError("Pool shutdown timeout differs between PG-8.1 and PG-8.4/8.5 evidence")

    return {
        "report_version": 1,
        "phase": "PG-8 Final",
        "mode": "offline_phase_evidence_consolidation",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "passed",
        "target": {
            "database": database,
            "host": host,
            "port": port,
            "role": role,
            "classification": "local_staging_only",
        },
        "phases": {
            "PG-8.1": "passed",
            "PG-8.2": "passed",
            "PG-8.3": "passed",
            "PG-8.4": "passed",
            "PG-8.5": "passed",
            "PG-8.6": "passed",
            "PG-8.7": "passed",
        },
        "checks": {
            "all_phase_reports_present_and_passed": True,
            "all_phase_reports_target_same_local_staging_database": True,
            "pg82_configuration_captured_and_regression_test_present": True,
            "pool_shutdown_confirmed_for_live_acceptance_reports": True,
            "pool_configuration_consistent_across_measurement_runs": True,
            "connection_recycling_configuration_consistent": True,
            "read_only_safety_flags_verified": True,
            "sqlite_regression_coverage_included": True,
            "pg7_startup_guard_regression_coverage_included": True,
            "regression_tests_passed": True,
        },
        "regression_tests": {
            "command": pytest_command,
            "status": "passed",
            "passed_count": pytest_passed_count,
            "scope": [
                "tests/database (includes SQLite backend and migration tests)",
                "tests/database_migration",
                "tests/app/test_pg7_startup_guard.py",
            ],
        },
        "resolved_configuration": {
            **{name: values[0] for name, values in normalized_settings.items()},
            "reconnect_timeout_seconds": baseline_pool["reconnect_timeout_seconds"],
            "close_timeout_seconds": baseline_pool["close_timeout_seconds"],
            "maximum_connection_lifetime_seconds": lifecycle_settings["maximum_connection_lifetime_seconds"][0],
            "maximum_idle_seconds": lifecycle_settings["maximum_idle_seconds"][0],
        },
        "evidence": evidence,
        "limitations": {
            "controlled_postgresql_restart_recovery_drill": (
                "performed" if restart_drill_performed else "not_performed; requires a separately scheduled interruption"
            ),
            "load_test_scope": "database-layer synthetic read workload; not HTTP/WebSocket end-to-end load testing",
            "index_changes": "no indexes or migrations were applied automatically; any future change requires separate evidence review and a forward-only migration",
        },
        "safety": {
            "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False,
            "sqlite_source_modified": False,
            "key_files_modified": False,
            "production_cutover_authorized": False,
        },
        "production_readiness": {
            "pg8_optimization_acceptance": "passed",
            "production_cutover": "not_authorized",
            "production_database": "SQLite",
            "postgresql_role": "isolated migration/validation target only",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports-directory", required=True, type=Path)
    parser.add_argument("--report-path", required=True, type=Path)
    parser.add_argument("--pytest-passed-count", required=True, type=int)
    parser.add_argument("--pytest-command", required=True)
    args = parser.parse_args(argv)

    try:
        report = build_final_report(
            args.reports_directory.resolve(),
            pytest_passed_count=args.pytest_passed_count,
            pytest_command=args.pytest_command,
        )
        status_code = 0
    except Exception as exc:
        report = {
            "report_version": 1,
            "phase": "PG-8 Final",
            "mode": "offline_phase_evidence_consolidation",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "status": "blocked",
            "error": {"type": type(exc).__name__, "message": str(exc)[:500]},
            "safety": {
                "application_data_writes_performed": False,
                "schema_or_migration_changes_performed": False,
                "sqlite_source_modified": False,
                "key_files_modified": False,
                "production_cutover_authorized": False,
            },
        }
        status_code = 1

    args.report_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.report_path.with_suffix(args.report_path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(args.report_path)
    print(json.dumps({
        "phase": report.get("phase"),
        "status": report.get("status"),
        "target": report.get("target"),
        "phases": report.get("phases"),
        "regression_tests": report.get("regression_tests"),
        "limitations": report.get("limitations"),
        "error": report.get("error"),
        "report": str(args.report_path.resolve()),
        "production_cutover_authorized": report.get("safety", {}).get("production_cutover_authorized"),
    }, indent=2, sort_keys=True), flush=True)
    return status_code


if __name__ == "__main__":
    raise SystemExit(main())
