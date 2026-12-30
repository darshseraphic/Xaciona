from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts.database import pg94_monitoring as monitoring


def _inventory() -> dict:
    return {
        "phase": "PG-9.4.1",
        "status": "inventory_complete",
        "target": {"host_class": "loopback", "database": "xaciona_pg42_test", "role": "xaciona_app"},
        "safety": {
            "transactions_confirmed_read_only": True,
            "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False,
            "service_restart_performed": False,
            "credentials_rotated": False,
            "sqlite_source_modified": False,
            "source_key_files_modified": False,
            "production_cutover_authorized": False,
        },
        "database": {
            "server": {"max_connections": 100},
            "activity": {
                "cluster_client_connections": 50,
                "oldest_open_transaction_seconds": 30,
                "oldest_active_query_seconds": 5,
            },
            "lock_waits": {"ungranted_locks_in_current_database": 0},
            "database_counters": {"deadlocks_since_stats_reset": 0},
        },
        "pool": {
            "configuration": {"maximum_size": 10},
            "pool_stats": {"pool_size": 5, "pool_available": 3, "requests_waiting": 0},
            "application_metrics": {
                "queries": {"duration_ms_max": 42.0},
                "checkouts": {"failures": 0},
            },
            "reconnect_failure_events": 0,
        },
        "storage_volumes": [
            {"label": "postgresql_data", "available": True, "free_percent": 60.0},
            {"label": "xaciona_data_and_durable_files", "available": True, "free_percent": 55.0},
            {"label": "backup_workspace", "available": True, "free_percent": 70.0},
        ],
    }


def _approved_policy() -> dict:
    thresholds = {}
    for name, spec in monitoring.METRIC_SPECS.items():
        if spec["direction"] == "above":
            warning, critical = 80, 95
        else:
            warning, critical = 20, 10
        thresholds[name] = {
            "warning": warning,
            "critical": critical,
            "unit": spec["unit"],
            "direction": spec["direction"],
        }
    return {
        "schema_version": 1,
        "phase": "PG-9.4.2",
        "approval": {
            "status": "approved",
            "policy_owner": "Operations",
            "approved_by": "Change Board",
            "approved_at_utc": "2026-12-28T12:00:00Z",
            "on_call_group": "DB Operations",
            "incident_authority": "Incident Commander",
            "alert_recipients": ["ops@example.invalid"],
        },
        "escalation": {
            "warning_ack_minutes": 30,
            "critical_ack_minutes": 10,
            "escalate_after_minutes": 15,
            "escalate_to": ["DB Operations Lead"],
        },
        "routing": {"delivery_mode": "manual_operator"},
        "thresholds": thresholds,
    }


def test_policy_template_is_draft_and_requires_operator_approval():
    path = Path("docs/templates/PG-9.4.2-monitoring-policy.template.json")
    template = json.loads(path.read_text(encoding="utf-8"))
    ready, gaps = monitoring.validate_policy(template)
    assert ready is False
    assert "approval.status" in gaps
    assert "approval.policy_owner" in gaps
    assert all(value["warning"] is None and value["critical"] is None for value in template["thresholds"].values())


def test_inventory_requires_read_only_accepted_staging_evidence():
    report = _inventory()
    monitoring.validate_inventory_report(report)

    report["safety"]["application_data_writes_performed"] = True
    with pytest.raises(monitoring.MonitoringError, match="read-only loopback staging report"):
        monitoring.validate_inventory_report(report)


def test_inventory_rejects_non_test_database_and_wrong_role():
    report = _inventory()
    report["target"]["database"] = "xaciona"
    with pytest.raises(monitoring.MonitoringError):
        monitoring.validate_inventory_report(report)

    report = _inventory()
    report["target"]["role"] = "postgres"
    with pytest.raises(monitoring.MonitoringError):
        monitoring.validate_inventory_report(report)


def test_extract_metrics_uses_only_sanitized_allowlisted_fields():
    metrics = monitoring.extract_metrics(_inventory())
    assert metrics["connection_utilization_percent"] == 50.0
    assert metrics["pool_utilization_percent"] == 20.0
    assert metrics["pool_requests_waiting"] == 0
    assert metrics["postgresql_data_free_percent"] == 60.0
    assert metrics["application_query_max_duration_ms"] == 42.0


def test_approved_policy_evaluates_normal_metrics_without_delivery():
    result = monitoring.evaluate_monitoring(_inventory(), _approved_policy(), source_report_name="inventory.json")
    assert result["status"] == "normal"
    assert result["alerts"] == []
    assert result["alerts_delivered"] is False
    assert result["safety"]["postgresql_connection_opened"] is False
    assert result["safety"]["database_writes_performed"] is False


def test_warning_and_critical_findings_are_classified():
    inventory = _inventory()
    inventory["database"]["activity"]["cluster_client_connections"] = 96
    inventory["database"]["activity"]["oldest_open_transaction_seconds"] = 81
    result = monitoring.evaluate_monitoring(inventory, _approved_policy(), source_report_name="inventory.json")
    severities = {alert["metric"]: alert["severity"] for alert in result["alerts"]}
    assert result["status"] == "critical"
    assert severities["connection_utilization_percent"] == "critical"
    assert severities["oldest_open_transaction_seconds"] == "warning"
    assert all(alert["delivery_status"] == "not_sent_operator_review_required" for alert in result["alerts"])


def test_low_free_space_uses_inverse_threshold_direction():
    inventory = _inventory()
    inventory["storage_volumes"][0]["free_percent"] = 9
    result = monitoring.evaluate_monitoring(inventory, _approved_policy(), source_report_name="inventory.json")
    alert = next(item for item in result["alerts"] if item["metric"] == "postgresql_data_free_percent")
    assert alert["severity"] == "critical"


def test_policy_incomplete_never_uses_unapproved_defaults():
    policy = _approved_policy()
    policy["approval"]["status"] = "draft"
    result = monitoring.evaluate_monitoring(_inventory(), policy, source_report_name="inventory.json")
    assert result["status"] == "policy_incomplete"
    assert result["alerts"] == []
    assert result["policy_approved"] is False


def test_policy_rejects_invalid_threshold_order_and_non_utc_approval():
    policy = _approved_policy()
    policy["thresholds"]["connection_utilization_percent"]["warning"] = 98
    policy["thresholds"]["connection_utilization_percent"]["critical"] = 95
    policy["approval"]["approved_at_utc"] = "2026-12-28T12:00:00+05:30"
    ready, gaps = monitoring.validate_policy(policy)
    assert ready is False
    assert "thresholds.connection_utilization_percent.critical_must_exceed_warning" in gaps
    assert "approval.approved_at_utc_must_be_utc" in gaps


def test_missing_metrics_is_not_reported_as_healthy():
    inventory = _inventory()
    inventory["storage_volumes"] = inventory["storage_volumes"][:2]
    result = monitoring.evaluate_monitoring(inventory, _approved_policy(), source_report_name="inventory.json")
    assert result["status"] == "data_incomplete"
    assert "backup_workspace_free_percent" in result["missing_metrics"]


def test_monitoring_output_does_not_echo_policy_contacts_or_full_paths():
    result = monitoring.evaluate_monitoring(_inventory(), _approved_policy(), source_report_name=r"C:\private\path\inventory.json")
    encoded = json.dumps(result)
    assert "ops@example.invalid" not in encoded
    assert "C:\\private" not in encoded
    assert result["source_inventory_report"] == "inventory.json"


def test_policy_rejects_negative_thresholds():
    policy = _approved_policy()
    policy["thresholds"]["lock_waits"]["warning"] = -1
    ready, gaps = monitoring.validate_policy(policy)
    assert ready is False
    assert "thresholds.lock_waits.threshold_must_be_non_negative" in gaps


def test_out_of_range_inventory_metrics_are_unavailable_not_healthy():
    inventory = _inventory()
    inventory["storage_volumes"][0]["free_percent"] = 140
    result = monitoring.evaluate_monitoring(inventory, _approved_policy(), source_report_name="inventory.json")
    assert result["status"] == "data_incomplete"
    assert "postgresql_data_free_percent" in result["missing_metrics"]



def test_pool_utilization_rejects_pool_size_above_configured_maximum():
    inventory = _inventory()
    inventory["pool"]["pool_stats"].update({"pool_size": 12, "pool_available": 7})
    result = monitoring.extract_metrics(inventory)
    assert result["pool_utilization_percent"] is None
