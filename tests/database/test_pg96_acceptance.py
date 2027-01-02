import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

from tools.database_migration.pg96_acceptance import PHASES, TIME_FIELDS, assess
from tools.database_migration.pg94_evidence_binding import review_digest


NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
STAMP = "2026-12-30T11:00:00+00:00"
DATABASE = "xaciona_pg42_test"


def make_evidence(root):
    reports = {
        "PG-9.1": {"status": "passed", "target_database_requested": DATABASE, "blockers": [],
                   "operational_findings": [], "checks": {
                       "historical_pg4_to_pg8_evidence": {"status": "passed"},
                       "postgresql_staging": {"status": "passed", "transaction_read_only": True,
                           "target": {"database": DATABASE}, "migration_ledger": {"status": "passed"},
                           "schema_inventory": dict.fromkeys(("missing_tables", "missing_columns", "missing_indexes"), []),
                           "foreign_keys": {"unvalidated_constraint_count": 0},
                           "administrator_account_permissions": {"status": "passed"}}}},
        "PG-9.2": {"status": "passed", "source_staging_database": DATABASE,
                   "target": {"classification": "disposable_local_test_clone", "database": "runtime_test"}, "known_runtime_gaps": [],
                   "regression_tests": {"exit_code": 0, "failures": 0, "errors": 0},
                   "cleanup": {"disposable_database_removed": True}, "evidence": {"pg91_report": "PG-9.1.json"}},
        "PG-9.3": {"status": "passed", "source_database": DATABASE,
                   "target": {"classification": "isolated_disposable_restore", "database": "restore_test"},
                   "database_restore": {"status": "passed", "schema_migrations_up_to_date": True,
                       "migration_ledger_matches_source": True, "table_count_differences": {},
                       "audit_chain_status": "verified", "cryptographic_key_markers_verified": True},
                   "durable_data_copy": {"matches": True}, "file_payload_references": {
                       "exclusion_identity_independently_verified": True, "unclassified_missing_payload_count": 0},
                   "controlled_restart_recovery_drill": {"status": "passed"}},
        "PG-9.4": {"status": "accepted", "target": {"database": DATABASE, "environment": "staging"},
                   "phases": {f"PG-9.4.{n}": {"passed": True} for n in range(1, 7)}},
        "PG-9.5": {"status": "passed", "production_acceptance": False, "workload": {"status": "passed", "total_operations": 20,
                       "failed_operations": 0, "socket_errors": 0, "worker_failures": [],
                       "file_verified": True, "load_seconds": 3600}, "resource_samples": {"samples": 10},
                   "pool_saturation": {"recovered": True}, "transactions": {"rollback_verified": True},
                   "database_reconnection": True, "application_restart": True,
                   "audit": {"status": "verified"}, "audit_after_reconnection": "verified"},
        "OA6": {"stage": "OA6", "overall_status": "PASSED", "target": {"database": DATABASE, "system_identifier": "123456"},
                "review_sha256": "a" * 64,
                "cutover_authorized": False, "evidence_validation": {"upstream_hashes_match": True, "max_age_seconds": 7200},
                "evidence_index": [{"stage": f"OA{n}", "sha256": str(n) * 64} for n in range(2, 6)],
                "stage_status": {f"OA{n}": {"status": "PASSED"} for n in range(1, 6)},
                "operator_signoff": {"approval_granted": True, "status": "APPROVED_BY_OPERATOR", "operator": "test",
                                     "approved_at_utc": STAMP,
                                     "reviewed_evidence_sha256": "a" * 64}},
    }
    oa6 = reports["OA6"]
    oa6["evidence_index"].insert(0, {"stage": "OA1", "file": "inventory.json", "sha256": "a" * 64})
    oa6["evidence_index"].insert(1, {"stage": "OA1", "file": "followup.json", "sha256": "b" * 64})
    oa6["review_sha256"] = review_digest(oa6["target"],
        [{k: v for k, v in item.items() if k != "stage"} for item in oa6["evidence_index"] if item["stage"] == "OA1"],
        {item["stage"]: item["sha256"] for item in oa6["evidence_index"] if item["stage"] != "OA1"})
    oa6["operator_signoff"]["reviewed_evidence_sha256"] = oa6["review_sha256"]
    target = {"database": DATABASE, "system_identifier": "123456", "environment": "staging"}
    entries = {}
    for phase in PHASES:
        report = dict(reports[phase], **{TIME_FIELDS[phase]: STAMP})
        if phase == "PG-9.5":
            report["provenance"] = {"git_commit": "a" * 40, "working_tree_clean": True,
                                    "database": "load_test", "postgresql_version": "18.7",
                                    "system_identifier": "654321"}
            report["workload"]["operations"] = {k: {"count": 1, "errors": 0} for k in
                ("login", "logout", "sessions", "account", "direct_delivery", "group_fanout", "upload_complete",
                 "download", "poll_create", "poll_vote", "security_verify", "reconnect")}
            report["transactions"].update(lock_timeout_observed=True, tls_verified=True)
            report["resource_samples"]["samples"] = 10
        if phase != "OA6":
            report["phase"] = phase
        path = root / (phase + ".json")
        path.write_text(json.dumps(report), encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        identity = {"database": DATABASE, "system_identifier": "123456", "environment": "staging"}
        if phase in {"PG-9.2", "PG-9.3", "PG-9.5"}:
            identity = {"database": {"PG-9.2": "runtime_test", "PG-9.3": "restore_test", "PG-9.5": "load_test"}[phase],
                        "system_identifier": "654321", "environment": "disposable"}
            if phase != "PG-9.5":
                identity.update(source_database=DATABASE, source_system_identifier="123456")
        entries[phase] = {"file": path.name, "sha256": digest, "max_age_seconds": 7200,
            "identity": identity,
            "minimum_soak_seconds": 3600, "approval": {"approved": True, "owner": "test",
                "evidence_identity": identity,
                "reference": "test-reference", "approved_at_utc": "2026-12-30T11:30:00Z",
                "sha256": digest, "target": target,
                "scope": "disposable_technical" if phase == "PG-9.5" else "staging_acceptance"}}
    entries["OA6"]["approval"]["pg94_sha256"] = entries["PG-9.4"]["sha256"]
    entries["PG-9.5"]["approval"].update(operational_acceptance=True, minimum_soak_seconds=3600)
    return {"version": 1, "target": target, "evidence": entries}


def test_preflight_and_consolidation_are_separate(tmp_path):
    manifest = make_evidence(tmp_path)
    result = assess(manifest, tmp_path, now=NOW)
    assert result["status"] == "ready_for_consolidation", result["blockers"]
    result = assess(manifest, tmp_path, now=NOW, consolidate=True)
    assert result["status"] == "go"
    assert result["production_cutover_authorized"] is False


@pytest.mark.parametrize("mutation,expected", [
    ("hash", "PG-9.1:artifact_missing_unsafe_or_changed"),
    ("stale", "PG-9.3:timestamp_invalid_or_stale"),
    ("identity", "PG-9.4:owner_binding_missing_or_invalid"),
    ("path", "PG-9.1:artifact_missing_unsafe_or_changed"),
    ("signoff", "OA6:owner_binding_missing_or_invalid"),
    ("soak", "PG-9.5:approved_soak_requirement_not_met"),
    ("link", "OA6:pg94_binding_mismatch"),
])
def test_rejects_untrusted_or_incomplete_evidence(tmp_path, mutation, expected):
    manifest = make_evidence(tmp_path)
    entries = manifest["evidence"]
    if mutation == "hash":
        (tmp_path / entries["PG-9.1"]["file"]).write_text("{}", encoding="utf-8")
    elif mutation == "stale":
        entries["PG-9.3"]["max_age_seconds"] = 10
    elif mutation == "identity":
        entries["PG-9.4"]["approval"]["target"] = {"database": "wrong"}
    elif mutation == "path":
        entries["PG-9.1"]["file"] = "../outside.json"
    elif mutation == "signoff":
        entries["OA6"]["approval"]["approved"] = False
    elif mutation == "soak":
        entries["PG-9.5"]["minimum_soak_seconds"] = 3601
        entries["PG-9.5"]["approval"]["minimum_soak_seconds"] = 3601
    elif mutation == "link":
        entries["OA6"]["approval"]["pg94_sha256"] = "0" * 64
    result = assess(manifest, tmp_path, now=NOW, consolidate=True)
    assert result["status"] == "blocked"
    assert expected in result["blockers"]


def test_empty_manifest_never_consolidates(tmp_path):
    assert assess({}, tmp_path, now=NOW, consolidate=True)["status"] == "blocked"


@pytest.mark.parametrize("command", ["preflight", "consolidate"])
@pytest.mark.parametrize("case", ["blank", "missing", "hash", "expired", "target", "approval", "oa6_link", "valid"])
def test_pg96_cli_evidence_gates(tmp_path, monkeypatch, capsys, command, case):
    from scripts.database import pg96_acceptance as cli

    manifest = make_evidence(tmp_path)
    entries = manifest["evidence"]
    if case == "blank":
        template = Path(__file__).resolve().parents[2] / "docs/templates/pg96-evidence.example.json"
        manifest = json.loads(template.read_text(encoding="utf-8"))
    elif case == "missing":
        (tmp_path / entries["PG-9.1"]["file"]).unlink()
    elif case == "hash":
        entries["PG-9.1"]["sha256"] = entries["PG-9.1"]["approval"]["sha256"] = "f" * 64
    elif case == "expired":
        entries["PG-9.1"]["max_age_seconds"] = 1
    elif case == "target":
        entries["PG-9.4"]["approval"]["target"] = {"database": "other"}
    elif case == "approval":
        entries["PG-9.4"]["approval"]["approved"] = False
    elif case == "oa6_link":
        entries["OA6"]["approval"]["pg94_sha256"] = "f" * 64
    path = tmp_path / "synthetic-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(cli, "assess", lambda manifest, root, **kw: assess(manifest, root, now=NOW, **kw))
    monkeypatch.setattr(sys, "argv", ["pg96_acceptance", command, "--manifest", str(path)])
    code = cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["production_cutover_authorized"] is False
    if case == "valid":
        assert code == 0
        assert result["status"] == ("go" if command == "consolidate" else "ready_for_consolidation")
    else:
        assert code == 1 and result["status"] == "blocked" and result["blockers"]


def test_oa6_requires_timezone_aware_final_approval(tmp_path):
    manifest = make_evidence(tmp_path)
    entry = manifest["evidence"]["OA6"]
    path = tmp_path / entry["file"]
    report = json.loads(path.read_text(encoding="utf-8"))
    report["operator_signoff"]["approved_at_utc"] = "2026-12-30T11:00:00"
    path.write_text(json.dumps(report), encoding="utf-8")
    entry["sha256"] = entry["approval"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert "OA6:evidence_checks_failed" in assess(manifest, tmp_path, now=NOW, consolidate=True)["blockers"]


@pytest.mark.parametrize("missing", ["minimum_soak_seconds", "operational_acceptance", "owner",
                                      "target", "sha256"])
def test_pg95_requires_bound_operational_acceptance(tmp_path, missing):
    manifest = make_evidence(tmp_path)
    entry = manifest["evidence"]["PG-9.5"]
    if missing == "minimum_soak_seconds":
        entry.pop(missing)
        entry["approval"].pop(missing)
    else:
        entry["approval"].pop(missing)
    result = assess(manifest, tmp_path, now=NOW, consolidate=True)
    assert result["status"] == "blocked"
    assert any(item.startswith("PG-9.5:") for item in result["blockers"])


def test_oa6_changed_evidence_index_invalidates_review(tmp_path):
    manifest = make_evidence(tmp_path)
    entry = manifest["evidence"]["OA6"]
    path = tmp_path / entry["file"]
    report = json.loads(path.read_text(encoding="utf-8"))
    next(item for item in report["evidence_index"] if item["stage"] == "OA5")["sha256"] = "f" * 64
    path.write_text(json.dumps(report), encoding="utf-8")
    entry["sha256"] = entry["approval"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    result = assess(manifest, tmp_path, now=NOW, consolidate=True)
    assert "OA6:evidence_checks_failed" in result["blockers"]


def test_production_database_name_is_never_a_staging_identity(tmp_path):
    manifest = make_evidence(tmp_path)
    manifest["target"]["database"] = "production"
    result = assess(manifest, tmp_path, now=NOW, consolidate=True)
    assert "invalid_target_identity" in result["blockers"]
    assert result["target"] is None


@pytest.mark.parametrize("mutation,blocker", [("identity", "PG-9.5:native_identity_mismatch"),
                                              ("scope", "PG-9.5:evidence_checks_failed")])
def test_load_evidence_cannot_claim_another_identity_or_production_acceptance(tmp_path, mutation, blocker):
    manifest = make_evidence(tmp_path)
    entry = manifest["evidence"]["PG-9.5"]
    path = tmp_path / entry["file"]
    report = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "identity":
        report["target"] = {"database": "other_test"}
    else:
        report["production_acceptance"] = True
    path.write_text(json.dumps(report), encoding="utf-8")
    entry["sha256"] = entry["approval"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert blocker in assess(manifest, tmp_path, now=NOW, consolidate=True)["blockers"]


@pytest.mark.parametrize("field", ["git_commit", "working_tree_clean", "database",
                                    "postgresql_version", "system_identifier"])
def test_pg95_rejects_each_missing_provenance_field(tmp_path, field):
    manifest = make_evidence(tmp_path)
    entry = manifest["evidence"]["PG-9.5"]
    path = tmp_path / entry["file"]
    report = json.loads(path.read_text(encoding="utf-8"))
    del report["provenance"][field]
    path.write_text(json.dumps(report), encoding="utf-8")
    entry["sha256"] = entry["approval"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert "PG-9.5:provenance_missing_invalid_or_dirty" in assess(manifest, tmp_path, now=NOW)["blockers"]


@pytest.mark.parametrize("field,value,blocker", [
    ("working_tree_clean", False, "provenance_missing_invalid_or_dirty"),
    ("working_tree_clean", "true", "provenance_missing_invalid_or_dirty"),
    ("git_commit", "HEAD", "provenance_missing_invalid_or_dirty"),
    ("postgresql_version", "17.9", "provenance_missing_invalid_or_dirty"),
    ("database", "different_test", "native_identity_mismatch"),
    ("system_identifier", "987654", "native_identity_mismatch"),
])
def test_pg95_rejects_invalid_or_mismatched_provenance(tmp_path, field, value, blocker):
    manifest = make_evidence(tmp_path)
    entry = manifest["evidence"]["PG-9.5"]
    path = tmp_path / entry["file"]
    report = json.loads(path.read_text(encoding="utf-8"))
    report["provenance"][field] = value
    path.write_text(json.dumps(report), encoding="utf-8")
    entry["sha256"] = entry["approval"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert "PG-9.5:" + blocker in assess(manifest, tmp_path, now=NOW)["blockers"]
