import hashlib
import json

import pytest

from tools.database_migration.pg10_cutover import CutoverError, Receipt, REQUIRED_CHECKS, STEPS, evaluate, rollback_decision
from tools.database_migration.pg10_journal import MigrationJournal


def test_receipts_require_order_target_and_matching_evidence(tmp_path):
    path = tmp_path / "preflight.json"
    path.write_text(json.dumps({"status": "passed", "step": "preflight", "target": "test",
                                "checks": dict.fromkeys(REQUIRED_CHECKS["preflight"], True)}))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    receipt = Receipt("preflight", "test", path, digest, "owner-reference")
    assert evaluate("test", [receipt])["next_step"] == "maintenance"
    with pytest.raises(CutoverError):
        evaluate("other", [receipt])
    path.write_text("{}")
    with pytest.raises(CutoverError):
        evaluate("test", [receipt])


def test_preflight_rejects_missing_acceptance_and_recovery_checks(tmp_path):
    checks = dict.fromkeys(REQUIRED_CHECKS["preflight"], True)
    del checks["pg96_acceptance"]
    path = tmp_path / "preflight.json"
    path.write_text(json.dumps({"status": "passed", "step": "preflight", "target": "test", "checks": checks}))
    receipt = Receipt("preflight", "test", path, hashlib.sha256(path.read_bytes()).hexdigest(), "owner-reference")
    with pytest.raises(CutoverError, match="Required step checks"):
        evaluate("test", [receipt])


@pytest.mark.parametrize("traffic", ["writes_possible", "writes_confirmed", "unknown"])
def test_rollback_never_switches_after_possible_writes(traffic):
    result = rollback_decision(traffic_state=traffic, sqlite_snapshot_verified=True,
                              paired_state_verified=True, applications_quiesced=True)
    assert result["action"] == "quiesce_and_reconcile_before_recovery"
    assert result["automatic_switch"] is False


def test_rollback_requires_all_prewrite_evidence():
    args = dict(traffic_state="never_started", sqlite_snapshot_verified=True,
                paired_state_verified=True, applications_quiesced=True)
    assert rollback_decision(**args)["action"] == "eligible_for_owner_approved_sqlite_restore"
    assert rollback_decision(**dict(args, paired_state_verified=False))["action"] == "quiesce_and_reconcile_before_recovery"


def test_startup_without_receipt_is_already_a_write_risk(tmp_path):
    receipts = []
    for step in STEPS[:STEPS.index("startup")]:
        path = tmp_path / (step + ".json")
        path.write_text(json.dumps({"status": "passed", "step": step, "target": "test",
                                    "checks": dict.fromkeys(REQUIRED_CHECKS[step], True)}))
        receipts.append(Receipt(step, "test", path, hashlib.sha256(path.read_bytes()).hexdigest(), "owner-reference"))
    result = evaluate("test", receipts)
    assert result["next_step"] == "startup"
    assert result["writes_may_have_started"] is True


def test_journal_preserves_failed_attempt_and_refuses_reuse(tmp_path):
    path = tmp_path / "journal.jsonl"
    journal = MigrationJournal(path)
    journal.enter("pg4")
    journal.enter("pg5")
    journal.finish(error_type="IntegrityError")
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert records[-1]["event"] == "attempt_blocked"
    assert records[-1]["stage"] == "pg5"
    with pytest.raises(FileExistsError):
        MigrationJournal(path)
