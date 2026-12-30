"""Build a self-contained, static HTML dashboard from sanitized PG-9.4.2 reports.

The dashboard embeds no scripts, external assets, recipient details, webhook
URLs, database credentials, SQL text, user data, or machine-specific paths.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from typing import Any

from scripts.database.pg94_alert_dispatch import DispatchError, _validate_monitoring_report
from scripts.database.pg94_monitoring import _load_json


class DashboardError(RuntimeError):
    """Safe-to-report dashboard generation error."""


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _validate_dispatch_report(report: dict[str, Any] | None) -> None:
    if report is None:
        return
    if report.get("phase") != "PG-9.4.2" or report.get("mode") != "alert_dispatch":
        raise DashboardError("Optional notification report is not a PG-9.4.2 alert-dispatch report.")
    if report.get("status") not in {"delivered", "delivery_failed", "dry_run_ready", "no_active_alerts", "active_no_new_notifications", "manual_operator_review_required", "configuration_incomplete"}:
        raise DashboardError("Optional notification report has an unsupported overall status.")
    safety = report.get("safety")
    if not isinstance(safety, dict) or any(safety.get(key) is not False for key in (
        "postgresql_connection_opened", "database_writes_performed", "configuration_changed",
        "service_control_performed", "credentials_or_keys_accessed", "sqlite_source_accessed",
        "production_cutover_authorized",
    )):
        raise DashboardError("Optional notification report safety attestations are missing or unsafe.")
    if not isinstance(report.get("notifications"), list):
        raise DashboardError("Optional notification report has an invalid notifications collection.")
    for item in report["notifications"]:
        if not isinstance(item, dict) or item.get("status") not in {
            "delivered", "dry_run_ready", "delivery_failed", "delivery_configuration_missing",
            "escalation_configuration_missing", "manual_operator_review_required",
        }:
            raise DashboardError("Optional notification report contains an unsupported notification status.")
        if not isinstance(item.get("metrics"), list) or any(metric not in {
            "connection_utilization_percent", "pool_utilization_percent", "pool_requests_waiting",
            "lock_waits", "oldest_open_transaction_seconds", "oldest_active_query_seconds",
            "deadlocks_since_stats_reset", "postgresql_data_free_percent", "xaciona_data_free_percent",
            "backup_workspace_free_percent", "application_query_max_duration_ms",
            "pool_checkout_failures", "pool_reconnect_failure_events",
        } for metric in item["metrics"]):
            raise DashboardError("Optional notification report includes unsupported metric references.")


def render_dashboard(monitoring_report: dict[str, Any], dispatch_report: dict[str, Any] | None = None) -> str:
    _validate_monitoring_report(monitoring_report)
    _validate_dispatch_report(dispatch_report)

    status = monitoring_report["status"]
    database = monitoring_report["target"]["database"]
    generated = monitoring_report.get("generated_at_utc", "unknown")
    alerts = monitoring_report["alerts"]
    metrics = monitoring_report["metrics"]
    status_label = _escape(status.replace("_", " ").title())

    metric_rows = []
    for name in sorted(metrics):
        item = metrics[name]
        value = item.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
            value_label = f"{value:g}"
        else:
            value_label = "Unavailable"
        metric_rows.append(
            "<tr>"
            f"<th scope=\"row\">{_escape(name.replace('_', ' '))}</th>"
            f"<td>{_escape(value_label)}</td>"
            f"<td>{_escape(item.get('unit', ''))}</td>"
            f"<td><span class=\"state\">{_escape(item.get('status', 'not_evaluated'))}</span></td>"
            "</tr>"
        )

    alert_rows = []
    for item in alerts:
        alert_rows.append(
            "<tr>"
            f"<td>{_escape(item.get('severity', 'unknown'))}</td>"
            f"<th scope=\"row\">{_escape(item.get('metric', 'unknown'))}</th>"
            f"<td>{_escape(item.get('observed_value', ''))}</td>"
            f"<td>{_escape(item.get('threshold', ''))}</td>"
            f"<td>{_escape(item.get('unit', ''))}</td>"
            "</tr>"
        )
    if not alert_rows:
        alert_rows.append('<tr><td colspan="5">No active threshold alerts.</td></tr>')

    dispatch_summary = "Notification dispatch has not been run."
    if dispatch_report is not None:
        statuses = [item.get("status", "unknown") for item in dispatch_report["notifications"]]
        delivered = statuses.count("delivered")
        failed = sum(status in {"delivery_failed", "delivery_configuration_missing", "escalation_configuration_missing"} for status in statuses)
        dispatch_summary = (
            f"Dispatch status: {_escape(dispatch_report.get('status', 'unknown'))}; "
            f"delivered notifications: {delivered}; delivery/configuration failures: {failed}."
        )

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>XACIONA PostgreSQL Monitoring</title>
<style>
:root {{ color-scheme: light dark; font-family: system-ui, sans-serif; }}
body {{ margin: 2rem auto; padding: 0 1rem; max-width: 1100px; line-height: 1.5; }}
header, section {{ border: 1px solid #8886; border-radius: .6rem; padding: 1rem 1.25rem; margin-bottom: 1rem; }}
.summary {{ display: flex; gap: 1rem; flex-wrap: wrap; align-items: baseline; }}
.badge {{ border: 1px solid currentColor; border-radius: 999px; padding: .2rem .7rem; font-weight: 700; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border-bottom: 1px solid #8886; padding: .55rem; text-align: left; }}
th {{ font-weight: 650; }}
small {{ opacity: .8; }}
</style>
</head>
<body>
<header>
<h1>XACIONA PostgreSQL monitoring</h1>
<div class="summary"><strong>Staging database:</strong> <code>{_escape(database)}</code> <span class="badge">{status_label}</span></div>
<p><small>Generated at (UTC): {_escape(generated)}. Static snapshot; not a live dashboard.</small></p>
</header>
<section>
<h2>Active alerts ({len(alerts)})</h2>
<table><thead><tr><th>Severity</th><th>Metric</th><th>Observed</th><th>Threshold</th><th>Unit</th></tr></thead>
<tbody>{''.join(alert_rows)}</tbody></table>
</section>
<section>
<h2>Metrics</h2>
<table><thead><tr><th>Metric</th><th>Value</th><th>Unit</th><th>Status</th></tr></thead>
<tbody>{''.join(metric_rows)}</tbody></table>
</section>
<section>
<h2>Notification delivery</h2>
<p>{dispatch_summary}</p>
<p><small>Recipients and endpoint details are intentionally omitted.</small></p>
</section>
<footer><small>PG-9.4.2 report viewer. Production cutover is not authorized by this report.</small></footer>
</body>
</html>
"""
    return html_doc


def write_dashboard(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise DashboardError("Refusing to write the dashboard through a symbolic link.")
    temporary = path.with_suffix(path.suffix + ".tmp")
    if temporary.is_symlink():
        raise DashboardError("Refusing to write through a temporary symbolic link.")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--monitoring-report", required=True, type=Path)
    parser.add_argument("--dispatch-report", type=Path)
    parser.add_argument("--output-html", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        input_paths = {args.monitoring_report.resolve()}
        if args.dispatch_report:
            input_paths.add(args.dispatch_report.resolve())
        if args.output_html.resolve() in input_paths:
            raise DashboardError("Dashboard output must not overwrite an input report.")
        monitoring_report = _load_json(args.monitoring_report, "PG-9.4.2 monitoring report")
        dispatch_report = _load_json(args.dispatch_report, "PG-9.4.2 dispatch report") if args.dispatch_report else None
        dashboard = render_dashboard(monitoring_report, dispatch_report)
        write_dashboard(args.output_html, dashboard)
    except (DashboardError, DispatchError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"phase": "PG-9.4.2", "status": "blocked", "error": str(exc) if isinstance(exc, DashboardError) else type(exc).__name__}, indent=2), file=sys.stderr)
        return 2
    print(json.dumps({"phase": "PG-9.4.2", "status": "generated", "dashboard": str(args.output_html)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
