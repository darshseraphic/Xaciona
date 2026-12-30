"""Evaluate a PG-9.4.1 read-only inventory against an operator-approved policy.

This utility is intentionally offline: it reads sanitized inventory JSON and a
policy JSON file, evaluates thresholds, and writes a sanitized report. It does
not connect to PostgreSQL, deliver alerts, change configuration, or manage
services. Thresholds and routing remain operator-approved inputs.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DATABASE_RE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")

# Direction is the condition that makes a measurement worse. For ``above``,
# critical must be greater than warning. For ``below``, critical is lower.
METRIC_SPECS: dict[str, dict[str, str]] = {
    "connection_utilization_percent": {"unit": "percent", "direction": "above"},
    "pool_utilization_percent": {"unit": "percent", "direction": "above"},
    "pool_requests_waiting": {"unit": "requests", "direction": "above"},
    "lock_waits": {"unit": "locks", "direction": "above"},
    "oldest_open_transaction_seconds": {"unit": "seconds", "direction": "above"},
    "oldest_active_query_seconds": {"unit": "seconds", "direction": "above"},
    "deadlocks_since_stats_reset": {"unit": "deadlocks", "direction": "above"},
    "postgresql_data_free_percent": {"unit": "percent", "direction": "below"},
    "xaciona_data_free_percent": {"unit": "percent", "direction": "below"},
    "backup_workspace_free_percent": {"unit": "percent", "direction": "below"},
    "application_query_max_duration_ms": {"unit": "milliseconds", "direction": "above"},
    "pool_checkout_failures": {"unit": "failures", "direction": "above"},
    "pool_reconnect_failure_events": {"unit": "events", "direction": "above"},
}


class MonitoringError(RuntimeError):
    """Safe-to-report monitoring policy or source-evidence error."""


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MonitoringError(f"{label} is unreadable or invalid JSON.") from exc
    if not isinstance(value, dict):
        raise MonitoringError(f"{label} must contain a JSON object.")
    return value


def validate_inventory_report(report: dict[str, Any]) -> None:
    target = report.get("target")
    safety = report.get("safety")
    if (
        report.get("phase") != "PG-9.4.1"
        or report.get("status") != "inventory_complete"
        or not isinstance(target, dict)
        or target.get("host_class") != "loopback"
        or not isinstance(target.get("database"), str)
        or not _DATABASE_RE.fullmatch(target["database"])
        or target.get("role") != "xaciona_app"
        or not isinstance(safety, dict)
        or safety.get("transactions_confirmed_read_only") is not True
        or safety.get("application_data_writes_performed") is not False
        or safety.get("schema_or_migration_changes_performed") is not False
        or safety.get("service_restart_performed") is not False
        or safety.get("credentials_rotated") is not False
        or safety.get("sqlite_source_modified") is not False
        or safety.get("source_key_files_modified") is not False
        or safety.get("production_cutover_authorized") is not False
    ):
        raise MonitoringError(
            "Source must be an inventory_complete PG-9.4.1 read-only loopback staging report."
        )


def _storage_free_percent(report: dict[str, Any], label: str) -> float | None:
    volumes = report.get("storage_volumes")
    if not isinstance(volumes, list):
        return None
    for volume in volumes:
        if isinstance(volume, dict) and volume.get("label") == label:
            value = volume.get("free_percent")
            if volume.get("available") is not True or not _finite_number(value):
                return None
            numeric = float(value)
            return numeric if 0.0 <= numeric <= 100.0 else None
    return None


def extract_metrics(report: dict[str, Any]) -> dict[str, float | int | None]:
    database = report.get("database") if isinstance(report.get("database"), dict) else {}
    server = database.get("server") if isinstance(database.get("server"), dict) else {}
    activity = database.get("activity") if isinstance(database.get("activity"), dict) else {}
    lock_waits = database.get("lock_waits") if isinstance(database.get("lock_waits"), dict) else {}
    counters = database.get("database_counters") if isinstance(database.get("database_counters"), dict) else {}
    pool = report.get("pool") if isinstance(report.get("pool"), dict) else {}
    pool_stats = pool.get("pool_stats") if isinstance(pool.get("pool_stats"), dict) else {}
    pool_config = pool.get("configuration") if isinstance(pool.get("configuration"), dict) else {}
    app_metrics = pool.get("application_metrics") if isinstance(pool.get("application_metrics"), dict) else {}
    query_metrics = app_metrics.get("queries") if isinstance(app_metrics.get("queries"), dict) else {}
    checkout_metrics = app_metrics.get("checkouts") if isinstance(app_metrics.get("checkouts"), dict) else {}

    max_connections = server.get("max_connections")
    current_connections = activity.get("cluster_client_connections")
    connection_percent: float | None = None
    if _finite_number(max_connections) and float(max_connections) > 0 and _finite_number(current_connections):
        candidate = float(current_connections) / float(max_connections) * 100.0
        connection_percent = round(candidate, 2) if 0.0 <= candidate <= 100.0 else None

    pool_max = pool_config.get("maximum_size")
    pool_size = pool_stats.get("pool_size")
    pool_available = pool_stats.get("pool_available")
    pool_percent: float | None = None
    if (
        _finite_number(pool_max) and float(pool_max) > 0
        and _finite_number(pool_size) and 0.0 <= float(pool_size) <= float(pool_max)
        and _finite_number(pool_available) and 0.0 <= float(pool_available) <= float(pool_size)
    ):
        busy = float(pool_size) - float(pool_available)
        candidate = busy / float(pool_max) * 100.0
        pool_percent = round(candidate, 2) if 0.0 <= candidate <= 100.0 else None

    def _non_negative_metric(value: Any) -> float | int | None:
        return value if _finite_number(value) and float(value) >= 0 else None

    return {
        "connection_utilization_percent": connection_percent,
        "pool_utilization_percent": pool_percent,
        "pool_requests_waiting": _non_negative_metric(pool_stats.get("requests_waiting")),
        "lock_waits": _non_negative_metric(lock_waits.get("ungranted_locks_in_current_database")),
        "oldest_open_transaction_seconds": _non_negative_metric(activity.get("oldest_open_transaction_seconds")),
        "oldest_active_query_seconds": _non_negative_metric(activity.get("oldest_active_query_seconds")),
        "deadlocks_since_stats_reset": _non_negative_metric(counters.get("deadlocks_since_stats_reset")),
        "postgresql_data_free_percent": _storage_free_percent(report, "postgresql_data"),
        "xaciona_data_free_percent": _storage_free_percent(report, "xaciona_data_and_durable_files"),
        "backup_workspace_free_percent": _storage_free_percent(report, "backup_workspace"),
        "application_query_max_duration_ms": _non_negative_metric(query_metrics.get("duration_ms_max")),
        "pool_checkout_failures": _non_negative_metric(checkout_metrics.get("failures")),
        "pool_reconnect_failure_events": _non_negative_metric(pool.get("reconnect_failure_events")),
    }


def validate_policy(policy: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return approval readiness and missing/invalid policy fields.

    The template deliberately contains null thresholds and a draft approval
    state. No threshold is inferred from general PostgreSQL guidance.
    """
    missing: list[str] = []
    if policy.get("schema_version") != 1 or policy.get("phase") != "PG-9.4.2":
        missing.append("schema_version_or_phase")
    approval = policy.get("approval") if isinstance(policy.get("approval"), dict) else {}
    for field in ("policy_owner", "approved_by", "approved_at_utc", "on_call_group", "incident_authority"):
        if not isinstance(approval.get(field), str) or not approval[field].strip():
            missing.append(f"approval.{field}")
    if approval.get("status") != "approved":
        missing.append("approval.status")
    approved_at = approval.get("approved_at_utc")
    if isinstance(approved_at, str) and approved_at.strip():
        try:
            parsed = datetime.fromisoformat(approved_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
                missing.append("approval.approved_at_utc_must_be_utc")
        except ValueError:
            missing.append("approval.approved_at_utc_invalid")

    recipients = approval.get("alert_recipients")
    if not isinstance(recipients, list) or not recipients or any(not isinstance(item, str) or not item.strip() for item in recipients):
        missing.append("approval.alert_recipients")

    escalation = policy.get("escalation") if isinstance(policy.get("escalation"), dict) else {}
    for field in ("warning_ack_minutes", "critical_ack_minutes", "escalate_after_minutes"):
        value = escalation.get(field)
        if not _finite_number(value) or float(value) <= 0:
            missing.append(f"escalation.{field}")
    escalation_to = escalation.get("escalate_to")
    if not isinstance(escalation_to, list) or not escalation_to or any(not isinstance(item, str) or not item.strip() for item in escalation_to):
        missing.append("escalation.escalate_to")

    routing = policy.get("routing") if isinstance(policy.get("routing"), dict) else {}
    delivery_mode = routing.get("delivery_mode")
    if delivery_mode not in {"manual_operator", "https_webhook"}:
        missing.append("routing.delivery_mode_must_be_manual_operator_or_https_webhook")
    elif delivery_mode == "https_webhook":
        env_name_pattern = re.compile(r"^XACIONA_PG94_[A-Z0-9_]{1,48}_WEBHOOK_URL$")
        for field in ("warning_webhook_env", "critical_webhook_env", "escalation_webhook_env"):
            value = routing.get(field)
            if not isinstance(value, str) or not env_name_pattern.fullmatch(value):
                missing.append(f"routing.{field}")
        timeout = routing.get("timeout_seconds", 8)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 30:
            missing.append("routing.timeout_seconds")

    thresholds = policy.get("thresholds") if isinstance(policy.get("thresholds"), dict) else {}
    for name, spec in METRIC_SPECS.items():
        threshold = thresholds.get(name)
        if not isinstance(threshold, dict):
            missing.append(f"thresholds.{name}")
            continue
        if threshold.get("unit") != spec["unit"] or threshold.get("direction") != spec["direction"]:
            missing.append(f"thresholds.{name}.unit_or_direction")
            continue
        warning = threshold.get("warning")
        critical = threshold.get("critical")
        if not _finite_number(warning) or not _finite_number(critical):
            missing.append(f"thresholds.{name}.warning_or_critical")
            continue
        if float(warning) < 0 or float(critical) < 0:
            missing.append(f"thresholds.{name}.threshold_must_be_non_negative")
            continue
        if spec["unit"] == "percent" and not (float(warning) <= 100 and float(critical) <= 100):
            missing.append(f"thresholds.{name}.percent_out_of_range")
            continue
        if spec["direction"] == "above" and not float(warning) < float(critical):
            missing.append(f"thresholds.{name}.critical_must_exceed_warning")
        if spec["direction"] == "below" and not float(warning) > float(critical):
            missing.append(f"thresholds.{name}.critical_must_be_below_warning")
    return (not missing, missing)


def _severity(value: float, warning: float, critical: float, direction: str) -> str:
    if direction == "above":
        if value >= critical:
            return "critical"
        if value >= warning:
            return "warning"
    else:
        if value <= critical:
            return "critical"
        if value <= warning:
            return "warning"
    return "normal"


def evaluate_monitoring(
    inventory: dict[str, Any], policy: dict[str, Any], *, source_report_name: str
) -> dict[str, Any]:
    validate_inventory_report(inventory)
    policy_ready, policy_gaps = validate_policy(policy)
    metrics = extract_metrics(inventory)
    report: dict[str, Any] = {
        "report_version": 1,
        "phase": "PG-9.4.2",
        "parent_phase": "PG-9.4",
        "mode": "offline_policy_evaluation",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_inventory_report": str(source_report_name).replace("\\", "/").rsplit("/", 1)[-1],
        "target": {
            "database": inventory["target"]["database"],
            "role": "xaciona_app",
            "host_class": "loopback",
        },
        "policy_approved": policy_ready,
        "policy_gaps": policy_gaps,
        "delivery_mode": "manual_operator_review_only",
        "alerts_delivered": False,
        "metrics": {},
        "alerts": [],
        "status": "policy_incomplete",
        "safety": {
            "postgresql_connection_opened": False,
            "database_writes_performed": False,
            "configuration_changed": False,
            "service_control_performed": False,
            "alerts_delivered": False,
            "credentials_or_keys_accessed": False,
            "sqlite_source_accessed": False,
            "production_cutover_authorized": False,
        },
    }

    for name, spec in METRIC_SPECS.items():
        value = metrics.get(name)
        item: dict[str, Any] = {"value": value, "unit": spec["unit"], "direction": spec["direction"], "status": "not_evaluated"}
        if policy_ready and value is not None:
            threshold = policy["thresholds"][name]
            result = _severity(float(value), float(threshold["warning"]), float(threshold["critical"]), spec["direction"])
            item.update({
                "status": result,
                "warning_threshold": threshold["warning"],
                "critical_threshold": threshold["critical"],
            })
            if result in {"warning", "critical"}:
                report["alerts"].append({
                    "metric": name,
                    "severity": result,
                    "observed_value": value,
                    "threshold": threshold[result],
                    "unit": spec["unit"],
                    "delivery_status": "not_sent_operator_review_required",
                })
        elif value is None:
            item["status"] = "unavailable"
        report["metrics"][name] = item

    missing_metrics = [name for name, value in metrics.items() if value is None]
    report["missing_metrics"] = missing_metrics
    if not policy_ready:
        report["status"] = "policy_incomplete"
    elif missing_metrics:
        report["status"] = "data_incomplete"
    elif any(alert["severity"] == "critical" for alert in report["alerts"]):
        report["status"] = "critical"
    elif report["alerts"]:
        report["status"] = "warning"
    else:
        report["status"] = "normal"
    return report


def _write_report(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory-report", required=True, type=Path)
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--output-report", required=True, type=Path)
    args = parser.parse_args()
    try:
        input_paths = {args.inventory_report.resolve(), args.policy.resolve()}
        if args.output_report.resolve() in input_paths:
            raise MonitoringError("Output report path must not overwrite inventory or policy input.")
        inventory = _load_json(args.inventory_report, "PG-9.4.1 inventory report")
        policy = _load_json(args.policy, "PG-9.4.2 monitoring policy")
        report = evaluate_monitoring(inventory, policy, source_report_name=args.inventory_report.name)
        _write_report(args.output_report, report)
    except MonitoringError as exc:
        print(json.dumps({"phase": "PG-9.4.2", "status": "blocked", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["status"] in {"policy_incomplete", "data_incomplete"}:
        return 2
    return 1 if report["status"] in {"warning", "critical"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
