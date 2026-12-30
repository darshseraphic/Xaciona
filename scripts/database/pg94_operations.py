"""Offline policy validation and evidence consolidation for PG-9.4.2–PG-9.4.6.

This module never connects to PostgreSQL, reads credential stores, changes a
service, sends notifications, or mutates application data. It validates an
operator-maintained JSON policy against a previously generated PG-9.4.1
inventory and produces a sanitized acceptance-readiness report.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PHASES = ("PG-9.4.1", "PG-9.4.2", "PG-9.4.3", "PG-9.4.4", "PG-9.4.5", "PG-9.4.6")
REQUIRED_INVENTORY_CHECKS = frozenset({
    "pool_connection_quality", "backend_health", "role_separation", "target_identity",
    "credential_store_decryption", "windows_service_running", "pool_open_and_configured",
    "connection_budget_fits", "pg93_recovery_evidence", "storage_capacity_measured",
    "read_only_probe", "tls_state_observed", "windows_service_state_observed",
    "service_start_mode_observed", "service_account_identity_classified", "pool_stats_available",
})
REQUIRED_THRESHOLDS = {
    "connection_utilization_percent": ("high", 0, 100),
    "postgresql_data_free_percent": ("low", 0, 100),
    "durable_storage_free_percent": ("low", 0, 100),
    "backup_workspace_free_percent": ("low", 0, 100),
    "pool_utilization_percent": ("high", 0, 100),
    "pool_waiting_requests": ("high", 0, 100000),
    "idle_in_transaction_connections": ("high", 0, 100000),
    "oldest_open_transaction_seconds": ("high", 0, 31536000),
    "oldest_active_query_seconds": ("high", 0, 31536000),
    "ungranted_lock_waits": ("high", 0, 100000),
    "deadlocks_since_stats_reset": ("high", 0, 1000000),
    "connection_headroom_connections": ("low", 0, 100000),
    "application_query_max_duration_ms": ("high", 0, 315360000),
    "pool_checkout_failures": ("high", 0, 100000000),
    "pool_reconnect_failure_events": ("high", 0, 100000000),
}
REQUIRED_RUNBOOKS = (
    "service_startup",
    "service_shutdown",
    "pool_exhaustion",
    "database_unavailable",
    "credential_unavailable",
)
REQUIRED_DRILLS = (
    "alert_route_test",
    "connection_budget_overcommit_simulation",
    "pool_exhaustion_tabletop",
    "service_startup_shutdown_tabletop",
    "credential_recovery_tabletop",
    "tls_certificate_expiry_tabletop",
    "backup_restore_recovery_review",
    "audit_and_durable_file_integrity_review",
)
SENSITIVE_KEY_PARTS = (
    "password", "passwd", "secret", "private_key", "privatekey",
    "dpapi_blob", "credential_plaintext", "connection_string", "dsn",
    "access_token", "refresh_token", "webhook_url", "api_key",
)


class PG94OperationsError(RuntimeError):
    """Raised when a policy or evidence input cannot safely be processed."""


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PG94OperationsError(f"Cannot read valid JSON input: {path.name}") from exc
    if not isinstance(value, dict):
        raise PG94OperationsError(f"JSON input must contain an object: {path.name}")
    return value


def _contains_sensitive_key(value: Any, prefix: str = "") -> str | None:
    if isinstance(value, dict):
        for key, child in value.items():
            name = str(key).lower()
            # The verifier intentionally reports whether the secrets directory
            # exists and has a restricted ACL.  Its name is metadata, not secret
            # material, so allow this one explicit field while still rejecting
            # secret-bearing values/field names elsewhere in the report.
            safe_verifier_metadata = {
                "secrets_directory", "postgres_passwords_changed", "secret_material_reported",
            }
            if name not in safe_verifier_metadata and any(part in name for part in SENSITIVE_KEY_PARTS):
                return f"{prefix}{key}"
            found = _contains_sensitive_key(child, f"{prefix}{key}.")
            if found:
                return found
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found = _contains_sensitive_key(child, f"{prefix}[{index}].")
            if found:
                return found
    return None


def _text(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    normalized = value.strip().upper()
    return normalized not in {"REQUIRED", "TODO", "TBD", "CHANGEME", "PENDING"} and not normalized.endswith("_REQUIRED")


def _positive_int(value: Any, *, allow_zero: bool = False) -> bool:
    return (
        isinstance(value, int) and not isinstance(value, bool)
        and (value >= 0 if allow_zero else value > 0)
    )


def _utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _approval(section: Any, label: str, issues: list[str]) -> None:
    approval = section.get("approval") if isinstance(section, dict) else None
    if not isinstance(approval, dict):
        issues.append(f"{label}: approval record is missing")
        return
    if not _text(approval.get("owner")):
        issues.append(f"{label}: accountable owner is not assigned")
    if approval.get("approved") is not True:
        issues.append(f"{label}: operator approval is pending")
    if _utc_datetime(approval.get("approved_at_utc")) is None:
        issues.append(f"{label}: approval timestamp must be timezone-aware ISO-8601")


def _evidence_record(value: Any, label: str, issues: list[str], *, allow_not_applicable: bool = False) -> None:
    if not isinstance(value, dict):
        issues.append(f"{label}: evidence record is missing")
        return
    status = value.get("status")
    accepted = {"passed"}
    if allow_not_applicable:
        accepted.add("not_applicable")
    if status not in accepted:
        issues.append(f"{label}: evidence status must be one of {', '.join(sorted(accepted))}")
    if _utc_datetime(value.get("performed_at_utc")) is None:
        issues.append(f"{label}: performed_at_utc must be timezone-aware ISO-8601")
    if not _text(value.get("evidence_ref")):
        issues.append(f"{label}: evidence_ref is missing")
    if status == "not_applicable" and not _text(value.get("justification")):
        issues.append(f"{label}: not-applicable evidence needs a justification")


def _validate_inventory(inventory: dict[str, Any], expected_database: str) -> dict[str, Any]:
    issues: list[str] = []
    checks = inventory.get("checks")
    safety = inventory.get("safety")
    target = inventory.get("target")
    if inventory.get("phase") != "PG-9.4.1":
        issues.append("PG-9.4.1 inventory report has the wrong phase")
    if inventory.get("status") != "inventory_complete":
        issues.append("PG-9.4.1 inventory status is not inventory_complete")
    if not isinstance(target, dict) or target.get("database") != expected_database:
        issues.append("PG-9.4.1 inventory database does not match policy target")
    elif target.get("host_class") != "loopback" or target.get("role") != "xaciona_app":
        issues.append("PG-9.4.1 inventory must identify loopback staging with xaciona_app")
    if not isinstance(checks, dict):
        issues.append("PG-9.4.1 technical checks are missing")
    else:
        missing_checks = sorted(REQUIRED_INVENTORY_CHECKS.difference(checks))
        failed_checks = sorted(key for key, value in checks.items() if value is not True)
        if missing_checks:
            issues.append("PG-9.4.1 required technical checks are missing: " + ", ".join(missing_checks))
        if failed_checks:
            issues.append("PG-9.4.1 technical checks failed: " + ", ".join(failed_checks))
    if not isinstance(safety, dict):
        issues.append("PG-9.4.1 safety attestation is missing")
    else:
        for key in (
            "application_data_writes_performed", "credentials_rotated",
            "production_cutover_authorized", "schema_or_migration_changes_performed",
            "service_restart_performed", "source_key_files_modified", "sqlite_source_modified",
        ):
            if safety.get(key) is not False:
                issues.append(f"PG-9.4.1 safety flag must be false: {key}")
        if safety.get("transactions_confirmed_read_only") is not True:
            issues.append("PG-9.4.1 did not confirm read-only transactions")
    pg93 = inventory.get("pg93_recovery_evidence")
    if not isinstance(pg93, dict) or pg93.get("passed") is not True:
        issues.append("PG-9.3 recovery evidence was not accepted by PG-9.4.1")
    database = inventory.get("database") if isinstance(inventory.get("database"), dict) else {}
    server = database.get("server") if isinstance(database.get("server"), dict) else {}
    if server.get("database") != expected_database or server.get("role") != "xaciona_app":
        issues.append("PG-9.4.1 PostgreSQL server identity/role does not match the staging target")
    return {"passed": not issues, "issues": issues}


def _inventory_metrics(inventory: dict[str, Any]) -> dict[str, float]:
    database = inventory.get("database") if isinstance(inventory.get("database"), dict) else {}
    activity = database.get("activity") if isinstance(database.get("activity"), dict) else {}
    locks = database.get("lock_waits") if isinstance(database.get("lock_waits"), dict) else {}
    counters = database.get("database_counters") if isinstance(database.get("database_counters"), dict) else {}
    server = database.get("server") if isinstance(database.get("server"), dict) else {}
    pool = inventory.get("pool") if isinstance(inventory.get("pool"), dict) else {}
    pool_stats = pool.get("pool_stats") if isinstance(pool.get("pool_stats"), dict) else {}
    pool_config = pool.get("configuration") if isinstance(pool.get("configuration"), dict) else {}
    app_metrics = pool.get("application_metrics") if isinstance(pool.get("application_metrics"), dict) else {}
    query_metrics = app_metrics.get("queries") if isinstance(app_metrics.get("queries"), dict) else {}
    checkout_metrics = app_metrics.get("checkouts") if isinstance(app_metrics.get("checkouts"), dict) else {}
    pool_max = pool_stats.get("pool_max") or pool_config.get("maximum_size")
    pool_size = pool_stats.get("pool_size")
    pool_available = pool_stats.get("pool_available")
    budget = inventory.get("connection_budget") if isinstance(inventory.get("connection_budget"), dict) else {}
    values: dict[str, float] = {}
    max_connections = server.get("max_connections")
    cluster_connections = activity.get("cluster_client_connections")
    if (isinstance(max_connections, (int, float)) and not isinstance(max_connections, bool)
            and max_connections > 0 and isinstance(cluster_connections, (int, float))
            and not isinstance(cluster_connections, bool)):
        values["connection_utilization_percent"] = min(100.0, max(0.0, float(cluster_connections) / float(max_connections) * 100.0))
    if inventory.get("storage_volumes") is not None and not isinstance(inventory.get("storage_volumes"), list):
        # Invalid shape is treated as unavailable by the required-metric check below.
        pass
    for item in inventory.get("storage_volumes", []) if isinstance(inventory.get("storage_volumes"), list) else []:
        if isinstance(item, dict) and item.get("available") is True and item.get("label") in {
            "postgresql_data", "xaciona_data_and_durable_files", "backup_workspace"
        } and isinstance(item.get("free_percent"), (int, float)) and not isinstance(item.get("free_percent"), bool):
            key = {
                "postgresql_data": "postgresql_data_free_percent",
                "xaciona_data_and_durable_files": "durable_storage_free_percent",
                "backup_workspace": "backup_workspace_free_percent",
            }[item["label"]]
            values[key] = float(item["free_percent"])
    if (isinstance(pool_max, (int, float)) and pool_max > 0
            and isinstance(pool_size, (int, float)) and isinstance(pool_available, (int, float))):
        in_use = max(0.0, float(pool_size) - float(pool_available))
        values["pool_utilization_percent"] = min(100.0, in_use / float(pool_max) * 100.0)
    if isinstance(pool_stats.get("requests_waiting"), (int, float)) and not isinstance(pool_stats.get("requests_waiting"), bool):
        values["pool_waiting_requests"] = float(pool_stats["requests_waiting"])
    mapping = {
        "idle_in_transaction_connections": activity.get("idle_in_transaction_connections"),
        "oldest_open_transaction_seconds": activity.get("oldest_open_transaction_seconds"),
        "oldest_active_query_seconds": activity.get("oldest_active_query_seconds"),
        "ungranted_lock_waits": locks.get("ungranted_locks_in_current_database"),
        "deadlocks_since_stats_reset": counters.get("deadlocks_since_stats_reset"),
        "connection_headroom_connections": budget.get("headroom_after_reserved_slots_and_pool_budget"),
    }
    for key, value in mapping.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            values[key] = float(value)
    for key, value in (
        ("application_query_max_duration_ms", query_metrics.get("duration_ms_max")),
        ("pool_checkout_failures", checkout_metrics.get("failures")),
        ("pool_reconnect_failure_events", pool.get("reconnect_failure_events")),
    ):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            values[key] = float(value)
    return values


def evaluate_monitoring(inventory: dict[str, Any], section: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    _approval(section, "PG-9.4.2", issues)
    thresholds = section.get("thresholds")
    if not isinstance(thresholds, dict):
        thresholds = {}
        issues.append("PG-9.4.2: thresholds object is missing")
    for name, (direction, minimum, maximum) in REQUIRED_THRESHOLDS.items():
        item = thresholds.get(name)
        if not isinstance(item, dict):
            issues.append(f"PG-9.4.2: threshold is missing: {name}")
            continue
        warning, critical = item.get("warning"), item.get("critical")
        valid = all(isinstance(v, (int, float)) and not isinstance(v, bool) and minimum <= v <= maximum
                    for v in (warning, critical))
        if not valid:
            issues.append(f"PG-9.4.2: invalid warning/critical values for {name}")
            continue
        if direction == "low" and warning <= critical:
            issues.append(f"PG-9.4.2: {name} warning must be greater than critical")
        if direction == "high" and warning >= critical:
            issues.append(f"PG-9.4.2: {name} warning must be lower than critical")
    routes = section.get("alert_routes")
    severities = set()
    if not isinstance(routes, list):
        routes = []
    for route in routes:
        if not isinstance(route, dict):
            continue
        severity = route.get("severity")
        if severity in {"warning", "critical"} and route.get("enabled") is True and _text(route.get("recipient_ref")) and route.get("channel") in {"email", "pager", "teams", "ticket", "log"}:
            severities.add(severity)
    for severity in ("warning", "critical"):
        if severity not in severities:
            issues.append(f"PG-9.4.2: no enabled {severity} alert route with a recipient reference")
    escalation = section.get("escalation")
    if not isinstance(escalation, list) or len(escalation) < 2:
        issues.append("PG-9.4.2: at least two escalation levels are required")
    else:
        times = []
        for entry in escalation:
            if not isinstance(entry, dict) or not _positive_int(entry.get("after_minutes"), allow_zero=True) or not _text(entry.get("owner_ref")):
                issues.append("PG-9.4.2: each escalation level needs after_minutes and owner_ref")
                break
            times.append(entry["after_minutes"])
        if times and times != sorted(set(times)):
            issues.append("PG-9.4.2: escalation intervals must be strictly increasing")
    _evidence_record(section.get("delivery_check"), "PG-9.4.2 alert delivery test", issues)
    if not _text(section.get("runtime_metrics_source")):
        issues.append("PG-9.4.2: live application runtime metrics source is not identified")
    _evidence_record(section.get("runtime_telemetry_evidence"), "PG-9.4.2 live runtime telemetry evidence", issues)

    observed = _inventory_metrics(inventory)
    for name in REQUIRED_THRESHOLDS:
        if name not in observed:
            issues.append(f"PG-9.4.2: required snapshot metric is unavailable: {name}")
    alert_results = []
    for name, item in thresholds.items():
        if name not in observed or not isinstance(item, dict):
            continue
        direction = REQUIRED_THRESHOLDS.get(name, ("high",))[0]
        value = observed[name]
        warning, critical = item.get("warning"), item.get("critical")
        severity = "normal"
        if (isinstance(warning, (int, float)) and not isinstance(warning, bool)
                and isinstance(critical, (int, float)) and not isinstance(critical, bool)):
            if (value <= critical if direction == "low" else value >= critical):
                severity = "critical"
            elif (value <= warning if direction == "low" else value >= warning):
                severity = "warning"
        alert_results.append({"metric": name, "value": round(value, 3), "severity": severity})
        if severity != "normal":
            issues.append(f"PG-9.4.2: observed {severity} threshold finding for {name}; resolve it and collect a fresh inventory")
    return {"passed": not issues, "issues": issues, "observed_metrics": alert_results,
            "dispatch_performed": False, "delivery_test_recorded": section.get("delivery_check", {}).get("status") == "passed" if isinstance(section.get("delivery_check"), dict) else False}


def _validate_credential_verifier_report(report: dict[str, Any] | None) -> dict[str, Any]:
    issues: list[str] = []
    if not isinstance(report, dict):
        return {"passed": False, "issues": ["PG-9.4.3: read-only Windows credential verifier report is missing"]}
    if report.get("phase") != "PG-9.4.3" or report.get("mode") != "read_only_credential_store_verification":
        issues.append("PG-9.4.3: credential verifier report has the wrong phase or mode")
    if report.get("status") != "credential_store_verified":
        issues.append("PG-9.4.3: Windows credential store verifier did not report credential_store_verified")
    if report.get("expected_windows_identity_supplied") is not True or report.get("expected_windows_identity_matches") is not True:
        issues.append("PG-9.4.3: verifier did not prove the expected Windows identity matches the current DPAPI identity")
    directory = report.get("secrets_directory") if isinstance(report.get("secrets_directory"), dict) else {}
    for key in ("present", "regular_directory", "acl_restricted_to_current_user_and_system"):
        if directory.get(key) is not True:
            issues.append(f"PG-9.4.3: credential secrets directory check failed: {key}")
    credentials = report.get("credentials")
    by_role = {
        item.get("role"): item for item in credentials if isinstance(item, dict)
    } if isinstance(credentials, list) else {}
    app_credential = by_role.get("xaciona_app")
    if not isinstance(app_credential, dict):
        issues.append("PG-9.4.3: the xaciona_app protected credential evidence is missing")
    else:
        if app_credential.get("status") != "verified" or app_credential.get("file_present") is not True:
            issues.append("PG-9.4.3: the xaciona_app protected credential is not verified for the application runtime identity")
        for key in ("regular_file", "acl_restricted_to_current_user_and_system", "current_user_dpapi_decryption_verified"):
            if app_credential.get(key) is not True:
                issues.append(f"PG-9.4.3: xaciona_app credential verifier check failed: {key}")
    # Elevated credentials must not be available to the normal application
    # runtime identity. Their DPAPI stores belong to separately controlled
    # migration/administration identities and are verified in those contexts.
    for role in ("xaciona_migrator", "postgres"):
        item = by_role.get(role)
        if (not isinstance(item, dict) or item.get("status") != "not_present_in_runtime_profile"
                or item.get("file_present") is not False):
            issues.append(f"PG-9.4.3: privileged {role} credential must not be present in the application runtime profile")
    safety = report.get("safety") if isinstance(report.get("safety"), dict) else {}
    for key in (
        "postgres_passwords_changed", "credentials_created_or_rotated", "credentials_revoked",
        "postgresql_roles_or_grants_changed", "secret_material_reported", "source_keys_read_or_modified",
        "database_accessed", "sqlite_source_accessed", "production_cutover_authorized",
        "privileged_credentials_exposed_to_application_runtime",
    ):
        if safety.get(key) is not False:
            issues.append(f"PG-9.4.3: credential verifier safety attestation must be false: {key}")
    return {
        "passed": not issues,
        "issues": issues,
        "current_windows_identity": report.get("current_windows_identity") if isinstance(report.get("current_windows_identity"), str) else None,
    }


def _validate_privileged_role_credential_report(report: dict[str, Any] | None, role: str) -> dict[str, Any]:
    issues: list[str] = []
    label = f"PG-9.4.3 {role} Windows identity"
    if not isinstance(report, dict):
        return {"passed": False, "issues": [f"{label}: role credential verifier report is missing"], "current_windows_identity": None}
    if report.get("phase") != "PG-9.4.3" or report.get("mode") != "read_only_privileged_credential_store_verification":
        issues.append(f"{label}: report phase or verification mode is invalid")
    if report.get("role") != role or report.get("status") != "role_credential_store_verified":
        issues.append(f"{label}: expected role credential was not verified")
    if report.get("expected_windows_identity_supplied") is not True or report.get("expected_windows_identity_matches") is not True:
        issues.append(f"{label}: expected Windows identity does not match the current DPAPI identity")
    identity = report.get("current_windows_identity")
    if not isinstance(identity, str) or not identity.strip():
        issues.append(f"{label}: current Windows identity is missing")
        identity = None
    directory = report.get("secrets_directory") if isinstance(report.get("secrets_directory"), dict) else {}
    for key in ("present", "regular_directory", "acl_restricted_to_current_user_and_system"):
        if directory.get(key) is not True:
            issues.append(f"{label}: secrets directory check failed: {key}")
    credential = report.get("credential") if isinstance(report.get("credential"), dict) else {}
    for key in ("file_present", "regular_file", "acl_restricted_to_current_user_and_system", "current_user_dpapi_decryption_verified"):
        if credential.get(key) is not True:
            issues.append(f"{label}: protected credential check failed: {key}")
    expected_file = {
        "xaciona_migrator": "postgresql-xaciona-migrator.dpapi",
        "postgres": "postgresql-superuser-bootstrap.dpapi",
    }[role]
    if credential.get("role") != role or credential.get("file_name") != expected_file or credential.get("status") != "verified":
        issues.append(f"{label}: verifier evidence is not for the expected role/file")
    if report.get("other_credential_roles_absent") is not True:
        issues.append(f"{label}: another PostgreSQL credential is present in this Windows profile")
    other_presence = report.get("other_role_presence")
    expected_other_roles = {"xaciona_app", "xaciona_migrator", "postgres"} - {role}
    if not isinstance(other_presence, list):
        issues.append(f"{label}: verifier did not enumerate the other PostgreSQL role credential files")
    else:
        observed_other = {
            item.get("role"): item.get("file_present")
            for item in other_presence if isinstance(item, dict)
        }
        if set(observed_other) != expected_other_roles or any(observed_other.get(name) is not False for name in expected_other_roles):
            issues.append(f"{label}: one or more other role credential files are present or not accounted for")
    safety = report.get("safety") if isinstance(report.get("safety"), dict) else {}
    for key in (
        "postgres_passwords_changed", "credentials_created_or_rotated", "credentials_revoked",
        "postgresql_roles_or_grants_changed", "secret_material_reported", "source_keys_read_or_modified",
        "database_accessed", "sqlite_source_accessed", "production_cutover_authorized",
    ):
        if safety.get(key) is not False:
            issues.append(f"{label}: verifier safety attestation must be false: {key}")
    return {"passed": not issues, "issues": issues, "current_windows_identity": identity}


def _validate_privileged_credential_reports(
    reports: dict[str, Any] | None,
    app_identity: str | None,
    migration_identity: str | None,
    admin_identity: str | None,
) -> dict[str, Any]:
    issues: list[str] = []
    if not isinstance(reports, dict):
        reports = {}
    validated: dict[str, dict[str, Any]] = {}
    for role in ("xaciona_migrator", "postgres"):
        result = _validate_privileged_role_credential_report(reports.get(role), role)
        validated[role] = result
        issues.extend(result["issues"])
    expected = {
        "xaciona_migrator": migration_identity,
        "postgres": admin_identity,
    }
    identities: dict[str, str] = {}
    for role, result in validated.items():
        configured_identity = expected[role]
        actual_identity = result.get("current_windows_identity")
        if not _text(configured_identity):
            issues.append(f"PG-9.4.3: approved {role} Windows identity is not documented")
        elif isinstance(actual_identity, str) and actual_identity.casefold() != configured_identity.strip().casefold():
            issues.append(f"PG-9.4.3: {role} verifier identity does not match the approved identity register")
        if isinstance(actual_identity, str):
            identities[role] = actual_identity.casefold()
    if not isinstance(app_identity, str) or not app_identity.strip():
        issues.append("PG-9.4.3: application runtime Windows identity is missing from its verifier report")
    all_identities = [value.strip().casefold() for value in (app_identity, *identities.values()) if isinstance(value, str) and value.strip()]
    if len(all_identities) != 3:
        issues.append("PG-9.4.3: all three application, migration and database-administration Windows identities must be evidenced")
    if len(all_identities) != len(set(all_identities)):
        issues.append("PG-9.4.3: application, migration and database-administration Windows identities must be distinct")
    return {
        "passed": not issues,
        "issues": issues,
        "verified_roles": sorted(role for role, result in validated.items() if result.get("passed") is True),
        "distinct_windows_identities": len(all_identities) == len(set(all_identities)) and len(all_identities) == 3,
    }


def evaluate_credentials(
    inventory: dict[str, Any], section: dict[str, Any],
    credential_verifier_report: dict[str, Any] | None = None,
    privileged_credential_reports: dict[str, Any] | None = None,
) -> dict[str, Any]:
    issues: list[str] = []
    _approval(section, "PG-9.4.3", issues)
    for key, label in (("credential_owner", "credential owner"), ("recovery_owner", "recovery owner"), ("runtime_identity", "runtime identity"), ("migration_identity", "migration identity"), ("admin_identity", "database administration identity")):
        if not _text(section.get(key)):
            issues.append(f"PG-9.4.3: {label} is not documented")
    if section.get("credential_provider") != "windows_dpapi_current_user":
        issues.append("PG-9.4.3: credential provider must match the observed Windows CurrentUser DPAPI store")
    if not _positive_int(section.get("rotation_interval_days")):
        issues.append("PG-9.4.3: rotation_interval_days must be a positive integer")
    last = _utc_datetime(section.get("last_rotation_at_utc"))
    due = _utc_datetime(section.get("next_rotation_due_at_utc"))
    if last is None or due is None or (last and due and due <= last):
        issues.append("PG-9.4.3: valid last/next rotation timestamps are required")
    elif _positive_int(section.get("rotation_interval_days")):
        delta = (due - last).total_seconds() / 86400
        if abs(delta - section["rotation_interval_days"]) > 1.1:
            issues.append("PG-9.4.3: next rotation date does not match rotation interval")
        if due <= datetime.now(timezone.utc):
            issues.append("PG-9.4.3: credential rotation is overdue")
    if section.get("dpapi_identity_matches_runtime") is not True:
        issues.append("PG-9.4.3: DPAPI CurrentUser identity has not been proven to match application runtime identity")
    credential_check = section.get("runtime_credential_check")
    _evidence_record(credential_check, "PG-9.4.3 runtime credential verification", issues)
    if credential_check and isinstance(inventory.get("credential_store"), dict):
        if inventory["credential_store"].get("decryption_verified_by_wrapper") is not True:
            issues.append("PG-9.4.3: PG-9.4.1 did not verify DPAPI credential decryption")
    verifier_result = _validate_credential_verifier_report(credential_verifier_report)
    issues.extend(verifier_result["issues"])
    actual_runtime_identity = verifier_result.get("current_windows_identity")
    approved_runtime_identity = section.get("runtime_identity")
    if not isinstance(actual_runtime_identity, str) or not actual_runtime_identity.strip():
        issues.append("PG-9.4.3: application verifier report does not include the actual Windows runtime identity")
    elif _text(approved_runtime_identity) and actual_runtime_identity.strip().casefold() != approved_runtime_identity.strip().casefold():
        issues.append("PG-9.4.3: application verifier identity does not match the approved runtime_identity register")
    privileged_result = _validate_privileged_credential_reports(
        privileged_credential_reports,
        verifier_result.get("current_windows_identity"),
        section.get("migration_identity"),
        section.get("admin_identity"),
    )
    issues.extend(privileged_result["issues"])
    steps = section.get("recovery_steps")
    if not isinstance(steps, list) or len([s for s in steps if _text(s)]) < 3:
        issues.append("PG-9.4.3: at least three documented credential recovery steps are required")
    _evidence_record(section.get("recovery_drill"), "PG-9.4.3 credential recovery drill", issues)
    return {
        "passed": not issues, "issues": issues,
        "credential_verifier_report_passed": verifier_result["passed"],
        "privileged_credential_reports_passed": privileged_result["passed"],
        "verified_privileged_roles": privileged_result["verified_roles"],
        "distinct_windows_identities": privileged_result["distinct_windows_identities"],
        "secret_material_present_in_report": False,
    }


def evaluate_security_retention(section: dict[str, Any], inventory: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    _approval(section, "PG-9.4.4", issues)
    tls = section.get("tls_policy")
    if not isinstance(tls, dict):
        tls = {}
    if tls.get("minimum_tls_version") not in {"TLS1.2", "TLS1.3"}:
        issues.append("PG-9.4.4: minimum TLS version must be TLS1.2 or TLS1.3")
    for key in ("certificate_chain_validation", "hostname_validation", "reject_expired_certificates"):
        if tls.get(key) is not True:
            issues.append(f"PG-9.4.4: {key} must be enabled in the remote TLS policy")
    if not _text(tls.get("renewal_owner")):
        issues.append("PG-9.4.4: certificate renewal owner is not assigned")
    if not _positive_int(tls.get("expiry_alert_days")):
        issues.append("PG-9.4.4: expiry_alert_days must be a positive integer")
    remote = tls.get("remote_deployment_enabled")
    if not isinstance(remote, bool):
        issues.append("PG-9.4.4: remote_deployment_enabled must be explicitly true or false")
    tls_evidence = tls.get("certificate_evidence")
    if remote is True:
        _evidence_record(tls_evidence, "PG-9.4.4 remote certificate validation", issues)
        if isinstance(tls_evidence, dict):
            negotiated = tls_evidence.get("tls_version")
            minimum_version = tls.get("minimum_tls_version")
            if negotiated not in {"TLS1.2", "TLS1.3"} or (minimum_version == "TLS1.3" and negotiated != "TLS1.3"):
                issues.append("PG-9.4.4: negotiated TLS version does not meet the approved minimum")
            for key in ("chain_valid", "hostname_valid", "certificate_not_expired"):
                if tls_evidence.get(key) is not True:
                    issues.append(f"PG-9.4.4: remote certificate validation failed: {key}")
            if not _positive_int(tls_evidence.get("days_until_expiry"), allow_zero=True) or tls_evidence.get("days_until_expiry", -1) < tls.get("expiry_alert_days", 1):
                issues.append("PG-9.4.4: remote certificate is within the expiry alert window or expiry evidence is invalid")
    else:
        _evidence_record(tls_evidence, "PG-9.4.4 staging-only TLS scope record", issues, allow_not_applicable=True)
        if isinstance(tls_evidence, dict) and tls_evidence.get("status") == "not_applicable":
            if tls_evidence.get("justification") != "Remote deployment is not enabled; this report covers loopback staging only.":
                issues.append("PG-9.4.4: staging-only TLS justification must explicitly retain the remote-deployment exclusion")
            target = inventory.get("target") if isinstance(inventory.get("target"), dict) else {}
            if target.get("host_class") != "loopback":
                issues.append("PG-9.4.4: remote TLS cannot be deferred for a non-loopback target")
    retention = section.get("retention_policy")
    if not isinstance(retention, dict):
        retention = {}
    for key in ("audit_event_retention_days", "security_event_retention_days", "durable_file_retention_days", "backup_retention_days"):
        if not _positive_int(retention.get(key)):
            issues.append(f"PG-9.4.4: {key} needs an operator-approved positive day count")
    if not _text(retention.get("retention_owner")):
        issues.append("PG-9.4.4: retention owner is not assigned")
    if retention.get("legal_hold_process_defined") is not True:
        issues.append("PG-9.4.4: legal-hold/deletion-exception process is not documented")
    _evidence_record(retention.get("legal_hold_procedure_evidence"), "PG-9.4.4 legal-hold procedure review", issues)
    integrity = section.get("integrity_monitoring")
    if not isinstance(integrity, dict):
        integrity = {}
    if not _text(integrity.get("review_owner")):
        issues.append("PG-9.4.4: audit/file integrity review owner is not assigned")
    for key in ("audit_chain_review_interval_days", "durable_file_manifest_review_interval_days"):
        if not _positive_int(integrity.get(key)):
            issues.append(f"PG-9.4.4: {key} must be a positive integer")
    _evidence_record(integrity.get("audit_chain_review_evidence"), "PG-9.4.4 audit-chain integrity review", issues)
    _evidence_record(integrity.get("durable_file_manifest_review_evidence"), "PG-9.4.4 durable-file integrity review", issues)
    database = inventory.get("database") if isinstance(inventory.get("database"), dict) else {}
    observed_tls = database.get("tls") if isinstance(database.get("tls"), dict) else {}
    return {"passed": not issues, "issues": issues,
            "remote_tls_observed": observed_tls.get("connection_uses_tls") is True,
            "remote_tls_readiness_claimed": remote is True}


def evaluate_capacity_and_runbooks(inventory: dict[str, Any], section: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    _approval(section, "PG-9.4.5", issues)
    workers = section.get("worker_process_count")
    if not _positive_int(workers):
        issues.append("PG-9.4.5: worker_process_count must be a positive integer")
    if section.get("worker_topology_confirmed") is not True:
        issues.append("PG-9.4.5: actual application worker topology is not confirmed")
    if not _text(section.get("worker_topology_evidence_ref")):
        issues.append("PG-9.4.5: worker topology evidence reference is missing")
    _evidence_record(section.get("worker_topology_evidence"), "PG-9.4.5 worker-topology verification", issues)
    connection = inventory.get("connection_budget", {})
    pool = inventory.get("pool") if isinstance(inventory.get("pool"), dict) else {}
    pool_config = pool.get("configuration") if isinstance(pool.get("configuration"), dict) else {}
    observed_pool_max = pool_config.get("maximum_size")
    pool_max = section.get("pool_max_per_process")
    if not _positive_int(pool_max) or pool_max != observed_pool_max:
        issues.append("PG-9.4.5: pool_max_per_process must match the observed PG-9.4.1 pool maximum")
    other = section.get("other_cluster_consumers_reserve")
    maintenance = section.get("maintenance_connection_reserve")
    minimum_headroom = section.get("minimum_headroom_connections")
    if not _positive_int(other, allow_zero=True) or not _positive_int(maintenance, allow_zero=True):
        issues.append("PG-9.4.5: other-consumer and maintenance connection reserves must be non-negative integers")
    if not _positive_int(minimum_headroom, allow_zero=True):
        issues.append("PG-9.4.5: minimum_headroom_connections must be a non-negative integer")
    budget_result = {"passed": False}
    if all(_positive_int(v, allow_zero=True) for v in (other, maintenance, minimum_headroom)) and _positive_int(workers) and _positive_int(pool_max):
        max_connections = connection.get("server_max_connections", 0)
        reserved = connection.get("reserved_connections", 0)
        super_reserved = connection.get("superuser_reserved_connections", 0)
        observed_non_app = connection.get("observed_non_app_connections", 0)
        if other < observed_non_app:
            issues.append("PG-9.4.5: other-consumer reserve is below observed non-application connections")
        usable = max_connections - reserved - super_reserved
        projected = workers * pool_max + other + maintenance
        headroom = usable - projected
        budget_result = {
            "server_max_connections": max_connections,
            "usable_connections_after_reserved_slots": usable,
            "worker_process_count": workers,
            "pool_max_per_process": pool_max,
            "other_cluster_consumers_reserve": other,
            "maintenance_connection_reserve": maintenance,
            "projected_connections": projected,
            "headroom_connections": headroom,
            "minimum_headroom_connections": minimum_headroom,
            "passed": headroom >= minimum_headroom,
        }
        if not budget_result["passed"]:
            issues.append("PG-9.4.5: projected connection budget does not retain the required headroom")
    runbooks = section.get("runbooks")
    if not isinstance(runbooks, dict):
        runbooks = {}
    for name in REQUIRED_RUNBOOKS:
        runbook = runbooks.get(name)
        if not isinstance(runbook, dict):
            issues.append(f"PG-9.4.5: runbook is missing: {name}")
            continue
        if not _text(runbook.get("owner")):
            issues.append(f"PG-9.4.5: runbook owner is missing: {name}")
        steps = runbook.get("steps")
        if not isinstance(steps, list) or len([step for step in steps if _text(step)]) < 3:
            issues.append(f"PG-9.4.5: runbook needs at least three steps: {name}")
        if runbook.get("reviewed") is not True or not _text(runbook.get("evidence_ref")):
            issues.append(f"PG-9.4.5: runbook review/evidence is incomplete: {name}")
    return {"passed": not issues, "issues": issues, "connection_budget": budget_result,
            "runbooks_reviewed": sum(1 for name in REQUIRED_RUNBOOKS if isinstance(runbooks.get(name), dict) and runbooks[name].get("reviewed") is True)}


def evaluate_drills(section: dict[str, Any], prior_phases: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    _approval(section, "PG-9.4.6", issues)
    drills = section.get("drills")
    if not isinstance(drills, dict):
        drills = {}
    for name in REQUIRED_DRILLS:
        drill = drills.get(name)
        if not isinstance(drill, dict):
            issues.append(f"PG-9.4.6: drill evidence is missing: {name}")
            continue
        if drill.get("status") != "passed":
            issues.append(f"PG-9.4.6: drill did not pass: {name}")
        if _utc_datetime(drill.get("completed_at_utc")) is None:
            issues.append(f"PG-9.4.6: drill timestamp is missing/invalid: {name}")
        if not _text(drill.get("facilitator")) or not _text(drill.get("evidence_ref")):
            issues.append(f"PG-9.4.6: facilitator/evidence reference is missing: {name}")
        if drill.get("non_destructive") is not True:
            issues.append(f"PG-9.4.6: drill must attest non_destructive=true: {name}")
    for phase in ("PG-9.4.2", "PG-9.4.3", "PG-9.4.4", "PG-9.4.5"):
        if prior_phases.get(phase, {}).get("passed") is not True:
            issues.append(f"PG-9.4.6: prerequisite phase is not accepted: {phase}")
    final_approval = section.get("final_approval")
    if not isinstance(final_approval, dict) or not _text(final_approval.get("owner")):
        issues.append("PG-9.4.6: consolidated PG-9.4 acceptance owner is missing")
    elif final_approval.get("accepted") is not True or _utc_datetime(final_approval.get("accepted_at_utc")) is None:
        issues.append("PG-9.4.6: consolidated PG-9.4 acceptance is not approved with a timezone-aware timestamp")
    return {"passed": not issues, "issues": issues, "drills_passed": sum(1 for name in REQUIRED_DRILLS if isinstance(drills.get(name), dict) and drills[name].get("status") == "passed")}


def build_acceptance_report(
    policy: dict[str, Any], inventory: dict[str, Any], *,
    credential_verifier_report: dict[str, Any] | None = None,
    privileged_credential_reports: dict[str, Any] | None = None,
    policy_file_name: str = "policy.json", inventory_file_name: str = "inventory.json",
    credential_report_file_name: str | None = None,
    privileged_credential_report_file_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    sensitive_key = _contains_sensitive_key(policy)
    if sensitive_key:
        raise PG94OperationsError(f"Policy includes a prohibited secret-bearing field name: {sensitive_key}")
    sensitive_evidence_key = _contains_sensitive_key(credential_verifier_report) if credential_verifier_report is not None else None
    if sensitive_evidence_key:
        raise PG94OperationsError(f"Credential evidence includes a prohibited secret-bearing field name: {sensitive_evidence_key}")
    sensitive_privileged_key = _contains_sensitive_key(privileged_credential_reports) if privileged_credential_reports is not None else None
    if sensitive_privileged_key:
        raise PG94OperationsError(f"Privileged credential evidence includes a prohibited secret-bearing field name: {sensitive_privileged_key}")
    if policy.get("schema_version") != 1:
        raise PG94OperationsError("Unsupported PG-9.4 policy schema_version")
    target = policy.get("target")
    if not isinstance(target, dict) or not _text(target.get("database")):
        raise PG94OperationsError("Policy target.database is required")
    expected_database = str(target["database"])
    if not re.fullmatch(r"xaciona_pg[a-z0-9_]*_test", expected_database):
        raise PG94OperationsError("PG-9.4 offline acceptance is restricted to a dedicated xaciona_pg*_test database")
    if target.get("environment") != "staging":
        raise PG94OperationsError("PG-9.4 offline acceptance policy target must be environment=staging")

    phase41 = _validate_inventory(inventory, expected_database)
    phase42 = evaluate_monitoring(inventory, policy.get("pg94_2") if isinstance(policy.get("pg94_2"), dict) else {})
    phase43 = evaluate_credentials(
        inventory,
        policy.get("pg94_3") if isinstance(policy.get("pg94_3"), dict) else {},
        credential_verifier_report,
        privileged_credential_reports,
    )
    phase44 = evaluate_security_retention(policy.get("pg94_4") if isinstance(policy.get("pg94_4"), dict) else {}, inventory)
    phase45 = evaluate_capacity_and_runbooks(inventory, policy.get("pg94_5") if isinstance(policy.get("pg94_5"), dict) else {})
    prior = {"PG-9.4.2": phase42, "PG-9.4.3": phase43, "PG-9.4.4": phase44, "PG-9.4.5": phase45}
    phase46 = evaluate_drills(policy.get("pg94_6") if isinstance(policy.get("pg94_6"), dict) else {}, prior)
    phases = {
        "PG-9.4.1": phase41, "PG-9.4.2": phase42, "PG-9.4.3": phase43,
        "PG-9.4.4": phase44, "PG-9.4.5": phase45, "PG-9.4.6": phase46,
    }
    accepted = all(item.get("passed") is True for item in phases.values())
    return {
        "report_version": 1,
        "phase": "PG-9.4",
        "status": "accepted" if accepted else "review_required",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": {"database": expected_database, "environment": target.get("environment", "staging")},
        "policy_file_name": Path(policy_file_name).name,
        "inventory_report_file_name": Path(inventory_file_name).name,
        "credential_verifier_report_file_name": Path(credential_report_file_name).name if credential_report_file_name else None,
        "privileged_credential_report_file_names": {
            role: Path(name).name for role, name in (privileged_credential_report_file_names or {}).items()
            if role in {"xaciona_migrator", "postgres"} and isinstance(name, str)
        },
        "phases": phases,
        "summary": {
            "subphases_passed": sum(1 for item in phases.values() if item.get("passed") is True),
            "subphases_total": len(phases),
            "open_issues": sum(len(item.get("issues", [])) for item in phases.values()),
            "production_cutover_authorized": False,
        },
        "safety": {
            "database_connection_performed_by_consolidator": False,
            "database_writes_performed": False,
            "service_control_performed": False,
            "notifications_dispatched": False,
            "credentials_rotated": False,
            "secret_material_reported": False,
            "sqlite_source_modified": False,
            "production_cutover_authorized": False,
        },
        "limitations": [
            "This tool validates policy and operator-supplied evidence; it does not deliver alerts or rotate credentials.",
            "A staging-only TLS exception does not establish remote TLS/certificate readiness.",
            "Retention periods and ownership are operator decisions and require legal/business approval where applicable.",
            "PG-10 production cutover remains a separate explicit authorization gate.",
        ],
    }


def write_json_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate XACIONA PG-9.4.2–9.4.6 operator policy and evidence (offline).")
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--inventory-report", required=True, type=Path)
    parser.add_argument("--credential-report", type=Path, help="PG-9.4.3 application Windows DPAPI verifier report")
    parser.add_argument("--migrator-credential-report", type=Path, help="PG-9.4.3 xaciona_migrator Windows identity verifier report")
    parser.add_argument("--admin-credential-report", type=Path, help="PG-9.4.3 postgres administration Windows identity verifier report")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        input_paths = {args.policy.resolve(), args.inventory_report.resolve()}
        credential_report = None
        if args.credential_report is not None:
            input_paths.add(args.credential_report.resolve())
            credential_report = _read_json_object(args.credential_report)
        privileged_credential_reports: dict[str, Any] = {}
        privileged_report_names: dict[str, str] = {}
        for role, path in (("xaciona_migrator", args.migrator_credential_report), ("postgres", args.admin_credential_report)):
            if path is not None:
                input_paths.add(path.resolve())
                privileged_credential_reports[role] = _read_json_object(path)
                privileged_report_names[role] = path.name
        if args.output.resolve() in input_paths:
            raise PG94OperationsError("Output report path must not overwrite a policy or evidence input")
        policy = _read_json_object(args.policy)
        inventory = _read_json_object(args.inventory_report)
        report = build_acceptance_report(
            policy, inventory, credential_verifier_report=credential_report,
            privileged_credential_reports=privileged_credential_reports,
            policy_file_name=args.policy.name, inventory_file_name=args.inventory_report.name,
            credential_report_file_name=args.credential_report.name if args.credential_report else None,
            privileged_credential_report_file_names=privileged_report_names,
        )
        write_json_report(args.output, report)
    except PG94OperationsError as exc:
        print(f"PG-9.4 validation error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"PG-9.4 file operation failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps({
        "phase": report["phase"], "status": report["status"],
        "subphases_passed": report["summary"]["subphases_passed"],
        "subphases_total": report["summary"]["subphases_total"],
        "open_issues": report["summary"]["open_issues"],
        "report": str(args.output),
    }, indent=2))
    return 0 if report["status"] == "accepted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
