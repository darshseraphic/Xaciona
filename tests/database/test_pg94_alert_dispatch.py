from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from scripts.database import pg94_alert_dispatch as dispatch
from scripts.database import pg94_monitoring as monitoring


def _inventory():
    return {
        "phase": "PG-9.4.1", "status": "inventory_complete",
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
            "activity": {"cluster_client_connections": 96, "oldest_open_transaction_seconds": 0, "oldest_active_query_seconds": 0},
            "lock_waits": {"ungranted_locks_in_current_database": 0},
            "database_counters": {"deadlocks_since_stats_reset": 0},
        },
        "pool": {
            "configuration": {"maximum_size": 10},
            "pool_stats": {"pool_size": 10, "pool_available": 0, "requests_waiting": 0},
            "application_metrics": {"queries": {"duration_ms_max": 1}, "checkouts": {"failures": 0}},
            "reconnect_failure_events": 0,
        },
        "storage_volumes": [
            {"label": "postgresql_data", "available": True, "free_percent": 50},
            {"label": "xaciona_data_and_durable_files", "available": True, "free_percent": 50},
            {"label": "backup_workspace", "available": True, "free_percent": 50},
        ],
    }


def _policy():
    thresholds = {}
    for name, spec in monitoring.METRIC_SPECS.items():
        warning, critical = (20, 10) if spec["direction"] == "below" else (80, 95)
        thresholds[name] = {"warning": warning, "critical": critical, "unit": spec["unit"], "direction": spec["direction"]}
    return {
        "schema_version": 1, "phase": "PG-9.4.2",
        "approval": {
            "status": "approved", "policy_owner": "DB Operations", "approved_by": "Change Board",
            "approved_at_utc": "2026-12-28T12:00:00Z", "on_call_group": "Primary On Call",
            "incident_authority": "Incident Commander", "alert_recipients": ["operations-role-ref"],
        },
        "escalation": {
            "warning_ack_minutes": 30, "critical_ack_minutes": 10,
            "escalate_after_minutes": 15, "escalate_to": ["Incident Commander"],
        },
        "routing": {
            "delivery_mode": "https_webhook",
            "warning_webhook_env": "XACIONA_PG94_WARNING_WEBHOOK_URL",
            "critical_webhook_env": "XACIONA_PG94_CRITICAL_WEBHOOK_URL",
            "escalation_webhook_env": "XACIONA_PG94_ESCALATION_WEBHOOK_URL",
            "timeout_seconds": 5,
        },
        "thresholds": thresholds,
    }


def _report():
    policy = _policy()
    return monitoring.evaluate_monitoring(_inventory(), policy, source_report_name="inventory.json")


def _urls():
    return {
        "XACIONA_PG94_WARNING_WEBHOOK_URL": "https://alerts.example.invalid/warning/token",
        "XACIONA_PG94_CRITICAL_WEBHOOK_URL": "https://alerts.example.invalid/critical/token",
        "XACIONA_PG94_ESCALATION_WEBHOOK_URL": "https://alerts.example.invalid/escalation/token",
    }


def test_webhook_policy_is_approved_only_with_named_environment_routes():
    policy = _policy()
    assert monitoring.validate_policy(policy) == (True, [])
    policy["routing"]["warning_webhook_env"] = "https://secret.example.invalid/token"
    ready, gaps = monitoring.validate_policy(policy)
    assert ready is False
    assert "routing.warning_webhook_env" in gaps


def test_dry_run_does_not_call_sender_or_persist_delivery_state():
    calls = []
    result, state = dispatch.dispatch_alerts(
        _report(), _policy(), environ=_urls(), send_func=lambda *args: calls.append(args) or 204,
        now=datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc), dispatch=False,
    )
    assert calls == []
    assert result["status"] == "dry_run_ready"
    assert all(item["status"] == "dry_run_ready" for item in result["notifications"])
    assert state["active_alerts"]
    assert "token" not in str(result)


def test_explicit_dispatch_sends_sanitized_payload_and_hides_webhook_url():
    calls = []
    result, state = dispatch.dispatch_alerts(
        _report(), _policy(), environ=_urls(),
        send_func=lambda url, payload, timeout: calls.append((url, payload, timeout)) or 202,
        now=datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc), dispatch=True,
    )
    assert result["status"] == "delivered"
    assert calls
    assert all(payload["database"] == "xaciona_pg42_test" for _, payload, _ in calls)
    assert all("token" not in str(payload) and "recipient" not in payload for _, payload, _ in calls)
    assert "alerts.example.invalid" not in str(result)
    assert all(entry["last_delivery_status"] == "delivered" for entry in state["active_alerts"].values())


def test_unacknowledged_alert_escalates_after_approved_ack_window():
    calls = []
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    report = _report()
    _, state = dispatch.dispatch_alerts(
        report, _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        now=t0, dispatch=True,
    )
    result, state2 = dispatch.dispatch_alerts(
        report, _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        state=state, now=t0 + timedelta(minutes=31), dispatch=True,
    )
    assert any(item.get("event_type") == "escalation" for item in calls)
    assert any(item["kind"] == "escalation" and item["status"] == "delivered" for item in result["notifications"])
    assert all(entry["escalated_at_utc"] is not None for entry in state2["active_alerts"].values())


def test_acknowledgement_prevents_escalation():
    calls = []
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    report = _report()
    _, state = dispatch.dispatch_alerts(
        report, _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        now=t0, dispatch=True,
    )
    state = deepcopy(state)
    active_metric = sorted(state["active_alerts"])[0]
    result, next_state = dispatch.dispatch_alerts(
        report, _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        state=state, now=t0 + timedelta(minutes=60), dispatch=True,
        acknowledgements=(active_metric,),
    )
    assert active_metric in result["acknowledged_metrics"]
    assert next_state["active_alerts"][active_metric]["acknowledged_at_utc"] is not None
    assert not any(item.get("event_type") == "escalation" and item.get("metric") == active_metric for item in calls)


def test_failed_notification_is_retried_on_next_dispatch():
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    report = _report()
    failed, state = dispatch.dispatch_alerts(
        report, _policy(), environ=_urls(), send_func=lambda *args: 503,
        now=t0, dispatch=True,
    )
    assert failed["status"] == "delivery_failed"
    retried, state2 = dispatch.dispatch_alerts(
        report, _policy(), environ=_urls(), send_func=lambda *args: 204,
        state=state, now=t0 + timedelta(minutes=1), dispatch=True,
    )
    assert retried["status"] == "delivered"
    assert all(entry["last_delivery_status"] == "delivered" for entry in state2["active_alerts"].values())


def test_invalid_or_manual_routes_never_send():
    with pytest.raises(dispatch.DispatchError, match="HTTPS"):
        dispatch._validate_webhook_url("http://alerts.example.invalid/hook")
    policy = _policy()
    policy["routing"] = {"delivery_mode": "manual_operator"}
    with pytest.raises(dispatch.DispatchError, match="manual_operator"):
        dispatch.dispatch_alerts(_report(), policy, dispatch=True)


def test_monitoring_report_with_unsafe_safety_flags_is_rejected():
    report = _report()
    report["safety"]["sqlite_source_accessed"] = True
    with pytest.raises(dispatch.DispatchError, match="safety"):
        dispatch.dispatch_alerts(report, _policy(), dispatch=False)


def test_state_for_another_database_is_rejected():
    state = {"schema_version": 1, "database": "xaciona_pg_other_test", "active_alerts": {}}
    with pytest.raises(dispatch.DispatchError, match="state file"):
        dispatch.dispatch_alerts(_report(), _policy(), state=state)


def test_missing_webhook_environment_values_are_reported_without_network_access():
    result, _state = dispatch.dispatch_alerts(
        _report(), _policy(), environ={},
        send_func=lambda *args: pytest.fail("dry-run must not call sender"),
        now=datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc), dispatch=False,
    )
    assert result["status"] == "configuration_incomplete"
    assert all(item["status"] == "delivery_configuration_missing" for item in result["notifications"])


def test_resolved_alerts_are_removed_from_the_state():
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    first, state = dispatch.dispatch_alerts(
        _report(), _policy(), environ=_urls(), send_func=lambda *args: 200,
        now=t0, dispatch=True,
    )
    recovered_inventory = _inventory()
    recovered_inventory["database"]["activity"]["cluster_client_connections"] = 5
    recovered_inventory["pool"]["pool_stats"]["pool_size"] = 2
    recovered_inventory["pool"]["pool_stats"]["pool_available"] = 2
    recovered = monitoring.evaluate_monitoring(recovered_inventory, _policy(), source_report_name="inventory.json")
    result, next_state = dispatch.dispatch_alerts(
        recovered, _policy(), environ=_urls(), state=state,
        now=t0 + timedelta(minutes=1), dispatch=True,
    )
    assert first["status"] == "delivered"
    assert result["status"] == "no_active_alerts"
    assert result["resolved_metrics"]
    assert next_state["active_alerts"] == {}


def test_escalation_is_sent_only_once_per_active_incident():
    t0 = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
    calls = []
    _, state = dispatch.dispatch_alerts(
        _report(), _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        now=t0, dispatch=True,
    )
    _, state = dispatch.dispatch_alerts(
        _report(), _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        state=state, now=t0 + timedelta(minutes=31), dispatch=True,
    )
    count_after_escalation = sum(payload.get("event_type") == "escalation" for payload in calls)
    second_result, _state = dispatch.dispatch_alerts(
        _report(), _policy(), environ=_urls(), send_func=lambda url, payload, timeout: calls.append(payload) or 200,
        state=state, now=t0 + timedelta(minutes=60), dispatch=True,
    )
    count_after_repeat = sum(payload.get("event_type") == "escalation" for payload in calls)
    assert count_after_escalation > 0
    assert count_after_repeat == count_after_escalation
    assert second_result["status"] == "active_no_new_notifications"



def test_dispatch_refuses_incomplete_metric_snapshot():
    report = _report()
    report["status"] = "data_incomplete"
    report["missing_metrics"] = ["pool_requests_waiting"]
    with pytest.raises(dispatch.DispatchError, match="metrics are unavailable"):
        dispatch.dispatch_alerts(report, _policy(), environ=_urls(), dispatch=False)


def test_alert_state_rejects_unknown_delivery_state():
    state = {
        "schema_version": 1, "database": "xaciona_pg42_test",
        "active_alerts": {
            "connection_utilization_percent": {
                "severity": "critical", "first_seen_at_utc": "2026-12-29T10:00:00+00:00",
                "acknowledged_at_utc": None, "escalated_at_utc": None,
                "last_delivery_status": "pretend_delivered",
            }
        },
    }
    with pytest.raises(dispatch.DispatchError, match="invalid delivery status"):
        dispatch.dispatch_alerts(_report(), _policy(), environ=_urls(), state=state, dispatch=False)
