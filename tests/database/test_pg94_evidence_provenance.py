import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from scripts.database import pg94_operational_acceptance as oa


def reports(root, monkeypatch, mutation=None):
    monkeypatch.setenv("PG94_REPORT_ROOT", str(root))
    monkeypatch.setenv("PG94_EVIDENCE_MAX_AGE_SECONDS", "3600")
    monkeypatch.setenv("PG94_DB_NAME", "xaciona_pg42_test")
    monkeypatch.setenv("PG94_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("PG94_DB_PORT", "5432")
    monkeypatch.setenv("PG94_DB_SYSTEM_IDENTIFIER", "123456789")
    monkeypatch.setenv("PG94_DB_USER", "xaciona_app")
    monkeypatch.setattr(oa, "inspect_oa1", lambda: {"status": "PASSED", "evidence": []})
    target = oa.evidence_target()
    hashes = {}
    for stage in ("OA2", "OA3", "OA4", "OA5"):
        report = {"stage": stage, "schema_version": oa.SCHEMA_VERSION, "overall_status": "PASSED",
                  "generated_utc": oa.utc_now(), "target": dict(target),
                  "database_snapshot": {"database": target["database"], "user": target["role"],
                                        "system_identifier": target["system_identifier"]}}
        if stage == "OA5":
            report.update(input_sha256=dict(hashes), drill_provenance=oa.drill_provenance(target, hashes),
                drills=[{"drill": f"DR-{n:02d} test", "status": "PASS"} for n in range(1, 9)])
            for drill in report["drills"]:
                drill.update(non_destructive=True, facilitator="Synthetic Operator",
                             completed_at_utc=report["generated_utc"], evidence_ref="synthetic-test")
            report["drills"][-1]["evidence"] = {"synthetic_failure_observed": True, "fresh_staging_query_verified": True}
            if mutation == "checksum":
                report["input_sha256"]["OA2"] = "0" * 64
            if mutation == "drill":
                report["drills"][-1]["evidence"]["fresh_staging_query_verified"] = False
            if mutation == "scope":
                report["drill_provenance"]["DR-02"]["scope"] = "staging"
        else:
            report["checks"] = [{"name": name, "status": "PASS"} for name in oa._REQUIRED_CHECKS[stage]]
            if stage == "OA2":
                alert = next(c for c in report["checks"] if c["name"] == "Synthetic alert delivery and acknowledgement")
                alert["evidence"] = {"deliveries": {
                    level: {"status": "PASS", "evidence": {"acknowledged": True, "event_id": "pg94-test-" + level}}
                    for level in ("warning", "critical")}}
                if mutation == "alert":
                    alert["evidence"]["deliveries"].pop("critical")
            if stage == "OA3":
                if mutation == "database":
                    report["database_snapshot"]["database"] = "other"
                if mutation == "cluster":
                    report["database_snapshot"]["system_identifier"] = "987654321"
                if mutation == "environment":
                    report["target"]["environment"] = "disposable"
                if mutation == "stale":
                    report["generated_utc"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        directory = root / stage
        directory.mkdir()
        path = directory / f"PG94-{stage}-test.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        hashes[stage] = hashlib.sha256(path.read_bytes()).hexdigest()


def test_mixed_local_and_staging_drills_are_valid_with_explicit_signoff(tmp_path, monkeypatch):
    reports(tmp_path, monkeypatch)
    digest = oa.run_oa6()["review_sha256"]
    assert oa.run_oa6("test owner", True, digest, oa.utc_now())["overall_status"] == "PASSED"
    assert oa.run_oa6("test owner", True, "0" * 64)["overall_status"] == "INCOMPLETE"
    assert oa.run_oa6("test owner", True)["overall_status"] == "INCOMPLETE"
    assert oa.run_oa6("", False)["overall_status"] == "INCOMPLETE"


@pytest.mark.parametrize("mutation", ["database", "cluster", "environment", "stale", "checksum", "drill", "scope", "alert"])
def test_mixed_evidence_rejected(tmp_path, monkeypatch, mutation):
    reports(tmp_path, monkeypatch, mutation)
    result = oa.run_oa6("test owner", True)
    assert result["overall_status"] == "INCOMPLETE"
    assert result["operator_signoff"]["approval_granted"] is False
