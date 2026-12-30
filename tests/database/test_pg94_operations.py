from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.database import pg94_operations as ops


NOW = "2026-12-28T12:00:00+00:00"


def _evidence(ref: str, **extra):
    return {"status": "passed", "performed_at_utc": NOW, "evidence_ref": ref, **extra}


def _approval(owner="platform-operations"):
    return {"owner": owner, "approved": True, "approved_at_utc": NOW}


def _inventory():
    return {
        "phase": "PG-9.4.1",
        "status": "inventory_complete",
        "target": {"database": "xaciona_pg42_test", "host_class": "loopback", "role": "xaciona_app"},
        "checks": {key: True for key in (
            "backend_health", "connection_budget_fits", "credential_store_decryption",
            "pg93_recovery_evidence", "pool_connection_quality", "pool_open_and_configured",
            "pool_stats_available", "read_only_probe", "role_separation",
            "service_account_identity_classified", "service_start_mode_observed",
            "storage_capacity_measured", "target_identity", "tls_state_observed",
            "windows_service_running", "windows_service_state_observed",
        )},
        "safety": {
            "application_data_writes_performed": False,
            "credentials_rotated": False,
            "production_cutover_authorized": False,
            "schema_or_migration_changes_performed": False,
            "service_restart_performed": False,
            "source_key_files_modified": False,
            "sqlite_source_modified": False,
            "transactions_confirmed_read_only": True,
        },
        "pg93_recovery_evidence": {"passed": True},
        "credential_store": {"decryption_verified_by_wrapper": True, "provider": "windows_dpapi_current_user"},
        "database": {
            "server": {"database": "xaciona_pg42_test", "role": "xaciona_app", "max_connections": 100},
            "activity": {
                "cluster_client_connections": 12,
                "idle_in_transaction_connections": 0,
                "oldest_open_transaction_seconds": 0,
                "oldest_active_query_seconds": 0,
            },
            "lock_waits": {"ungranted_locks_in_current_database": 0},
            "database_counters": {"deadlocks_since_stats_reset": 0},
            "tls": {"connection_uses_tls": False},
        },
        "pool": {
            "configuration": {"maximum_size": 10},
            "pool_stats": {
                "pool_size": 2, "pool_available": 2, "pool_max": 10, "requests_waiting": 0,
            },
            "application_metrics": {
                "queries": {"duration_ms_max": 12.5},
                "checkouts": {"failures": 0},
            },
            "reconnect_failure_events": 0,
        },
        "connection_budget": {
            "server_max_connections": 100,
            "superuser_reserved_connections": 3,
            "reserved_connections": 0,
            "observed_non_app_connections": 0,
            "headroom_after_reserved_slots_and_pool_budget": 87,
        },
        "storage_volumes": [
            {"label": "postgresql_data", "available": True, "free_percent": 54.78},
            {"label": "xaciona_data_and_durable_files", "available": True, "free_percent": 54.78},
            {"label": "backup_workspace", "available": True, "free_percent": 54.78},
        ],
    }


def _credential_report(**overrides):
    report = {
        "phase": "PG-9.4.3",
        "mode": "read_only_credential_store_verification",
        "status": "credential_store_verified",
        "expected_windows_identity_supplied": True,
        "expected_windows_identity_matches": True,
        "current_windows_identity": r"DOMAIN\XacionaRuntime",
        "secrets_directory": {
            "present": True,
            "regular_directory": True,
            "acl_restricted_to_current_user_and_system": True,
        },
        "credentials": [
            {
                "role": "xaciona_app", "status": "verified", "file_present": True,
                "regular_file": True,
                "acl_restricted_to_current_user_and_system": True,
                "current_user_dpapi_decryption_verified": True,
            },
            {"role": "xaciona_migrator", "status": "not_present_in_runtime_profile", "file_present": False},
            {"role": "postgres", "status": "not_present_in_runtime_profile", "file_present": False},
        ],
        "safety": {
            "postgres_passwords_changed": False,
            "credentials_created_or_rotated": False,
            "credentials_revoked": False,
            "postgresql_roles_or_grants_changed": False,
            "secret_material_reported": False,
            "source_keys_read_or_modified": False,
            "database_accessed": False,
            "sqlite_source_accessed": False,
            "production_cutover_authorized": False,
            "privileged_credentials_exposed_to_application_runtime": False,
        },
    }
    report.update(overrides)
    return report




def _privileged_credential_reports():
    def _role_report(role, identity):
        return {
            "phase": "PG-9.4.3",
            "mode": "read_only_privileged_credential_store_verification",
            "status": "role_credential_store_verified",
            "role": role,
            "current_windows_identity": identity,
            "expected_windows_identity_supplied": True,
            "expected_windows_identity_matches": True,
            "secrets_directory": {
                "present": True,
                "regular_directory": True,
                "acl_restricted_to_current_user_and_system": True,
            },
            "credential": {
                "role": role,
                "file_name": "postgresql-xaciona-migrator.dpapi" if role == "xaciona_migrator" else "postgresql-superuser-bootstrap.dpapi",
                "file_present": True,
                "regular_file": True,
                "acl_restricted_to_current_user_and_system": True,
                "current_user_dpapi_decryption_verified": True,
                "status": "verified",
            },
            "other_credential_roles_absent": True,
            "other_role_presence": [
                {"role": other_role, "file_present": False}
                for other_role in ({"xaciona_app", "xaciona_migrator", "postgres"} - {role})
            ],
            "safety": {
                "postgres_passwords_changed": False,
                "credentials_created_or_rotated": False,
                "credentials_revoked": False,
                "postgresql_roles_or_grants_changed": False,
                "secret_material_reported": False,
                "source_keys_read_or_modified": False,
                "database_accessed": False,
                "sqlite_source_accessed": False,
                "production_cutover_authorized": False,
            },
        }

    return {
        "xaciona_migrator": _role_report("xaciona_migrator", r"DOMAIN\XacionaMigration"),
        "postgres": _role_report("postgres", r"DOMAIN\XacionaDBAdmin"),
    }


def _policy():
    thresholds = {}
    for name, (direction, _minimum, _maximum) in ops.REQUIRED_THRESHOLDS.items():
        thresholds[name] = {"warning": 20 if direction == "low" else 80, "critical": 10 if direction == "low" else 95}
    thresholds["pool_waiting_requests"] = {"warning": 1, "critical": 5}
    thresholds["idle_in_transaction_connections"] = {"warning": 1, "critical": 3}
    thresholds["oldest_open_transaction_seconds"] = {"warning": 300, "critical": 900}
    thresholds["oldest_active_query_seconds"] = {"warning": 30, "critical": 120}
    thresholds["ungranted_lock_waits"] = {"warning": 1, "critical": 5}
    thresholds["deadlocks_since_stats_reset"] = {"warning": 1, "critical": 5}
    thresholds["connection_headroom_connections"] = {"warning": 15, "critical": 5}

    runbooks = {}
    for name in ops.REQUIRED_RUNBOOKS:
        runbooks[name] = {
            "owner": "platform-operations",
            "steps": ["Confirm impact and scope", "Collect sanitized diagnostics", "Escalate to the service owner"],
            "reviewed": True,
            "evidence_ref": f"runbook-review-{name}.md",
        }
    drills = {}
    for name in ops.REQUIRED_DRILLS:
        drills[name] = {
            "status": "passed", "completed_at_utc": NOW,
            "facilitator": "platform-operations", "evidence_ref": f"drill-{name}.md",
            "non_destructive": True,
        }
    return {
        "schema_version": 1,
        "target": {"database": "xaciona_pg42_test", "environment": "staging"},
        "pg94_2": {
            "approval": _approval(),
            "thresholds": thresholds,
            "alert_routes": [
                {"severity": "warning", "channel": "email", "recipient_ref": "primary-on-call", "enabled": True},
                {"severity": "critical", "channel": "pager", "recipient_ref": "secondary-on-call", "enabled": True},
            ],
            "escalation": [
                {"after_minutes": 0, "owner_ref": "primary-on-call"},
                {"after_minutes": 15, "owner_ref": "incident-commander"},
            ],
            "delivery_check": _evidence("alert-route-test.txt"),
            "runtime_metrics_source": "approved-staging-observability",
            "runtime_telemetry_evidence": _evidence("runtime-telemetry-source-review.txt"),
        },
        "pg94_3": {
            "approval": _approval(),
            "credential_provider": "windows_dpapi_current_user",
            "credential_owner": "platform-security",
            "rotation_interval_days": 90,
            "last_rotation_at_utc": "2026-12-28T00:00:00+00:00",
            "next_rotation_due_at_utc": "2027-03-28T00:00:00+00:00",
            "runtime_identity": r"DOMAIN\XacionaRuntime",
            "migration_identity": r"DOMAIN\XacionaMigration",
            "admin_identity": r"DOMAIN\XacionaDBAdmin",
            "dpapi_identity_matches_runtime": True,
            "runtime_credential_check": _evidence("dpapi-runtime-verification.txt"),
            "recovery_owner": "platform-security",
            "recovery_steps": ["Identify credential owner", "Restore protected DPAPI material", "Verify application authentication without logging secrets"],
            "recovery_drill": _evidence("credential-recovery-tabletop.md"),
        },
        "pg94_4": {
            "approval": _approval(),
            "tls_policy": {
                "remote_deployment_enabled": False,
                "minimum_tls_version": "TLS1.2",
                "certificate_chain_validation": True,
                "hostname_validation": True,
                "reject_expired_certificates": True,
                "renewal_owner": "platform-security",
                "expiry_alert_days": 30,
                "certificate_evidence": {
                    "status": "not_applicable", "performed_at_utc": NOW,
                    "evidence_ref": "staging-tls-scope-decision.md",
                    "justification": "Remote deployment is not enabled; this report covers loopback staging only.",
                },
            },
            "retention_policy": {
                "audit_event_retention_days": 365,
                "security_event_retention_days": 365,
                "durable_file_retention_days": 730,
                "backup_retention_days": 30,
                "retention_owner": "data-governance",
                "legal_hold_process_defined": True,
                "legal_hold_procedure_evidence": _evidence("legal-hold-procedure-review.md"),
            },
            "integrity_monitoring": {
                "review_owner": "security-operations",
                "audit_chain_review_interval_days": 30,
                "durable_file_manifest_review_interval_days": 30,
                "audit_chain_review_evidence": _evidence("audit-chain-review.json"),
                "durable_file_manifest_review_evidence": _evidence("durable-file-review.json"),
            },
        },
        "pg94_5": {
            "approval": _approval(),
            "worker_process_count": 1,
            "worker_topology_confirmed": True,
            "worker_topology_evidence_ref": "worker-topology.md",
            "worker_topology_evidence": _evidence("worker-topology-verification.md"),
            "pool_max_per_process": 10,
            "other_cluster_consumers_reserve": 0,
            "maintenance_connection_reserve": 5,
            "minimum_headroom_connections": 10,
            "runbooks": runbooks,
        },
        "pg94_6": {
            "approval": _approval(),
            "drills": drills,
            "final_approval": {"owner": "platform-operations", "accepted": True, "accepted_at_utc": NOW},
        },
    }


def test_full_pg94_policy_and_evidence_can_be_accepted():
    report = ops.build_acceptance_report(_policy(), _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports(), policy_file_name="policy.json", inventory_file_name="inventory.json", credential_report_file_name="credential.json")
    assert report["status"] == "accepted"
    assert report["summary"]["subphases_passed"] == 6
    assert report["summary"]["open_issues"] == 0
    assert report["safety"]["database_writes_performed"] is False
    assert report["safety"]["production_cutover_authorized"] is False


def test_template_or_pending_approvals_do_not_claim_acceptance():
    policy = _policy()
    policy["pg94_2"]["approval"]["approved"] = False
    report = ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    assert report["status"] == "review_required"
    assert report["phases"]["PG-9.4.2"]["passed"] is False


def test_inventory_must_be_complete_and_match_target():
    inventory = _inventory()
    inventory["target"]["database"] = "other_test"
    report = ops.build_acceptance_report(_policy(), inventory, credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    assert report["phases"]["PG-9.4.1"]["passed"] is False


def test_policy_refuses_non_staging_database_or_environment():
    policy = _policy()
    policy["target"]["database"] = "xaciona_production"
    with pytest.raises(ops.PG94OperationsError, match="dedicated xaciona_pg"):
        ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    policy = _policy()
    policy["target"]["environment"] = "production"
    with pytest.raises(ops.PG94OperationsError, match="environment=staging"):
        ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())


def test_inventory_safety_flags_fail_closed():
    inventory = _inventory()
    inventory["safety"]["sqlite_source_modified"] = True
    result = ops._validate_inventory(inventory, "xaciona_pg42_test")
    assert result["passed"] is False


def test_monitoring_requires_all_threshold_pairs_routes_and_delivery_test():
    policy = _policy()
    section = policy["pg94_2"]
    del section["thresholds"]["ungranted_lock_waits"]
    section["alert_routes"] = section["alert_routes"][:1]
    section["delivery_check"]["status"] = "pending"
    result = ops.evaluate_monitoring(_inventory(), section)
    assert result["passed"] is False
    assert any("ungranted_lock_waits" in issue for issue in result["issues"])


def test_low_direction_thresholds_require_warning_above_critical():
    policy = _policy()
    policy["pg94_2"]["thresholds"]["postgresql_data_free_percent"] = {"warning": 5, "critical": 10}
    result = ops.evaluate_monitoring(_inventory(), policy["pg94_2"])
    assert any("warning must be greater" in issue for issue in result["issues"])


def test_monitoring_requires_pool_utilization_inputs():
    inventory = _inventory()
    inventory["pool"]["pool_stats"].pop("pool_available")
    result = ops.evaluate_monitoring(inventory, _policy()["pg94_2"])
    assert result["passed"] is False
    assert any("pool_utilization_percent" in issue for issue in result["issues"])


def test_monitoring_evaluates_observed_metrics_without_dispatching_alerts():
    result = ops.evaluate_monitoring(_inventory(), _policy()["pg94_2"])
    assert result["passed"] is True
    assert result["dispatch_performed"] is False
    assert {row["metric"] for row in result["observed_metrics"]} >= {
        "postgresql_data_free_percent", "pool_utilization_percent", "connection_headroom_connections"
    }


def test_sensitive_policy_fields_are_rejected():
    policy = _policy()
    policy["pg94_3"]["password"] = "not-a-real-secret"
    with pytest.raises(ops.PG94OperationsError, match="prohibited secret-bearing"):
        ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())


def test_credentials_require_runtime_dpapi_identity_and_recovery_evidence():
    policy = _policy()
    policy["pg94_3"]["dpapi_identity_matches_runtime"] = False
    policy["pg94_3"]["recovery_drill"]["status"] = "pending"
    result = ops.evaluate_credentials(_inventory(), policy["pg94_3"], _credential_report(), _privileged_credential_reports())
    assert result["passed"] is False
    assert any("DPAPI CurrentUser identity" in issue for issue in result["issues"])


def test_credentials_reject_overdue_rotation():
    policy = _policy()
    policy["pg94_3"]["last_rotation_at_utc"] = "2026-09-28T00:00:00+00:00"
    policy["pg94_3"]["next_rotation_due_at_utc"] = "2026-12-27T00:00:00+00:00"
    result = ops.evaluate_credentials(_inventory(), policy["pg94_3"], _credential_report(), _privileged_credential_reports())
    assert any("rotation is overdue" in issue for issue in result["issues"])


def test_credentials_secret_material_is_never_reported():
    result = ops.evaluate_credentials(_inventory(), _policy()["pg94_3"], _credential_report(), _privileged_credential_reports())
    assert result["secret_material_present_in_report"] is False


def test_tls_staging_exception_does_not_claim_remote_tls_readiness():
    result = ops.evaluate_security_retention(_policy()["pg94_4"], _inventory())
    assert result["passed"] is True
    assert result["remote_tls_observed"] is False
    assert result["remote_tls_readiness_claimed"] is False


def test_remote_tls_requires_live_certificate_evidence():
    policy = _policy()["pg94_4"]
    policy["tls_policy"]["remote_deployment_enabled"] = True
    policy["tls_policy"]["certificate_evidence"] = _evidence("remote-cert-check.json", tls_version="TLS1.2")
    result = ops.evaluate_security_retention(policy, _inventory())
    assert result["passed"] is False
    assert any("chain_valid" in issue for issue in result["issues"])


def test_tls13_policy_rejects_tls12_negotiation():
    policy = _policy()["pg94_4"]
    policy["tls_policy"]["remote_deployment_enabled"] = True
    policy["tls_policy"]["minimum_tls_version"] = "TLS1.3"
    policy["tls_policy"]["certificate_evidence"] = _evidence(
        "remote-cert-check.json", tls_version="TLS1.2", chain_valid=True,
        hostname_valid=True, certificate_not_expired=True, days_until_expiry=90,
    )
    result = ops.evaluate_security_retention(policy, _inventory())
    assert any("does not meet the approved minimum" in issue for issue in result["issues"])


def test_retention_requires_operator_selected_values_and_legal_hold_process():
    policy = _policy()["pg94_4"]
    policy["retention_policy"]["audit_event_retention_days"] = None
    policy["retention_policy"]["legal_hold_process_defined"] = False
    result = ops.evaluate_security_retention(policy, _inventory())
    assert result["passed"] is False


def test_capacity_budget_includes_workers_and_reserves():
    policy = _policy()["pg94_5"]
    policy["worker_process_count"] = 4
    policy["maintenance_connection_reserve"] = 10
    result = ops.evaluate_capacity_and_runbooks(_inventory(), policy)
    assert result["connection_budget"]["projected_connections"] == 50
    assert result["connection_budget"]["headroom_connections"] == 47
    assert result["passed"] is True


def test_capacity_overcommit_is_rejected():
    policy = _policy()["pg94_5"]
    policy["worker_process_count"] = 20
    result = ops.evaluate_capacity_and_runbooks(_inventory(), policy)
    assert result["passed"] is False
    assert any("connection budget" in issue for issue in result["issues"])


def test_capacity_requires_confirmed_topology_and_runbook_reviews():
    policy = _policy()["pg94_5"]
    policy["worker_topology_confirmed"] = False
    policy["runbooks"]["pool_exhaustion"]["reviewed"] = False
    result = ops.evaluate_capacity_and_runbooks(_inventory(), policy)
    assert result["passed"] is False


def test_capacity_pool_max_must_match_inventory():
    policy = _policy()["pg94_5"]
    policy["pool_max_per_process"] = 12
    result = ops.evaluate_capacity_and_runbooks(_inventory(), policy)
    assert any("must match" in issue for issue in result["issues"])


def test_consolidated_phase_requires_each_non_destructive_drill():
    policy = _policy()
    policy["pg94_6"]["drills"]["pool_exhaustion_tabletop"]["non_destructive"] = False
    report = ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    assert report["status"] == "review_required"
    assert any("non_destructive" in issue for issue in report["phases"]["PG-9.4.6"]["issues"])


def test_consolidated_phase_requires_prior_subphases():
    policy = _policy()
    policy["pg94_3"]["approval"]["approved"] = False
    report = ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    assert any("prerequisite phase is not accepted: PG-9.4.3" in issue for issue in report["phases"]["PG-9.4.6"]["issues"])


def test_consolidated_acceptance_requires_separate_final_approval():
    policy = _policy()
    policy["pg94_6"]["final_approval"]["accepted"] = False
    report = ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    assert report["status"] == "review_required"
    assert any("consolidated PG-9.4 acceptance is not approved" in issue for issue in report["phases"]["PG-9.4.6"]["issues"])


def test_report_contains_only_file_names_and_no_policy_destinations():
    policy = _policy()
    policy["pg94_2"]["alert_routes"][0]["recipient_ref"] = "confidential-primary-contact"
    report = ops.build_acceptance_report(policy, _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports(), policy_file_name=r"C:\private\policy.json")
    encoded = json.dumps(report)
    assert "confidential-primary-contact" not in encoded
    assert "C:\\private" not in encoded


def test_json_reader_accepts_utf8_bom(tmp_path):
    path = tmp_path / "bom.json"
    path.write_text('{"ok": true}', encoding="utf-8-sig")
    assert ops._read_json_object(path) == {"ok": True}


def test_write_report_is_valid_json_and_creates_parent(tmp_path):
    path = tmp_path / "reports" / "acceptance.json"
    report = ops.build_acceptance_report(_policy(), _inventory(), credential_verifier_report=_credential_report(), privileged_credential_reports=_privileged_credential_reports())
    ops.write_json_report(path, report)
    parsed = json.loads(path.read_text(encoding="utf-8"))
    assert parsed["status"] == "accepted"


def test_cli_writes_review_report_and_returns_nonzero_for_pending_policy(tmp_path):
    policy_path = tmp_path / "policy.json"
    inventory_path = tmp_path / "inventory.json"
    output_path = tmp_path / "reports" / "report.json"
    credential_path = tmp_path / "credential.json"
    credential_path.write_text(json.dumps(_credential_report()), encoding="utf-8")
    policy_path.write_text(json.dumps(_policy()), encoding="utf-8")
    inventory_path.write_text(json.dumps(_inventory()), encoding="utf-8")
    policy = _policy()
    policy["pg94_2"]["approval"]["approved"] = False
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    result = ops.main(["--policy", str(policy_path), "--inventory-report", str(inventory_path), "--credential-report", str(credential_path), "--output", str(output_path)])
    assert result == 1
    assert json.loads(output_path.read_text(encoding="utf-8"))["status"] == "review_required"


def test_cli_accepts_complete_evidence(tmp_path):
    policy_path = tmp_path / "policy.json"
    inventory_path = tmp_path / "inventory.json"
    output_path = tmp_path / "acceptance.json"
    credential_path = tmp_path / "credential.json"
    migrator_path = tmp_path / "migrator.json"
    admin_path = tmp_path / "admin.json"
    credential_path.write_text(json.dumps(_credential_report()), encoding="utf-8")
    privileged = _privileged_credential_reports()
    migrator_path.write_text(json.dumps(privileged["xaciona_migrator"]), encoding="utf-8")
    admin_path.write_text(json.dumps(privileged["postgres"]), encoding="utf-8")
    policy_path.write_text(json.dumps(_policy()), encoding="utf-8")
    inventory_path.write_text(json.dumps(_inventory()), encoding="utf-8")
    result = ops.main([
        "--policy", str(policy_path), "--inventory-report", str(inventory_path),
        "--credential-report", str(credential_path),
        "--migrator-credential-report", str(migrator_path),
        "--admin-credential-report", str(admin_path),
        "--output", str(output_path),
    ])
    assert result == 0
    parsed = json.loads(output_path.read_text(encoding="utf-8"))
    assert parsed["status"] == "accepted"
    assert parsed["privileged_credential_report_file_names"] == {
        "xaciona_migrator": "migrator.json", "postgres": "admin.json"
    }


def test_cli_rejects_non_object_json(tmp_path):
    policy_path = tmp_path / "policy.json"
    inventory_path = tmp_path / "inventory.json"
    output_path = tmp_path / "report.json"
    credential_path = tmp_path / "credential.json"
    credential_path.write_text(json.dumps(_credential_report()), encoding="utf-8")
    policy_path.write_text("[]", encoding="utf-8")
    inventory_path.write_text(json.dumps(_inventory()), encoding="utf-8")
    result = ops.main(["--policy", str(policy_path), "--inventory-report", str(inventory_path), "--credential-report", str(credential_path), "--output", str(output_path)])
    assert result == 2
    assert not output_path.exists()


def test_windows_operations_runner_is_offline_and_has_no_service_or_secret_actions():
    root = Path(__file__).resolve().parents[2]
    runner = root / "scripts" / "database" / "windows" / "PG94-Run-OperationsAcceptance.ps1"
    source = runner.read_text(encoding="utf-8").lower()
    assert "pg94_operations.py" in source
    for forbidden in ("start-service", "stop-service", "restart-service", "set-service", "get-xacionaprotectedcredential"):
        assert forbidden not in source


def test_policy_template_is_valid_and_intentionally_pending():
    root = Path(__file__).resolve().parents[2]
    template_path = root / "scripts" / "database" / "PG94-Operations-Policy.template.json"
    template = json.loads(template_path.read_text(encoding="utf-8"))
    assert template["schema_version"] == 1
    assert template["target"]["environment"] == "staging"
    assert template["pg94_2"]["approval"]["approved"] is False
    assert template["pg94_6"]["final_approval"]["accepted"] is False
    assert template["pg94_2"]["runtime_telemetry_evidence"]["status"] == "pending"
    assert template["pg94_2"]["runtime_metrics_source"] == "TODO"
    assert template["pg94_5"]["worker_topology_evidence"]["status"] == "pending"
    assert template["pg94_3"]["migration_identity"] == "MIGRATION_IDENTITY_REQUIRED"
    assert template["pg94_3"]["admin_identity"] == "DB_ADMIN_IDENTITY_REQUIRED"
    assert "password" not in json.dumps(template).lower()


def test_inventory_requires_every_named_technical_check():
    inventory = _inventory()
    inventory["checks"].pop("role_separation")
    result = ops._validate_inventory(inventory, "xaciona_pg42_test")
    assert result["passed"] is False
    assert any("role_separation" in issue for issue in result["issues"])


def test_credential_acceptance_requires_linked_dpapi_report_and_matching_identity():
    policy = _policy()
    report = _credential_report()
    report["expected_windows_identity_matches"] = False
    result = ops.evaluate_credentials(_inventory(), policy["pg94_3"], report, _privileged_credential_reports())
    assert result["passed"] is False
    assert any("expected Windows identity" in issue for issue in result["issues"])


def test_credential_acceptance_rejects_privileged_credentials_in_application_profile():
    policy = _policy()
    report = _credential_report()
    report["credentials"][1]["status"] = "verified"
    report["credentials"][1]["file_present"] = True
    result = ops.evaluate_credentials(_inventory(), policy["pg94_3"], report, _privileged_credential_reports())
    assert result["passed"] is False
    assert any("xaciona_migrator" in issue and "must not be present" in issue for issue in result["issues"])


def test_credential_evidence_rejects_secret_bearing_extra_fields():
    report = _credential_report()
    report["database_password"] = "should-never-be-in-evidence"
    with pytest.raises(ops.PG94OperationsError, match="secret-bearing field name"):
        ops.build_acceptance_report(_policy(), _inventory(), credential_verifier_report=report, privileged_credential_reports=_privileged_credential_reports())


def test_required_placeholders_are_not_accepted_as_operator_values():
    for value in ("SOURCE_REQUIRED", "RUNTIME_IDENTITY_REQUIRED", "FACILITATOR_REQUIRED", "PRIMARY_ON_CALL_REQUIRED"):
        assert ops._text(value) is False


def test_monitoring_requires_live_runtime_telemetry_evidence():
    section = _policy()["pg94_2"]
    section["runtime_metrics_source"] = "SOURCE_REQUIRED"
    section["runtime_telemetry_evidence"] = {"status": "pending", "performed_at_utc": None, "evidence_ref": None}
    result = ops.evaluate_monitoring(_inventory(), section)
    assert result["passed"] is False
    assert any("live runtime telemetry" in issue for issue in result["issues"])


def test_capacity_acceptance_requires_worker_topology_evidence_record():
    policy = _policy()
    policy["pg94_5"].pop("worker_topology_evidence")
    result = ops.evaluate_capacity_and_runbooks(_inventory(), policy["pg94_5"])
    assert result["passed"] is False
    assert any("worker-topology verification" in issue for issue in result["issues"])


def test_monitoring_threshold_findings_block_pg94_acceptance():
    policy = _policy()
    policy["pg94_2"]["thresholds"]["connection_utilization_percent"] = {"warning": 5, "critical": 10}
    result = ops.evaluate_monitoring(_inventory(), policy["pg94_2"])
    assert result["passed"] is False
    assert any("threshold finding" in issue for issue in result["issues"])


def test_pg94_acceptance_requires_credential_verifier_report():
    report = ops.build_acceptance_report(_policy(), _inventory())
    assert report["status"] == "review_required"
    assert report["phases"]["PG-9.4.3"]["credential_verifier_report_passed"] is False


def test_security_retention_requires_initial_integrity_and_legal_hold_evidence():
    policy = _policy()["pg94_4"]
    policy["integrity_monitoring"].pop("audit_chain_review_evidence")
    policy["retention_policy"].pop("legal_hold_procedure_evidence")
    result = ops.evaluate_security_retention(policy, _inventory())
    assert result["passed"] is False
    assert any("audit-chain integrity review" in issue for issue in result["issues"])
    assert any("legal-hold procedure review" in issue for issue in result["issues"])



def test_pg943_requires_both_separate_privileged_identity_reports():
    result = ops.evaluate_credentials(_inventory(), _policy()["pg94_3"], _credential_report())
    assert result["passed"] is False
    assert result["privileged_credential_reports_passed"] is False
    assert any("role credential verifier report is missing" in issue for issue in result["issues"])


@pytest.mark.parametrize(
    ("mutation", "expected_fragment"),
    [
        (lambda report: report.update(status="blocked"), "not verified"),
        (lambda report: report["credential"].update(acl_restricted_to_current_user_and_system=False), "ACL"),
        (lambda report: report["credential"].update(current_user_dpapi_decryption_verified=False), "DPAPI"),
        (lambda report: report.update(other_credential_roles_absent=False), "another PostgreSQL credential"),
        (lambda report: report.update(current_windows_identity="DOMAIN\\WrongIdentity"), "does not match the approved identity register"),
    ],
)
def test_pg943_privileged_identity_report_contract_fails_closed(mutation, expected_fragment):
    reports = _privileged_credential_reports()
    mutation(reports["xaciona_migrator"])
    result = ops.evaluate_credentials(_inventory(), _policy()["pg94_3"], _credential_report(), reports)
    assert result["passed"] is False
    assert any(expected_fragment.casefold() in issue.casefold() for issue in result["issues"])


def test_pg943_application_migration_and_admin_identities_must_be_distinct():
    reports = _privileged_credential_reports()
    reports["postgres"]["current_windows_identity"] = r"DOMAIN\XacionaRuntime"
    result = ops.evaluate_credentials(_inventory(), _policy()["pg94_3"], _credential_report(), reports)
    assert result["passed"] is False
    assert any("must be distinct" in issue for issue in result["issues"])
    assert result["distinct_windows_identities"] is False


def test_pg943_requires_application_identity_in_application_verifier_report():
    report = _credential_report()
    report.pop("current_windows_identity")
    result = ops.evaluate_credentials(_inventory(), _policy()["pg94_3"], report, _privileged_credential_reports())
    assert result["passed"] is False
    assert any("application runtime Windows identity is missing" in issue for issue in result["issues"])


def test_pg943_rejects_secret_bearing_fields_in_privileged_evidence():
    reports = _privileged_credential_reports()
    reports["postgres"]["private_key_material"] = "must-not-be-present"
    with pytest.raises(ops.PG94OperationsError, match="secret-bearing field name"):
        ops.build_acceptance_report(
            _policy(), _inventory(), credential_verifier_report=_credential_report(),
            privileged_credential_reports=reports,
        )


def test_role_credential_verifier_is_read_only_and_contract_guarded():
    root = Path(__file__).resolve().parents[2]
    source = (root / "scripts" / "database" / "windows" / "PG94-Test-RoleCredentialStore.ps1").read_text(encoding="utf-8")
    lowered = source.casefold()
    for required in (
        "read_only_privileged_credential_store_verification",
        "convertto-securestring",
        "$securevalue.dispose()",
        "areaccessrulesprotected",
        "reparsepoint",
        "other_credential_roles_absent",
        "expectedwindowsidentity",
        "xaciona_migrator",
        "postgres",
    ):
        assert required.casefold() in lowered
    for forbidden in (
        "get-or-create-xacionaprotectedcredential",
        "alter role",
        "psql.exe",
        "xaciona_db_password",
        "set-xacionaprivatefileacl",
        "set-service",
        "restart-service",
    ):
        assert forbidden not in lowered



def test_pg943_application_actual_identity_must_match_policy_register():
    report = _credential_report(current_windows_identity=r"DOMAIN\OtherRuntime")
    result = ops.evaluate_credentials(_inventory(), _policy()["pg94_3"], report, _privileged_credential_reports())
    assert result["passed"] is False
    assert any("does not match the approved runtime_identity" in issue for issue in result["issues"])


def test_operations_runner_passes_both_privileged_role_report_paths():
    root = Path(__file__).resolve().parents[2]
    source = (root / "scripts" / "database" / "windows" / "PG94-Run-OperationsAcceptance.ps1").read_text(encoding="utf-8").lower()
    for required in (
        "$migratorcredentialreport",
        "$admincredentialreport",
        "--migrator-credential-report",
        "--admin-credential-report",
        "pg94-test-rolecredentialstore.ps1",
    ):
        assert required in source
