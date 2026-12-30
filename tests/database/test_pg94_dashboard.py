from __future__ import annotations

from scripts.database import pg94_dashboard as dashboard
from scripts.database import pg94_monitoring as monitoring


def _reports():
    inventory = {
        "phase": "PG-9.4.1", "status": "inventory_complete",
        "target": {"host_class": "loopback", "database": "xaciona_pg42_test", "role": "xaciona_app"},
        "safety": {
            "transactions_confirmed_read_only": True, "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False, "service_restart_performed": False,
            "credentials_rotated": False, "sqlite_source_modified": False,
            "source_key_files_modified": False, "production_cutover_authorized": False,
        },
        "database": {
            "server": {"max_connections": 100},
            "activity": {"cluster_client_connections": 96, "oldest_open_transaction_seconds": 4, "oldest_active_query_seconds": 2},
            "lock_waits": {"ungranted_locks_in_current_database": 0},
            "database_counters": {"deadlocks_since_stats_reset": 0},
        },
        "pool": {
            "configuration": {"maximum_size": 10},
            "pool_stats": {"pool_size": 10, "pool_available": 0, "requests_waiting": 0},
            "application_metrics": {"queries": {"duration_ms_max": 20}, "checkouts": {"failures": 0}},
            "reconnect_failure_events": 0,
        },
        "storage_volumes": [
            {"label": "postgresql_data", "available": True, "free_percent": 50},
            {"label": "xaciona_data_and_durable_files", "available": True, "free_percent": 50},
            {"label": "backup_workspace", "available": True, "free_percent": 50},
        ],
    }
    thresholds = {}
    for name, spec in monitoring.METRIC_SPECS.items():
        warning, critical = (20, 10) if spec["direction"] == "below" else (80, 95)
        thresholds[name] = {"warning": warning, "critical": critical, "unit": spec["unit"], "direction": spec["direction"]}
    policy = {
        "schema_version": 1, "phase": "PG-9.4.2",
        "approval": {"status": "approved", "policy_owner": "Operations", "approved_by": "Board", "approved_at_utc": "2026-12-28T12:00:00Z", "on_call_group": "On Call", "incident_authority": "Incident Commander", "alert_recipients": ["ops-role"]},
        "escalation": {"warning_ack_minutes": 30, "critical_ack_minutes": 10, "escalate_after_minutes": 15, "escalate_to": ["incident-commander"]},
        "routing": {"delivery_mode": "manual_operator"}, "thresholds": thresholds,
    }
    return monitoring.evaluate_monitoring(inventory, policy, source_report_name="inventory.json")


def test_dashboard_is_static_self_contained_and_escapes_untrusted_values():
    report = _reports()
    # Keep the validation-safe target and inject hostile text only into display metadata.
    report["generated_at_utc"] = "<img src=x onerror=alert(1)>"
    rendered = dashboard.render_dashboard(report)
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;img" in rendered
    assert "<script" not in rendered.lower()
    assert "http://" not in rendered and "https://" not in rendered
    assert "Content-Security-Policy" in rendered
    assert "Static snapshot; not a live dashboard" in rendered


def test_dashboard_omits_recipient_and_webhook_details():
    report = _reports()
    dispatch_report = {
        "phase": "PG-9.4.2", "mode": "alert_dispatch", "status": "delivered",
        "notifications": [{"kind": "initial", "severity": "critical", "metrics": ["connection_utilization_percent"], "status": "delivered", "route_env_name": "XACIONA_PG94_CRITICAL_WEBHOOK_URL", "http_status": 202}],
        "safety": {"postgresql_connection_opened": False, "database_writes_performed": False, "configuration_changed": False, "service_control_performed": False, "credentials_or_keys_accessed": False, "sqlite_source_accessed": False, "production_cutover_authorized": False},
    }
    rendered = dashboard.render_dashboard(report, dispatch_report)
    assert "delivered notifications: 1" in rendered
    assert "alerts.example.invalid" not in rendered
    assert "operations@example.com" not in rendered
