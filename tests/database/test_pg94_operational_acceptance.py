from __future__ import annotations

import json
import ntpath
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.database import pg94_operational_acceptance as oa


@pytest.fixture(autouse=True)
def approved_synthetic_cluster(monkeypatch):
    monkeypatch.setenv("PG94_DB_SYSTEM_IDENTIFIER", "123456789")


def test_overall_status_precedence():
    assert oa.overall_status([{"status": "PASS"}, {"status": "PASS"}]) == "PASSED"
    assert oa.overall_status([{"status": "PASS"}, {"status": "BLOCKED"}]) == "INCOMPLETE"
    assert oa.overall_status([{"status": "BLOCKED"}, {"status": "FAIL"}]) == "FAILED"


@pytest.mark.parametrize(
    "free,threshold,expected",
    [(19.9, 20.0, True), (20.0, 20.0, True), (20.1, 20.0, False), (90.0, 20.0, False)],
)
def test_disk_threshold_predicate(free, threshold, expected):
    assert oa.is_low_disk(free, threshold) is expected


def test_target_must_be_loopback_staging_with_app_role(monkeypatch):
    monkeypatch.setenv("PG94_DB_PASSWORD", "not-a-real-secret")
    monkeypatch.setenv("PG94_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("PG94_DB_NAME", "xaciona_pg42_test")
    monkeypatch.setenv("PG94_DB_USER", "xaciona_app")
    assert oa.validate_target()[:4] == ("127.0.0.1", 5432, "xaciona_pg42_test", "xaciona_app")


@pytest.mark.parametrize(
    "env_name,value,match",
    [
        ("PG94_DB_HOST", "db.example.invalid", "non-loopback"),
        ("PG94_DB_NAME", "production", "dedicated xaciona_pg"),
        ("PG94_DB_NAME", "xaciona", "dedicated xaciona_pg"),
        ("PG94_DB_USER", "postgres", "least-privileged xaciona_app"),
    ],
)
def test_target_guard_rejects_remote_production_or_privileged_targets(monkeypatch, env_name, value, match):
    monkeypatch.setenv("PG94_DB_PASSWORD", "not-a-real-secret")
    monkeypatch.setenv("PG94_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("PG94_DB_NAME", "xaciona_pg42_test")
    monkeypatch.setenv("PG94_DB_USER", "xaciona_app")
    monkeypatch.setenv(env_name, value)
    with pytest.raises(RuntimeError, match=match):
        oa.validate_target()


def test_target_requires_password(monkeypatch):
    monkeypatch.setenv("PG94_DB_HOST", "localhost")
    monkeypatch.setenv("PG94_DB_NAME", "xaciona_pg42_test")
    monkeypatch.setenv("PG94_DB_USER", "xaciona_app")
    monkeypatch.delenv("PG94_DB_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="PG94_DB_PASSWORD is missing"):
        oa.validate_target()


def test_file_inventory_reports_recent_files_without_deleting(tmp_path):
    p = tmp_path / "nightly.dump"
    p.write_bytes(b"safe test evidence")
    report = oa.file_inventory(str(tmp_path), ("*.dump",), 30)
    assert report["status"] == "PASS"
    assert report["count"] == 1
    assert p.read_bytes() == b"safe test evidence"


def test_file_inventory_blocks_missing_directory(tmp_path):
    report = oa.file_inventory(str(tmp_path / "missing"), ("*.dump",), 30)
    assert report["status"] == "BLOCKED"


class _FakeResponse:
    def __init__(self, status=200, body=b'{"acknowledged": true}', headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size=-1):
        return self._body


def _synthetic_delivery_evidence():
    return {"deliveries": {level: {"status": "PASS", "evidence": {
        "acknowledged": True, "event_id": "pg94-test-" + level}} for level in ("warning", "critical")}}


def test_webhook_requires_explicit_ack_and_sends_only_synthetic_payload(monkeypatch):
    monkeypatch.setenv("PG94_ALERT_WEBHOOK_URL", "https://alerts.example.test/pg94")
    import hashlib
    monkeypatch.setenv("PG94_TEST_RECEIVER_APPROVAL_SHA256",
                       hashlib.sha256(b"https://alerts.example.test/pg94").hexdigest())
    monkeypatch.setenv("PG94_TEST_RECEIVER_APPROVAL_REFERENCE", "synthetic-test-approval")
    captured = {}

    def fake_urlopen(request, timeout):
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResponse(body=json.dumps({"acknowledged": True,
                                              "event_id": captured["payload"]["event_id"]}).encode())

    monkeypatch.setattr(oa, "safe_urlopen", fake_urlopen)
    result = oa.send_alert_and_require_ack()
    assert result["status"] == "PASS"
    assert captured["payload"]["synthetic"] is True
    assert captured["payload"]["event_type"] == "xaciona.pg94.alert_pipeline_test"
    assert captured["payload"]["severity"] == "warning"
    assert captured["payload"]["alerts"][0]["simulation"] is True
    assert "password" not in json.dumps(captured["payload"]).lower()


def test_webhook_without_ack_is_not_accepted(monkeypatch):
    monkeypatch.setenv("PG94_ALERT_WEBHOOK_URL", "https://alerts.example.test/pg94")
    import hashlib
    monkeypatch.setenv("PG94_TEST_RECEIVER_APPROVAL_SHA256",
                       hashlib.sha256(b"https://alerts.example.test/pg94").hexdigest())
    monkeypatch.setenv("PG94_TEST_RECEIVER_APPROVAL_REFERENCE", "synthetic-test-approval")
    monkeypatch.setattr(oa, "safe_urlopen", lambda *_a, **_k: _FakeResponse(body=b'{"received": true}'))
    result = oa.send_alert_and_require_ack()
    assert result["status"] == "FAIL"


def test_remote_plain_http_webhook_is_blocked(monkeypatch):
    monkeypatch.setenv("PG94_ALERT_WEBHOOK_URL", "http://alerts.example.test/pg94")
    result = oa.send_alert_and_require_ack()
    assert result["status"] == "BLOCKED"


def test_unapproved_receiver_never_contacts_network(monkeypatch):
    monkeypatch.setenv("PG94_ALERT_WEBHOOK_URL", "https://alerts.example.test/pg94")
    monkeypatch.delenv("PG94_TEST_RECEIVER_APPROVAL_REFERENCE", raising=False)
    monkeypatch.setattr(oa, "safe_urlopen", lambda *_a, **_k: pytest.fail("unexpected delivery"))
    assert oa.send_alert_and_require_ack()["status"] == "BLOCKED"


def test_acknowledgement_requires_matching_event(monkeypatch):
    import hashlib
    url = "https://alerts.example.test/pg94"
    monkeypatch.setenv("PG94_ALERT_WEBHOOK_URL", url)
    monkeypatch.setenv("PG94_TEST_RECEIVER_APPROVAL_SHA256", hashlib.sha256(url.encode()).hexdigest())
    monkeypatch.setenv("PG94_TEST_RECEIVER_APPROVAL_REFERENCE", "synthetic-test-approval")
    monkeypatch.setattr(oa, "safe_urlopen", lambda *_a, **_k: _FakeResponse())
    assert oa.send_alert_and_require_ack(severity="critical")["status"] == "FAIL"


def test_report_writer_creates_only_json_and_markdown(tmp_path, monkeypatch):
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    payload = {"stage": "OA2", "generated_utc": "2026-12-29T00:00:00Z", "overall_status": "INCOMPLETE", "checks": []}
    json_path, md_path = oa.write_report("OA2", payload)
    assert json.loads(json_path.read_text(encoding="utf-8"))["stage"] == "OA2"
    assert md_path.is_file()
    assert len(list((tmp_path / "OA2").iterdir())) == 2


def test_oa5_always_emits_eight_individually_identified_drills(tmp_path, monkeypatch):
    successful = {
        "stage": "OA2",
        "checks": [
            {"name": "PostgreSQL application-role health", "status": "PASS", "detail": "ready"},
            {"name": "Synthetic alert delivery and acknowledgement", "status": "PASS", "detail": "ack"},
        ],
    }
    oa3 = {"stage": "OA3", "checks": [{"name": "TLS certificate and hostname validation", "status": "PASS", "detail": "tls"}, {"name": "Backup artifact and retention inventory", "status": "PASS", "detail": "backup"}]}
    oa4 = {"stage": "OA4", "checks": [{"name": "Controlled read-only connection load", "status": "PASS", "detail": "load", "evidence": {"successes": 12}}]}
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    for stage, report in {"OA2": successful, "OA3": oa3, "OA4": oa4}.items():
        oa.write_report(stage, report)
    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def execute(self, _sql): return SimpleNamespace(fetchone=lambda: (1,))
    monkeypatch.setattr(oa, "connect_db", lambda **_kw: FakeConn())
    payload = oa.run_oa5()
    assert len(payload["drills"]) == 8
    assert len({item["drill"] for item in payload["drills"]}) == 8
    assert payload["overall_status"] != "PASSED"

    monkeypatch.setenv("PG94_DB_SYSTEM_IDENTIFIER", "123456789")
    attestation = {"target": oa.evidence_target(), "input_sha256": payload["input_sha256"],
                   "drills": {f"DR-{n:02d}": {"non_destructive": True,
                              "facilitator": "Synthetic Operator", "completed_at_utc": oa.utc_now(),
                              "evidence_ref": "synthetic-test"} for n in range(1, 9)}}
    path = tmp_path / "synthetic-attestation.json"
    path.write_text(json.dumps(attestation), encoding="utf-8")
    monkeypatch.setenv("PG94_DRILL_ATTESTATIONS_FILE", str(path))
    verified = oa.run_oa5()
    assert all(item.get("non_destructive") is True for item in verified["drills"])
    attestation["input_sha256"] = {}
    path.write_text(json.dumps(attestation), encoding="utf-8")
    assert all("non_destructive" not in item for item in oa.run_oa5()["drills"])


def test_oa6_never_accepts_without_all_stage_reports_and_signoff(tmp_path, monkeypatch):
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    payload = oa.run_oa6(operator_signoff="", approve_final=False)
    assert payload["overall_status"] == "INCOMPLETE"
    assert payload["operator_signoff"]["approval_granted"] is False
    assert payload["cutover_authorized"] is False


def test_oa6_requires_explicit_approve_flag_even_with_operator_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    payload = oa.run_oa6(operator_signoff="Test Operator", approve_final=False)
    assert payload["operator_signoff"]["status"] == "IDENTITY_RECORDED_APPROVAL_PENDING"
    assert payload["overall_status"] == "INCOMPLETE"


def test_python_collector_contains_no_schema_or_data_mutation_statements():
    source = Path(oa.__file__).read_text(encoding="utf-8").lower()
    prohibited = ("insert into ", "update ", "delete from ", "drop database", "create database", "alter system", "truncate ")
    assert not any(token in source for token in prohibited)


def _oa1_acl_rule(sid: str, identity: str, rights: str = "FullControl"):
    return {"Sid": sid, "Identity": identity, "AccessType": "Allow", "Rights": rights, "IsInherited": False}


def _oa1_followup_fixture():
    user_sid = "S-1-5-21-1361336345-3207149167-4003628194-1002"
    group_sid = "S-1-5-21-1361336345-3207149167-4003628194-1010"
    service = {
        "Name": "postgresql-x64-18", "StartName": "NT AUTHORITY\\NetworkService",
        "StartAccountSid": "S-1-5-20", "DataDirectory": r"C:\\Program Files\\PostgreSQL\\18\\data", "State": "Running",
    }
    pg_acl = {
        "Path": service["DataDirectory"], "Exists": True, "IsDirectory": True,
        "IsReparsePoint": False, "Status": "COLLECTED", "Owner": "BUILTIN\\Administrators", "DaclProtected": True,
        "AccessRules": [
            _oa1_acl_rule("S-1-3-0", "CREATOR OWNER"),
            _oa1_acl_rule("S-1-5-18", "NT AUTHORITY\\SYSTEM"),
            _oa1_acl_rule("S-1-5-32-544", "BUILTIN\\Administrators"),
            _oa1_acl_rule("S-1-5-20", "NT AUTHORITY\\NETWORK SERVICE"),
            _oa1_acl_rule(user_sid, "NON-CHALANT\\Darshvici"),
        ],
    }
    app_root = r"C:\\Users\\Darshvici\\StudioProjects\\Xaciona\\data"
    app_acls = []
    for path in (app_root, ntpath.join(app_root, "files"), ntpath.join(app_root, "uploads_tmp")):
        app_acls.append({
            "Path": path, "Exists": True, "IsDirectory": True, "IsReparsePoint": False,
            "Status": "COLLECTED", "Owner": "NON-CHALANT\\Darshvici", "DaclProtected": False,
            "AccessRules": [
                _oa1_acl_rule("S-1-5-18", "NT AUTHORITY\\SYSTEM"),
                _oa1_acl_rule("S-1-5-32-544", "BUILTIN\\Administrators"),
                _oa1_acl_rule(user_sid, "NON-CHALANT\\Darshvici"),
                _oa1_acl_rule(group_sid, "NON-CHALANT\\CodexSandboxUsers", "ReadAndExecute, Synchronize"),
            ],
        })
    return {
        "Workstream": "PG-9.4-OA-1-FollowUp",
        "Host": {"MachineName": "NON-CHALANT", "UserName": "NON-CHALANT\\Darshvici", "UserSid": user_sid},
        "Expected": {
            "PostgreSQLServiceName": "XacionaPostgreSQL18",
            "PostgreSQLServiceAccount": "xaciona_pgsvc18",
            "PostgreSQLDataDirectory": r"C:\\ProgramData\\XACIONA\\PostgreSQL\\18\\data",
        },
        "ExpectedServiceFinding": {"Status": "NOT_FOUND"},
        "PostgreSQLServices": [service],
        "ServiceAccountComparisons": [{"MatchesExpectedAccount": False}],
        "ActualPostgreSQLDataDirectoryAcl": [pg_acl],
        "ApplicationDataResolution": {"SelectedDataDirectory": app_root},
        "ApplicationDataAcl": app_acls,
        "AppAclGroupMembership": [{
            "Group": "CodexSandboxUsers", "Status": "PASS",
            "Members": [
                {"Name": "NON-CHALANT\\CodexSandboxOffline"},
                {"Name": "NON-CHALANT\\CodexSandboxOnline"},
            ],
        }],
    }


def _oa1_exception_fixture():
    return {
        "postgres_service_exception": {
            "approved": True, "host_name": "NON-CHALANT", "service_name": "postgresql-x64-18",
            "service_account": "NT AUTHORITY\\NetworkService", "service_account_sid": "S-1-5-20",
            "data_directory": r"C:\\Program Files\\PostgreSQL\\18\\data",
            "approved_by": "Test Operator", "rationale": "Explicit host-specific staging service deviation approval.",
        },
        "application_data_reader_exception": {
            "approved": True, "host_name": "NON-CHALANT",
            "data_directory": r"C:\\Users\\Darshvici\\StudioProjects\\Xaciona\\data",
            "group_name": "CodexSandboxUsers",
            "group_sid": "S-1-5-21-1361336345-3207149167-4003628194-1010",
            "members": ["NON-CHALANT\\CodexSandboxOffline", "NON-CHALANT\\CodexSandboxOnline"],
            "accepted_rights": "ReadAndExecute, Synchronize",
            "approved_by": "Test Operator", "rationale": "Explicit approval of exact read-only sandbox group membership.",
        },
    }


def _write_oa1_reports(root: Path, followup: dict, initial_status="INCOMPLETE"):
    report_dir = root / "OA1"
    report_dir.mkdir(parents=True, exist_ok=True)
    initial = {
        "Workstream": "PG-9.4-OA-1", "OverallStatus": initial_status,
        "Host": {"MachineName": "NON-CHALANT"},
        "Checks": [
            {"Name": "DPAPI credentials", "Status": "PASS"},
            {"Name": "XACIONA PostgreSQL service identity", "Status": "BLOCKED"},
            {"Name": "Database/application data ACL inventory", "Status": "REVIEW_REQUIRED"},
        ],
    }
    (report_dir / "PG94-OA1-initial.json").write_text(json.dumps(initial), encoding="utf-8")
    (report_dir / "PG94-OA1-FollowUp-latest.json").write_text(json.dumps(followup), encoding="utf-8")


def test_oa1_accepts_only_exactly_approved_host_service_and_read_only_acl_deviations(tmp_path, monkeypatch):
    followup = _oa1_followup_fixture()
    _write_oa1_reports(tmp_path, followup)
    exception_path = tmp_path / "exceptions.json"
    exception_path.write_text(json.dumps(_oa1_exception_fixture()), encoding="utf-8")
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("PG94_OA1_EXCEPTION_FILE", str(exception_path))
    assessment = oa.inspect_oa1()
    assert assessment["status"] == "PASSED_WITH_APPROVED_EXCEPTIONS"
    assert assessment["service_exception_approved_and_matched"] is True
    assert assessment["postgresql_data_acl_status"] == "PASS"
    assert assessment["application_data_acl_status"] == "PASSED_WITH_APPROVED_EXCEPTIONS"


def test_oa1_does_not_accept_unapproved_or_unmatched_exceptions(tmp_path, monkeypatch):
    _write_oa1_reports(tmp_path, _oa1_followup_fixture())
    exception_path = tmp_path / "exceptions.json"
    exception_path.write_text(json.dumps({}), encoding="utf-8")
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("PG94_OA1_EXCEPTION_FILE", str(exception_path))
    assessment = oa.inspect_oa1()
    assert assessment["status"] == "INCOMPLETE"


def test_oa1_rejects_unexpected_postgresql_data_directory_acl_principals(tmp_path, monkeypatch):
    followup = _oa1_followup_fixture()
    followup["ActualPostgreSQLDataDirectoryAcl"][0]["AccessRules"].append(
        _oa1_acl_rule("S-1-1-0", "Everyone", "FullControl")
    )
    _write_oa1_reports(tmp_path, followup)
    exception_path = tmp_path / "exceptions.json"
    exception_path.write_text(json.dumps(_oa1_exception_fixture()), encoding="utf-8")
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("PG94_OA1_EXCEPTION_FILE", str(exception_path))
    assessment = oa.inspect_oa1()
    assert assessment["postgresql_data_acl_status"] == "FAIL"
    assert assessment["status"] == "FAILED"


def test_oa1_does_not_approve_writable_sandbox_acl_even_when_exception_exists(tmp_path, monkeypatch):
    followup = _oa1_followup_fixture()
    for acl in followup["ApplicationDataAcl"]:
        for rule in acl["AccessRules"]:
            if rule["Sid"] == "S-1-5-21-1361336345-3207149167-4003628194-1010":
                rule["Rights"] = "Modify, Synchronize"
    _write_oa1_reports(tmp_path, followup)
    exception_path = tmp_path / "exceptions.json"
    exception_path.write_text(json.dumps(_oa1_exception_fixture()), encoding="utf-8")
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("PG94_OA1_EXCEPTION_FILE", str(exception_path))
    assessment = oa.inspect_oa1()
    assert assessment["application_data_acl_status"] == "FAIL"
    assert assessment["status"] == "FAILED"


def test_oa1_requires_both_initial_and_followup_reports(tmp_path, monkeypatch):
    (tmp_path / "OA1").mkdir()
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    assert oa.inspect_oa1()["status"] == "BLOCKED"


def test_health_check_rejects_remote_redirect_following(monkeypatch):
    monkeypatch.setenv("PG94_APP_HEALTH_URL", "http://127.0.0.1:8484/healthz")
    monkeypatch.setattr(oa, "safe_urlopen", lambda *_a, **_k: (_ for _ in ()).throw(urllib.error.HTTPError("http://127.0.0.1:8484/healthz", 302, "redirect", {}, None)))
    result = oa.check_app_health()
    assert result["status"] == "FAIL"
    assert "redirects are not followed" in result["detail"]



def test_oa6_passes_only_with_all_stage_evidence_and_explicit_operator_signoff(tmp_path, monkeypatch):
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("PG94_EVIDENCE_MAX_AGE_SECONDS", "3600")
    followup = _oa1_followup_fixture()
    _write_oa1_reports(tmp_path, followup)
    exceptions = tmp_path / "exceptions.json"
    exceptions.write_text(json.dumps(_oa1_exception_fixture()), encoding="utf-8")
    monkeypatch.setenv("PG94_OA1_EXCEPTION_FILE", str(exceptions))
    import hashlib
    hashes = {}
    for stage in ("OA2", "OA3", "OA4", "OA5"):
        directory = tmp_path / stage
        directory.mkdir()
        report = {"stage": stage, "schema_version": oa.SCHEMA_VERSION, "overall_status": "PASSED",
                  "generated_utc": oa.utc_now(),
                  "target": oa.evidence_target(),
                  "database_snapshot": {"database": oa.evidence_target()["database"], "user": "xaciona_app",
                                        "system_identifier": "123456789"}}
        if stage == "OA5":
            report["drills"] = [{"drill": f"DR-{n:02d} test", "status": "PASS"} for n in range(1, 9)]
            for drill in report["drills"]:
                drill.update(non_destructive=True, facilitator="Synthetic Operator",
                             completed_at_utc=oa.utc_now(), evidence_ref="synthetic-test")
            report["generated_utc"] = oa.utc_now()
            report["drills"][-1]["evidence"] = {"synthetic_failure_observed": True, "fresh_staging_query_verified": True}
            report["input_sha256"] = hashes
            report["drill_provenance"] = oa.drill_provenance(report["target"], hashes)
            assert oa._validate_stage_report(stage, report)
            report["drills"][0]["non_destructive"] = False
            assert not oa._validate_stage_report(stage, report)
            report["drills"][0]["non_destructive"] = True
        else:
            report["checks"] = [{"name": name, "status": "PASS"} for name in sorted(oa._REQUIRED_CHECKS[stage])]
            if stage == "OA2":
                next(c for c in report["checks"] if c["name"] == "Synthetic alert delivery and acknowledgement")[
                    "evidence"] = _synthetic_delivery_evidence()
        path = directory / f"PG94-{stage}-accepted.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        hashes[stage] = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = oa.run_oa6()["review_sha256"]
    for timestamp in ("", "2026-12-30T12:00:00", "not-a-date", "2999-01-01T00:00:00Z"):
        rejected = oa.run_oa6(operator_signoff="Synthetic Operator", approve_final=True,
                              reviewed_evidence_sha256=digest, approved_at_utc=timestamp)
        assert rejected["overall_status"] == "INCOMPLETE"
        assert rejected["operator_signoff"]["approval_granted"] is False
    payload = oa.run_oa6(operator_signoff="NON-CHALANT\\Darshvici", approve_final=True,
                         reviewed_evidence_sha256=digest, approved_at_utc=oa.utc_now())
    assert payload["overall_status"] == "PASSED"
    assert payload["cutover_authorized"] is False
    assert payload["operator_signoff"]["approval_granted"] is True
    assert payload["failed_check_register"] == []

    # A later upstream report invalidates the drill's recorded inputs.
    upstream = tmp_path / "OA2" / "PG94-OA2-accepted.json"
    upstream.write_text(upstream.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    stale = oa.run_oa6(operator_signoff="Test Operator", approve_final=True)
    assert stale["overall_status"] == "INCOMPLETE"
    assert stale["stage_status"]["OA5"]["status"] == "INCOMPLETE"
    assert stale["operator_signoff"]["approval_granted"] is False


def test_oa6_rejects_mixed_database_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    report = {"stage": "OA2", "schema_version": oa.SCHEMA_VERSION, "overall_status": "PASSED",
              "target": oa.evidence_target(), "database_snapshot": {"database": "different", "user": "xaciona_app"},
              "checks": [{"name": name, "status": "PASS"} for name in oa._REQUIRED_CHECKS["OA2"]]}
    oa.write_report("OA2", report)
    result = oa.run_oa6(operator_signoff="Test Operator", approve_final=True)
    assert result["stage_status"]["OA2"]["status"] == "INCOMPLETE"
    assert result["operator_signoff"]["approval_granted"] is False


def test_stage_summary_cannot_override_missing_or_failed_checks():
    report = {"stage": "OA2", "schema_version": oa.SCHEMA_VERSION, "overall_status": "PASSED", "checks": []}
    assert not oa._validate_stage_report("OA2", report)
    report["checks"] = [{"name": name, "status": "PASS"} for name in oa._REQUIRED_CHECKS["OA2"]]
    assert not oa._validate_stage_report("OA2", report)
    next(c for c in report["checks"] if c["name"] == "Synthetic alert delivery and acknowledgement")[
        "evidence"] = _synthetic_delivery_evidence()
    assert oa._validate_stage_report("OA2", report)
    report["checks"][0]["status"] = "BLOCKED"
    assert not oa._validate_stage_report("OA2", report)
    assert oa.overall_status([]) == "INCOMPLETE"
    assert oa.overall_status([{"status": "UNKNOWN"}]) == "INCOMPLETE"


def test_oa1_exceptions_are_bound_to_exact_host_and_app_data_path(tmp_path, monkeypatch):
    _write_oa1_reports(tmp_path, _oa1_followup_fixture())
    exception = _oa1_exception_fixture()
    exception["application_data_reader_exception"]["host_name"] = "OTHER-HOST"
    exception["application_data_reader_exception"]["data_directory"] = r"D:\\other\\data"
    exception_path = tmp_path / "exceptions.json"
    exception_path.write_text(json.dumps(exception), encoding="utf-8")
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path))
    monkeypatch.setenv("PG94_OA1_EXCEPTION_FILE", str(exception_path))
    assessment = oa.inspect_oa1()
    assert assessment["application_data_acl_status"] == "REVIEW_REQUIRED"
    assert assessment["status"] == "INCOMPLETE"


def test_pool_config_uses_xaciona_environment_precedence_and_aliases(monkeypatch):
    monkeypatch.setenv("DATABASE_POOL_MIN", "1")
    monkeypatch.setenv("DATABASE_POOL_MAX", "6")
    monkeypatch.setenv("DATABASE_POOL_MAX_WAITING", "12")
    monkeypatch.setenv("XACIONA_DB_POOL_MAX", "8")
    config = oa.app_pool_config()
    assert config["pool_min"] == 1
    assert config["pool_max"] == 8
    assert config["max_waiting"] == 12


def test_pool_config_rejects_invalid_idle_lifetime_relationship(monkeypatch):
    monkeypatch.setenv("XACIONA_DB_POOL_MAX_LIFETIME", "120")
    monkeypatch.setenv("XACIONA_DB_POOL_MAX_IDLE", "240")
    with pytest.raises(ValueError, match="cannot be greater than"):
        oa.app_pool_config()


def test_ssl_mode_uses_application_configuration_and_rejects_invalid_values(monkeypatch):
    monkeypatch.delenv("PG94_DB_SSLMODE", raising=False)
    monkeypatch.setenv("DATABASE_SSL_MODE", "verify-full")
    assert oa.configured_sslmode() == "verify-full"
    monkeypatch.setenv("PG94_DB_SSLMODE", "invalid-mode")
    with pytest.raises(ValueError, match="SSL mode"):
        oa.configured_sslmode()


def test_verify_full_disables_gss_for_acceptance_connection(monkeypatch):
    import psycopg
    captured = {}
    connection = SimpleNamespace(execute=lambda _sql: SimpleNamespace(fetchone=lambda: ("123456789",)))
    def connect(**kwargs):
        captured.update(kwargs)
        return connection
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setenv("PG94_DB_PASSWORD", "synthetic-placeholder")
    monkeypatch.setenv("PG94_DB_NAME", "xaciona_pg42_test")
    monkeypatch.setenv("PG94_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("PG94_DB_USER", "xaciona_app")
    oa.connect_db(sslmode="verify-full")
    assert captured["sslmode"] == "verify-full"
    assert captured["gssencmode"] == "disable"


def test_connection_rejects_wrong_cluster_and_closes(monkeypatch):
    import psycopg
    closed = []
    connection = SimpleNamespace(
        execute=lambda _sql: SimpleNamespace(fetchone=lambda: ("999999999",)),
        close=lambda: closed.append(True))
    monkeypatch.setattr(psycopg, "connect", lambda **_kwargs: connection)
    monkeypatch.setenv("PG94_DB_PASSWORD", "synthetic-placeholder")
    monkeypatch.setenv("PG94_DB_NAME", "xaciona_pg42_test")
    monkeypatch.setenv("PG94_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("PG94_DB_USER", "xaciona_app")
    with pytest.raises(RuntimeError, match="cluster identity"):
        oa.connect_db()
    assert closed == [True]


@pytest.mark.parametrize("application_mode", ["prefer", "", "invalid-mode"])
def test_strict_probe_override_does_not_prove_application_configuration(monkeypatch, application_mode):
    monkeypatch.setenv("PG94_DB_SSLMODE", "verify-full")
    monkeypatch.setenv("XACIONA_DB_SSL_MODE", application_mode)
    monkeypatch.setenv("DATABASE_SSL_MODE", "verify-full")
    def unavailable(**_kwargs):
        raise RuntimeError("synthetic unavailable connection")
    monkeypatch.setattr(oa, "connect_db", unavailable)
    result = oa.run_oa3()
    check = next(c for c in result["checks"] if c["name"] == "Application TLS configuration")
    assert check["status"] == "BLOCKED"
    assert check["evidence"]["deployed_worker_verified"] is False


class _PrivilegeLimitedConnection:
    def __init__(self):
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.closed = True
        return False

    def execute(self, sql, params=()):
        normalized = " ".join(str(sql).split())
        if normalized.startswith("SELECT 1, current_setting('transaction_read_only')"):
            return SimpleNamespace(fetchone=lambda: (1, "on"))
        if "current_database(), current_user, current_setting('server_version')" in normalized:
            return SimpleNamespace(fetchone=lambda: ("xaciona_pg42_test", "xaciona_app", "18.7", "on"))
        if "pg_stat_activity" in normalized:
            return SimpleNamespace(fetchone=lambda: (5,))
        if "pg_stat_ssl" in normalized:
            return SimpleNamespace(fetchone=lambda: (False, None, None))
        if "current_setting('max_connections')" in normalized:
            raise PermissionError("permission denied to inspect server setting")
        if "current_setting('superuser_reserved_connections')" in normalized:
            raise PermissionError("permission denied to inspect server setting")
        if "current_setting('reserved_connections'" in normalized:
            return SimpleNamespace(fetchone=lambda: (0,))
        if "current_setting(%s, true)" in normalized:
            setting = params[0]
            if setting in {"data_directory", "log_directory", "logging_collector", "log_filename", "log_destination", "log_rotation_age", "log_rotation_size", "log_truncate_on_rotation"}:
                raise PermissionError("permission denied to inspect server setting")
        return SimpleNamespace(fetchone=lambda: (None,))


def test_db_snapshot_is_partial_when_optional_server_settings_are_restricted():
    snapshot = oa.db_snapshot(_PrivilegeLimitedConnection())
    assert snapshot["database"] == "xaciona_pg42_test"
    assert snapshot["user"] == "xaciona_app"
    assert snapshot["current_cluster_sessions"] == 5
    assert snapshot["max_connections"] is None
    assert snapshot["data_directory"] is None
    assert "max_connections" in snapshot["query_errors"]
    assert snapshot["capacity_snapshot_complete"] is False


def test_oa2_keeps_application_health_pass_when_optional_monitoring_is_restricted(tmp_path, monkeypatch):
    monkeypatch.setattr(oa, "check_app_health", lambda: oa.outcome("Application health endpoint", "PASS", "test"))
    monkeypatch.setattr(oa, "connect_db", lambda **_kwargs: _PrivilegeLimitedConnection())
    monkeypatch.setattr(oa, "send_alert_and_require_ack", lambda **_kwargs: oa.outcome("Synthetic alert delivery and acknowledgement", "BLOCKED", "not configured"))
    monkeypatch.setenv("PG94_APP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PG94_POSTGRES_DATA_DIR", str(tmp_path))
    report = oa.run_oa2()
    by_name = {x["name"]: x for x in report["checks"]}
    assert by_name["PostgreSQL application-role health"]["status"] == "PASS"
    assert by_name["Database monitoring snapshot"]["status"] == "REVIEW_REQUIRED"
    assert by_name["Host and database threshold evaluation"]["status"] == "REVIEW_REQUIRED"


def test_oa4_does_not_start_load_when_server_capacity_is_not_visible(monkeypatch):
    monkeypatch.setattr(oa, "connect_db", lambda **_kwargs: _PrivilegeLimitedConnection())
    monkeypatch.setattr(oa, "pool_load_test", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("load must not run without verified headroom")))
    report = oa.run_oa4()
    by_name = {x["name"]: x for x in report["checks"]}
    assert by_name["PostgreSQL connection capacity"]["status"] == "BLOCKED"
    assert by_name["Controlled read-only connection load"]["status"] == "BLOCKED"
    assert report["load_test"] is None


def test_safe_error_redacts_configured_database_and_webhook_secrets(monkeypatch):
    monkeypatch.setenv("PG94_DB_PASSWORD", "db-secret-for-test")
    monkeypatch.setenv("PG94_ALERT_WEBHOOK_TOKEN", "webhook-secret-for-test")
    item = oa.safe_error(RuntimeError("password=db-secret-for-test token=webhook-secret-for-test"))
    assert "db-secret-for-test" not in item["message"]
    assert "webhook-secret-for-test" not in item["message"]
    assert "[REDACTED]" in item["message"]


def test_postgres_log_directory_resolves_relative_path_and_auto_conf_override(tmp_path):
    data = tmp_path / "pgdata"
    data.mkdir()
    (data / "postgresql.conf").write_text(
        "log_directory = 'logs/main' # comment\ninclude = 'conf.d/extra.conf'\n",
        encoding="utf-8",
    )
    include_dir = data / "conf.d"
    include_dir.mkdir()
    (include_dir / "extra.conf").write_text("log_directory = 'logs/from-include'\n", encoding="utf-8")
    (data / "postgresql.auto.conf").write_text("log_directory = 'logs/from-auto'\n", encoding="utf-8")

    result = oa.resolve_postgresql_log_directory(data)

    assert result is not None
    assert Path(result["path"]) == (data / "logs" / "from-auto").resolve()
    assert result["source"] == "postgresql.conf/postgresql.auto.conf"
    assert result["exists"] is False


def test_postgres_log_directory_uses_postgresql_default_when_unset(tmp_path):
    data = tmp_path / "pgdata"
    data.mkdir()
    (data / "postgresql.conf").write_text("# log_directory is intentionally unset\n", encoding="utf-8")

    result = oa.resolve_postgresql_log_directory(data)

    assert result is not None
    assert Path(result["path"]) == (data / "log").resolve()
    assert result["source"] == "postgresql_default_log_directory"


def test_peer_disconnect_probe_uses_socketpair_and_observes_eof():
    result = oa.probe_closed_peer_connection(timeout=2.0)

    assert result["observed"] is True
    assert result["signal"] == "peer_closed_eof"
    assert result["port"] is None
    assert result["socket_error"] is None
    assert result["method"] == "socketpair_peer_close_eof"
    assert result["error_type"] == "PeerClosedEOF"


def test_peer_disconnect_probe_closes_peer_before_reading(monkeypatch):
    calls = []

    class FakeSocket:
        def __init__(self, name):
            self.name = name
            self.closed = False

        def settimeout(self, value):
            calls.append((self.name, "timeout", value))

        def close(self):
            self.closed = True
            calls.append((self.name, "close"))

        def recv(self, size):
            calls.append((self.name, "recv", size))
            assert peer.closed is True
            return b""

    reader = FakeSocket("reader")
    peer = FakeSocket("peer")

    def fake_socketpair():
        calls.append(("socketpair",))
        return reader, peer

    monkeypatch.setattr(oa.socket, "socketpair", fake_socketpair)
    result = oa.probe_closed_peer_connection(timeout=1.0)

    assert result["observed"] is True
    assert calls[0] == ("socketpair",)
    assert ("peer", "close") in calls
    assert ("reader", "recv", 1) in calls
    assert calls.index(("peer", "close")) < calls.index(("reader", "recv", 1))


def test_peer_disconnect_probe_does_not_treat_timeout_as_eof(monkeypatch):
    class FakeSocket:
        def settimeout(self, _timeout):
            pass
        def close(self):
            pass
        def recv(self, _size):
            raise TimeoutError("peer did not close")

    reader = FakeSocket()
    peer = FakeSocket()
    monkeypatch.setattr(oa.socket, "socketpair", lambda: (reader, peer))

    result = oa.probe_closed_peer_connection(timeout=1.0, max_attempts=1)

    assert result["observed"] is False
    assert result["signal"] is None
    assert result["error_type"] == "TimeoutError"
    assert result["method"] == "socketpair_peer_close_eof"


def test_peer_disconnect_probe_does_not_treat_unexpected_data_as_eof(monkeypatch):
    class FakeSocket:
        def settimeout(self, _timeout):
            pass
        def close(self):
            pass
        def recv(self, _size):
            return b"x"

    monkeypatch.setattr(oa.socket, "socketpair", lambda: (FakeSocket(), FakeSocket()))
    result = oa.probe_closed_peer_connection(timeout=1.0, max_attempts=1)

    assert result["observed"] is False
    assert result["signal"] == "unexpected_data"
    assert result["error_type"] == "UnexpectedPeerData"


def test_peer_disconnect_probe_records_socketpair_creation_error(monkeypatch):
    monkeypatch.setattr(oa.socket, "socketpair", lambda: (_ for _ in ()).throw(OSError(10050, "network down")))
    result = oa.probe_closed_peer_connection(timeout=1.0, max_attempts=1)

    assert result["observed"] is False
    assert result["socket_error"] == 10050
    assert result["error_type"] == "OSError"


def test_oa5_dr08_uses_peer_eof_and_records_recovery_evidence(tmp_path, monkeypatch):
    stage_data = {
        "OA2": {
            "checks": [
                {"name": "PostgreSQL application-role health", "status": "PASS", "detail": "ready"},
                {"name": "Synthetic alert delivery and acknowledgement", "status": "PASS", "detail": "ack"},
            ]
        },
        "OA3": {
            "checks": [
                {"name": "TLS certificate and hostname validation", "status": "PASS", "detail": "tls"},
                {"name": "Backup artifact and retention inventory", "status": "PASS", "detail": "backup"},
            ]
        },
        "OA4": {
            "checks": [
                {"name": "Controlled read-only connection load", "status": "PASS", "detail": "load", "evidence": {"successes": 16}}
            ]
        },
    }
    monkeypatch.setenv("PG94_REPORT_ROOT", str(tmp_path / "reports"))
    for stage, report in stage_data.items():
        oa.write_report(stage, report)
    monkeypatch.setattr(oa, "validate_target", lambda: ("127.0.0.1", 5432, "xaciona_pg42_test", "xaciona_app", "test-only"))
    monkeypatch.setenv("PG94_APP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PG94_POSTGRES_DATA_DIR", str(tmp_path))

    class FakeConnection:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def execute(self, _sql):
            return SimpleNamespace(fetchone=lambda: (1,))

    monkeypatch.setattr(oa, "connect_db", lambda **_kwargs: FakeConnection())

    payload = oa.run_oa5()
    drill = next(item for item in payload["drills"] if item["drill"].startswith("DR-08"))

    assert drill["status"] == "PASS"
    assert drill["evidence"]["synthetic_failure_observed"] is True
    assert drill["evidence"]["synthetic_failure_type"] == "peer_closed_eof"
    assert drill["evidence"]["synthetic_probe_signal"] == "peer_closed_eof"
    assert drill["evidence"]["synthetic_probe_socket_error"] is None
    assert drill["evidence"]["synthetic_probe_method"] == "socketpair_peer_close_eof"
    assert drill["evidence"]["synthetic_port"] is None
    assert drill["evidence"]["synthetic_probe_error_type"] == "PeerClosedEOF"
    assert drill["evidence"]["recovery_error"] is None
