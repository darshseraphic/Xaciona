"""Dispatch explicitly approved PG-9.4.2 alerts through HTTPS webhooks.

This module consumes an already generated, sanitized monitoring report. It does
not connect to PostgreSQL, inspect application data, or read credentials from
files. Notification URLs are resolved only from named process environment
variables and are never included in reports. Network delivery requires the
explicit ``--dispatch`` switch.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from typing import Any, Callable, Mapping

from scripts.database.pg94_monitoring import (
    METRIC_SPECS,
    MonitoringError,
    _load_json,
    validate_inventory_report,
    validate_policy,
)

_ENV_NAME = re.compile(r"^XACIONA_PG94_[A-Z0-9_]{1,48}_WEBHOOK_URL$")
_DATABASE_NAME = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")
_VALID_REPORT_STATUSES = {"normal", "warning", "critical", "policy_incomplete", "data_incomplete"}


class DispatchError(RuntimeError):
    """Safe-to-report alert dispatch or state validation error."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise DispatchError(f"{field} must be a timezone-aware UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DispatchError(f"{field} must be a timezone-aware UTC timestamp.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise DispatchError(f"{field} must be expressed in UTC.")
    return parsed.astimezone(timezone.utc)


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_monitoring_report(report: dict[str, Any]) -> None:
    if report.get("phase") != "PG-9.4.2" or report.get("mode") != "offline_policy_evaluation":
        raise DispatchError("Input is not a PG-9.4.2 offline monitoring report.")
    if report.get("status") not in _VALID_REPORT_STATUSES:
        raise DispatchError("Monitoring report status is invalid.")
    if report.get("policy_approved") is not True:
        raise DispatchError("Alert delivery requires an approved monitoring policy.")
    if report.get("status") == "data_incomplete" or report.get("missing_metrics"):
        raise DispatchError("Alert delivery is blocked because one or more required monitoring metrics are unavailable.")
    target = report.get("target")
    if (
        not isinstance(target, dict)
        or target.get("host_class") != "loopback"
        or not isinstance(target.get("database"), str)
        or not _DATABASE_NAME.fullmatch(target["database"])
        or target.get("role") != "xaciona_app"
    ):
        raise DispatchError("Alert delivery is restricted to an approved loopback staging report.")
    safety = report.get("safety")
    if not isinstance(safety, dict) or any(safety.get(key) is not False for key in (
        "postgresql_connection_opened", "database_writes_performed", "configuration_changed",
        "service_control_performed", "alerts_delivered", "credentials_or_keys_accessed",
        "sqlite_source_accessed", "production_cutover_authorized",
    )):
        raise DispatchError("Monitoring report safety attestations are missing or unsafe.")
    if not isinstance(report.get("metrics"), dict) or not isinstance(report.get("alerts"), list):
        raise DispatchError("Monitoring report metrics/alerts are malformed.")
    for metric, item in report["metrics"].items():
        if metric not in METRIC_SPECS or not isinstance(item, dict):
            raise DispatchError("Monitoring report contains an unsupported metric.")
        if item.get("value") is not None and not _finite_number(item["value"]):
            raise DispatchError("Monitoring report contains a non-finite metric value.")
    for alert in report["alerts"]:
        if not isinstance(alert, dict):
            raise DispatchError("Monitoring report contains a malformed alert.")
        metric = alert.get("metric")
        if metric not in METRIC_SPECS or alert.get("severity") not in {"warning", "critical"}:
            raise DispatchError("Monitoring report contains an unsupported alert.")
        spec = METRIC_SPECS[metric]
        if alert.get("unit") != spec["unit"] or not _finite_number(alert.get("observed_value")):
            raise DispatchError("Monitoring report alert metric/value is invalid.")
        if not _finite_number(alert.get("threshold")):
            raise DispatchError("Monitoring report alert threshold is invalid.")


def _validate_webhook_url(url: str) -> None:
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise DispatchError("A configured HTTPS notification endpoint is invalid.") from exc
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
        or any(ord(char) < 32 for char in url)
    ):
        raise DispatchError("Notification endpoints must be valid HTTPS URLs without user-info or fragments.")


def _post_json(url: str, payload: dict[str, Any], *, timeout_seconds: int) -> int:
    """POST JSON without following redirects or exposing endpoint/error text."""
    _validate_webhook_url(url)
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "XACIONA-PG94-Monitor/1"},
        method="POST",
    )
    opener = urllib.request.build_opener(
        _NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            status = int(response.status)
            if not 200 <= status < 300:
                raise DispatchError(f"Notification endpoint returned HTTP {status}.")
            return status
    except urllib.error.HTTPError as exc:
        raise DispatchError(f"Notification endpoint returned HTTP {int(exc.code)}.") from None
    except DispatchError:
        raise
    except Exception as exc:  # avoid reporting URL, response body, or driver text
        raise DispatchError(f"Notification delivery failed ({type(exc).__name__}).") from None


def _validate_state(state: Any, database: str) -> dict[str, Any]:
    if state is None:
        return {"schema_version": 1, "database": database, "active_alerts": {}}
    if (
        not isinstance(state, dict)
        or state.get("schema_version") != 1
        or state.get("database") != database
        or not isinstance(state.get("active_alerts"), dict)
    ):
        raise DispatchError("Alert state file has an unsupported schema or database target.")
    clean: dict[str, Any] = {"schema_version": 1, "database": database, "active_alerts": {}}
    for metric, entry in state["active_alerts"].items():
        if metric not in METRIC_SPECS or not isinstance(entry, dict):
            raise DispatchError("Alert state file contains an unsupported metric record.")
        severity = entry.get("severity")
        if severity not in {"warning", "critical"}:
            raise DispatchError("Alert state file contains an invalid severity.")
        first_seen = _parse_utc(entry.get("first_seen_at_utc"), f"state.{metric}.first_seen_at_utc")
        acknowledged_at = entry.get("acknowledged_at_utc")
        escalated_at = entry.get("escalated_at_utc")
        if acknowledged_at is not None:
            _parse_utc(acknowledged_at, f"state.{metric}.acknowledged_at_utc")
        if escalated_at is not None:
            _parse_utc(escalated_at, f"state.{metric}.escalated_at_utc")
        delivery_status = entry.get("last_delivery_status", "unknown")
        if delivery_status not in {"unknown", "pending", "delivery_failed", "delivery_configuration_missing", "delivered"}:
            raise DispatchError("Alert state file contains an invalid delivery status.")
        clean["active_alerts"][metric] = {
            "severity": severity,
            "first_seen_at_utc": first_seen.isoformat(),
            "acknowledged_at_utc": acknowledged_at,
            "escalated_at_utc": escalated_at,
            "last_delivery_status": delivery_status,
        }
    return clean


def _route_env_name(routing: dict[str, Any], key: str) -> str:
    name = routing.get(key)
    if not isinstance(name, str) or not _ENV_NAME.fullmatch(name):
        raise DispatchError(f"Approved policy routing.{key} must name an XACIONA_PG94_*_WEBHOOK_URL environment variable.")
    return name


def dispatch_alerts(
    monitoring_report: dict[str, Any],
    policy: dict[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    send_func: Callable[[str, dict[str, Any], int], int] | None = None,
    state: dict[str, Any] | None = None,
    now: datetime | None = None,
    dispatch: bool = False,
    acknowledgements: tuple[str, ...] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Plan/deliver notifications and return a sanitized result plus new state.

    Acknowledgements are explicit operator actions. Unacknowledged alerts are
    escalated once after the larger of their severity acknowledgement window
    and the approved escalation interval. The CLI persists sanitized local
    state on every invocation, including dry runs, so resolved alerts clear.
    """
    _validate_monitoring_report(monitoring_report)
    policy_ready, gaps = validate_policy(policy)
    if not policy_ready:
        raise DispatchError("Alert delivery is blocked because the monitoring policy is incomplete: " + ", ".join(gaps))

    env = os.environ if environ is None else environ
    sender = send_func or (lambda url, payload, timeout: _post_json(url, payload, timeout_seconds=timeout))
    current_time = now or _utc_now()
    if current_time.tzinfo is None or current_time.utcoffset() != timedelta(0):
        raise DispatchError("now must be a timezone-aware UTC datetime.")
    current_time = current_time.astimezone(timezone.utc)

    target_db = monitoring_report["target"]["database"]
    next_state = _validate_state(state, target_db)
    active = next_state["active_alerts"]
    alert_by_metric = {item["metric"]: item for item in monitoring_report["alerts"]}
    unknown_acknowledgements = sorted(set(acknowledgements) - set(METRIC_SPECS))
    if unknown_acknowledgements:
        raise DispatchError("Acknowledgement includes an unsupported metric name.")
    for metric in acknowledgements:
        if metric in active and metric in alert_by_metric:
            active[metric]["acknowledged_at_utc"] = current_time.isoformat()

    # Clear resolved alerts. Recovery state is reported without revealing any
    # recipient or endpoint details.
    resolved = sorted(set(active) - set(alert_by_metric))
    for metric in resolved:
        del active[metric]

    for metric, alert in alert_by_metric.items():
        previous = active.get(metric)
        if previous is None or (previous["severity"] == "warning" and alert["severity"] == "critical"):
            active[metric] = {
                "severity": alert["severity"],
                "first_seen_at_utc": current_time.isoformat(),
                "acknowledged_at_utc": None,
                "escalated_at_utc": None,
                "last_delivery_status": "pending",
            }
        elif previous["severity"] == "critical" and alert["severity"] == "warning":
            # A de-escalation remains the same active incident, but a new
            # warning severity must not reset the original acknowledgement.
            previous["severity"] = "warning"

    routing = policy["routing"]
    delivery_mode = routing.get("delivery_mode")
    escalation_policy = policy["escalation"]
    timeout = routing.get("timeout_seconds", 8)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 30:
        raise DispatchError("routing.timeout_seconds must be an integer between 1 and 30.")

    plans: list[dict[str, Any]] = []
    if delivery_mode == "manual_operator":
        if dispatch:
            raise DispatchError("The approved policy selects manual_operator delivery; no network notification will be sent.")
        plans = [
            {"kind": "initial", "severity": severity, "metrics": sorted(a["metric"] for a in monitoring_report["alerts"] if a["severity"] == severity), "status": "manual_operator_review_required"}
            for severity in ("warning", "critical")
            if any(a["severity"] == severity for a in monitoring_report["alerts"])
        ]
        result = {
            "report_version": 1, "phase": "PG-9.4.2", "mode": "alert_dispatch",
            "status": "manual_operator_review_required" if plans else "no_active_alerts",
            "dispatch_requested": bool(dispatch), "notifications": plans,
            "resolved_metrics": resolved, "acknowledged_metrics": sorted(set(acknowledgements) & set(active)),
            "safety": {"postgresql_connection_opened": False, "database_writes_performed": False,
                       "configuration_changed": False, "service_control_performed": False,
                       "credentials_or_keys_accessed": False, "sqlite_source_accessed": False,
                       "production_cutover_authorized": False},
        }
        return result, next_state

    if delivery_mode != "https_webhook":
        raise DispatchError("routing.delivery_mode must be manual_operator or https_webhook.")

    route_keys = {
        "warning": "warning_webhook_env",
        "critical": "critical_webhook_env",
        "escalation": "escalation_webhook_env",
    }
    routes: dict[str, tuple[str, str]] = {}
    for route_kind, field in route_keys.items():
        env_name = _route_env_name(routing, field)
        url = env.get(env_name, "")
        if url:
            _validate_webhook_url(url)
        routes[route_kind] = (env_name, url)

    if dispatch:
        for metric, alert in alert_by_metric.items():
            record = active[metric]
            if record["last_delivery_status"] in {"pending", "delivery_failed", "delivery_configuration_missing"}:
                route_kind = alert["severity"]
                env_name, url = routes[route_kind]
                if not url:
                    record["last_delivery_status"] = "delivery_configuration_missing"
                    plans.append({"kind": "initial", "severity": route_kind, "metrics": [metric], "status": "delivery_configuration_missing", "route_env_name": env_name})
                    continue
                payload = {
                    "source": "XACIONA PostgreSQL monitoring",
                    "phase": "PG-9.4.2",
                    "event_type": "alert",
                    "environment": "staging",
                    "database": target_db,
                    "generated_at_utc": monitoring_report.get("generated_at_utc"),
                    "severity": route_kind,
                    "alert": {
                        "metric": metric,
                        "observed_value": alert["observed_value"],
                        "threshold": alert["threshold"],
                        "unit": alert["unit"],
                    },
                }
                try:
                    status_code = sender(url, payload, timeout)
                    if not 200 <= int(status_code) < 300:
                        raise DispatchError(f"Notification endpoint returned HTTP {int(status_code)}.")
                    record["last_delivery_status"] = "delivered"
                    plans.append({"kind": "initial", "severity": route_kind, "metrics": [metric], "status": "delivered", "http_status": int(status_code), "route_env_name": env_name})
                except Exception as exc:
                    record["last_delivery_status"] = "delivery_failed"
                    plans.append({"kind": "initial", "severity": route_kind, "metrics": [metric], "status": "delivery_failed", "error_type": type(exc).__name__, "route_env_name": env_name})

            record = active[metric]
            if record["acknowledged_at_utc"] is None and record["escalated_at_utc"] is None:
                ack_field = "warning_ack_minutes" if alert["severity"] == "warning" else "critical_ack_minutes"
                ack_minutes = escalation_policy[ack_field]
                escalation_minutes = escalation_policy["escalate_after_minutes"]
                due_minutes = max(int(ack_minutes), int(escalation_minutes))
                first_seen = _parse_utc(record["first_seen_at_utc"], f"state.{metric}.first_seen_at_utc")
                if current_time - first_seen >= timedelta(minutes=due_minutes):
                    env_name, url = routes["escalation"]
                    if not url:
                        plans.append({"kind": "escalation", "severity": alert["severity"], "metrics": [metric], "status": "escalation_configuration_missing", "route_env_name": env_name})
                    else:
                        payload = {
                            "source": "XACIONA PostgreSQL monitoring", "phase": "PG-9.4.2",
                            "event_type": "escalation", "environment": "staging", "database": target_db,
                            "severity": alert["severity"], "metric": metric,
                            "unacknowledged_minutes": int((current_time - first_seen).total_seconds() // 60),
                            "escalate_to": escalation_policy["escalate_to"],
                        }
                        if dispatch:
                            try:
                                status_code = sender(url, payload, timeout)
                                if not 200 <= int(status_code) < 300:
                                    raise DispatchError(f"Notification endpoint returned HTTP {int(status_code)}.")
                                record["escalated_at_utc"] = current_time.isoformat()
                                plans.append({"kind": "escalation", "severity": alert["severity"], "metrics": [metric], "status": "delivered", "http_status": int(status_code), "route_env_name": env_name})
                            except Exception as exc:
                                plans.append({"kind": "escalation", "severity": alert["severity"], "metrics": [metric], "status": "delivery_failed", "error_type": type(exc).__name__, "route_env_name": env_name})
                        else:
                            plans.append({"kind": "escalation", "severity": alert["severity"], "metrics": [metric], "status": "dry_run_ready", "route_env_name": env_name})

    else:
        for metric, alert in alert_by_metric.items():
            record = active[metric]
            if record["last_delivery_status"] in {"pending", "delivery_failed", "delivery_configuration_missing"}:
                route_env_name, route_url = routes[alert["severity"]]
                plans.append({
                    "kind": "initial", "severity": alert["severity"], "metrics": [metric],
                    "status": "dry_run_ready" if route_url else "delivery_configuration_missing",
                    "route_env_name": route_env_name,
                })
            if record["acknowledged_at_utc"] is None and record["escalated_at_utc"] is None:
                ack_field = "warning_ack_minutes" if alert["severity"] == "warning" else "critical_ack_minutes"
                due_minutes = max(int(escalation_policy[ack_field]), int(escalation_policy["escalate_after_minutes"]))
                first_seen = _parse_utc(record["first_seen_at_utc"], f"state.{metric}.first_seen_at_utc")
                if current_time - first_seen >= timedelta(minutes=due_minutes):
                    escalation_env_name, escalation_url = routes["escalation"]
                    plans.append({
                        "kind": "escalation", "severity": alert["severity"], "metrics": [metric],
                        "status": "dry_run_ready" if escalation_url else "escalation_configuration_missing",
                        "route_env_name": escalation_env_name,
                    })

    failures = any(item["status"] in {"delivery_failed", "delivery_configuration_missing", "escalation_configuration_missing"} for item in plans)
    result_status = (
        "delivery_failed" if failures and dispatch
        else "configuration_incomplete" if failures
        else "delivered" if dispatch and plans
        else "dry_run_ready" if plans
        else "active_no_new_notifications" if alert_by_metric
        else "no_active_alerts"
    )
    result = {
        "report_version": 1,
        "phase": "PG-9.4.2",
        "mode": "alert_dispatch",
        "generated_at_utc": current_time.isoformat(),
        "status": result_status,
        "dispatch_requested": bool(dispatch),
        "notifications": plans,
        "resolved_metrics": resolved,
        "acknowledged_metrics": sorted(set(acknowledgements) & set(active)),
        "unacknowledged_metrics": sorted(metric for metric, entry in active.items() if entry["acknowledged_at_utc"] is None),
        "safety": {
            "postgresql_connection_opened": False,
            "database_writes_performed": False,
            "configuration_changed": False,
            "service_control_performed": False,
            "credentials_or_keys_accessed": False,
            "sqlite_source_accessed": False,
            "production_cutover_authorized": False,
        },
    }
    return result, next_state


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise DispatchError("Refusing to write an alert report/state through a symbolic link.")
    temporary = path.with_suffix(path.suffix + ".tmp")
    if temporary.is_symlink():
        raise DispatchError("Refusing to write through a temporary symbolic link.")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--monitoring-report", required=True, type=Path)
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--state-file", required=True, type=Path)
    parser.add_argument("--output-report", required=True, type=Path)
    parser.add_argument("--dispatch", action="store_true", help="Actually POST approved alerts to the configured HTTPS routes.")
    parser.add_argument("--ack-metric", action="append", default=[], help="Acknowledge one active metric; may be repeated.")
    args = parser.parse_args(argv)
    try:
        inputs = {args.monitoring_report.resolve(), args.policy.resolve()}
        outputs = {args.state_file.resolve(), args.output_report.resolve()}
        if len(outputs) != 2 or inputs.intersection(outputs):
            raise DispatchError("Output paths must be distinct and must not overwrite input evidence or policy.")
        report = _load_json(args.monitoring_report, "PG-9.4.2 monitoring report")
        policy = _load_json(args.policy, "PG-9.4.2 policy")
        state = _load_json(args.state_file, "PG-9.4.2 alert state") if args.state_file.exists() else None
        result, next_state = dispatch_alerts(
            report, policy, state=state, dispatch=args.dispatch,
            acknowledgements=tuple(args.ack_metric),
        )
        _write_json(args.output_report, result)
        # Persist resolved/active state even after a dry run so recovery and
        # subsequent dispatch attempts do not replay stale incidents.
        _write_json(args.state_file, next_state)
    except (DispatchError, MonitoringError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"phase": "PG-9.4.2", "status": "blocked", "error": str(exc) if isinstance(exc, DispatchError) else type(exc).__name__}, indent=2), file=sys.stderr)
        return 2
    print(json.dumps({
        "phase": result["phase"], "status": result["status"],
        "notifications": result["notifications"], "report": str(args.output_report),
    }, indent=2))
    return 1 if result["status"] in {"delivery_failed", "configuration_incomplete"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
