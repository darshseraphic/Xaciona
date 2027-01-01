import hashlib
import json
from datetime import datetime, timezone

import pytest

from tools.database_migration import pg10_cutover as cutover


NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(cutover, "protected_directory", lambda path: path)
    monkeypatch.setattr(cutover, "protected_file", cutover.checked_path)


def records(root):
    source = {"instance_id": "source-instance", "database_id": "source-database"}
    target = {"database": "target", "host": "db.example.test", "port": 5432, "system_identifier": "123456"}
    evidence = {}
    for kind, status in {"wp7": "accepted", "pg94": "accepted", "pg95": "accepted", "pg96": "go", "backup": "verified",
                         "recovery": "verified", "rollback": "approved"}.items():
        receipt = {"kind": kind, "status": status, "reference": "ref-" + kind, "source": source, "target": target}
        path = root / (kind + ".json")
        path.write_text(json.dumps(receipt), encoding="utf-8")
        evidence[kind] = {"file": path.name, "reference": receipt["reference"], "source": source, "target": target,
                          "verified": True, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (root / "claims").mkdir()
    record = {"version": 1, "authorization_id": "72ef0cb1-8fcb-49de-b61c-169ea55a32ad",
              "snapshot_sha256": "a" * 64, "plan_sha256": "b" * 64,
              "source": source, "target": target, "evidence": evidence,
              "window_start_utc": "2026-12-30T11:00:00Z", "window_end_utc": "2026-12-30T13:00:00Z",
              "approval": {"decision": "go", "owner": "test", "reference": "test-approval",
                           "approved_at_utc": "2026-12-30T10:00:00Z"}}
    record["approval"]["binding_sha256"] = cutover.authorization_digest(record)
    return record, source, target


def arguments(root, source, target):
    return dict(source_identity=source, target_identity=target, evidence_root=root, now=NOW,
                snapshot_sha256="a" * 64, plan_sha256="b" * 64, claim_directory=root / "claims")


def test_valid_record_is_informational_only(tmp_path):
    record, source, target = records(tmp_path)
    result = cutover.validate_authorization(record, **arguments(tmp_path, source, target))
    assert result["status"] == "authorization_record_validated"
    assert result["production_execution_authorized"] is False


@pytest.mark.parametrize("mutation", ["expired", "identity", "hash", "missing", "escape", "decision"])
def test_cutover_requires_bound_current_approval_and_receipts(tmp_path, mutation):
    record, source, target = records(tmp_path)
    if mutation == "expired":
        record["window_end_utc"] = "2026-12-30T11:59:59Z"
    elif mutation == "identity":
        target = dict(target, system_identifier="999")
    elif mutation == "hash":
        (tmp_path / "backup.json").write_text("{}", encoding="utf-8")
    elif mutation == "missing":
        del record["evidence"]["recovery"]
    elif mutation == "escape":
        record["evidence"]["backup"]["file"] = "../backup.json"
    else:
        record["approval"]["decision"] = "no-go"
    assert cutover.validate_authorization(record, **arguments(tmp_path, source, target))["status"] == "blocked"


@pytest.mark.parametrize("field", ["snapshot_sha256", "plan_sha256"])
def test_changed_bound_input_is_rejected(tmp_path, field):
    record, source, target = records(tmp_path)
    args = arguments(tmp_path, source, target)
    args[field] = "c" * 64
    assert field + "_mismatch" in cutover.validate_authorization(record, **args)["issues"]
    record[field] = args[field]
    assert "approval_binding_mismatch" in cutover.validate_authorization(record, **args)["issues"]


def test_claim_is_single_use_and_never_executes(tmp_path):
    record, source, target = records(tmp_path)
    args = arguments(tmp_path, source, target)
    first = cutover.claim_authorization(record, **args)
    second = cutover.claim_authorization(record, **args)
    assert first["status"] == "claimed" and first["production_execution_authorized"] is False
    assert second["status"] == "blocked" and "authorization_already_claimed" in second["issues"]


def test_cutover_requires_operational_pg95_acceptance(tmp_path):
    record, source, target = records(tmp_path)
    del record["evidence"]["pg95"]
    record["approval"]["binding_sha256"] = cutover.authorization_digest(record)
    result = cutover.validate_authorization(record, **arguments(tmp_path, source, target))
    assert "pg95_evidence_binding_required" in result["issues"]
