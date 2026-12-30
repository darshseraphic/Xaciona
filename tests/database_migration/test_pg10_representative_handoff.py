import os
from pathlib import Path

import pytest

from tools.database_migration import pg10_representative_handoff as handoff
from tools.database_migration.pg10_representative_intake import IntakeError


def test_prepare_stops_before_target_on_invalid_source(monkeypatch, tmp_path):
    calls = []
    authorization = tmp_path / "auth"
    authorization.write_text("synthetic", encoding="utf-8")
    monkeypatch.setattr(handoff.intake, "_protect", lambda path, *_a, **_k: path)
    monkeypatch.setattr(handoff.intake, "verify_capture", lambda *a: calls.append("capture"))
    monkeypatch.setattr(handoff.intake, "snapshot", lambda *a: calls.append("snapshot"))
    monkeypatch.setattr(handoff.intake, "validate", lambda *a: {"status": "review_required"})
    monkeypatch.setattr(handoff.intake, "target_preflight", lambda *a: calls.append("target"))
    with pytest.raises(IntakeError, match="source_validation_blocked"):
        handoff.prepare(authorization, tmp_path, tmp_path / "capture", tmp_path / "run")
    assert calls == ["capture", "snapshot"]


def test_prepare_reuses_existing_utilities_in_order(monkeypatch, tmp_path):
    calls = []
    auth = tmp_path / "auth"
    auth.write_text("synthetic", encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(handoff.intake, "_protect", lambda path, *_a, **_k: path)
    for name, status in (("verify_capture", "passed"), ("snapshot", "passed"),
                         ("validate", "ready_for_owner_review"), ("prepare_migration_copy", "passed"),
                         ("target_preflight", "passed")):
        def operation(*args, name=name, status=status):
            calls.append(name)
            return {"status": status}
        monkeypatch.setattr(handoff.intake, name, operation)
    assert handoff.prepare(auth, tmp_path, tmp_path / "capture", run)["status"] == "prepared"
    assert calls == ["verify_capture", "snapshot", "validate", "prepare_migration_copy", "target_preflight"]
    assert handoff._prepared_authorization(auth, tmp_path, run) == run


@pytest.mark.parametrize("field", ["source_sha256", "target"])
def test_prepared_authorization_rejects_changed_input(monkeypatch, tmp_path, field):
    import json

    monkeypatch.setattr(handoff.intake, "_protect", lambda path, *_a, **_k: path)
    auth = tmp_path / "auth"
    auth.write_text(json.dumps({"source_sha256": "a" * 64, "target": "first"}), encoding="utf-8")
    (tmp_path / "handoff-prepared.json").write_text(json.dumps({"status": "prepared",
        "authorization_sha256": handoff.intake._sha(auth)}), encoding="utf-8")
    changed = json.loads(auth.read_text(encoding="utf-8"))
    changed[field] = "changed"
    auth.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(IntakeError, match="prepared_authorization_mismatch"):
        handoff._prepared_authorization(auth, tmp_path, tmp_path)


def test_child_environment_drops_unapproved_configuration(monkeypatch, tmp_path):
    for name in ("PGSERVICE", "PGPASSWORD", "DATABASE_URL", "XACIONA_PG7_DISPOSABLE_PORT", "XACIONA_PG94_WARNING_WEBHOOK_URL",
                 "XACIONA_DB_PASSWORD", "XACIONA_DB_NAME"):
        monkeypatch.setenv(name, "unapproved")
    monkeypatch.setenv("XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD", "synthetic-migrator")
    monkeypatch.setenv("XACIONA_REPRESENTATIVE_APP_PASSWORD", "synthetic-app")
    monkeypatch.setattr(handoff.intake, "_inside", lambda root, value: root / "ca.crt")
    auth = {"target": {"host": "127.0.0.1", "port": 5439,
                       "database": "xaciona_pg42_rehearsal_123456789abc_test", "system_identifier": "123",
                       "ca_certificate": "approved-ca.crt"}}
    env = handoff.child_environment(auth, tmp_path, tmp_path / "run", "a" * 24)
    assert not any(k.upper().startswith(("PG", "XACIONA_PG94_")) for k in env)
    assert "DATABASE_URL" not in env and "XACIONA_DB_PASSWORD" not in env
    assert env["XACIONA_DB_SSL_MODE"] == "verify-full"
    assert env["XACIONA_PG7_DISPOSABLE_PORT"] == str(auth["target"]["port"])
    assert "127.0.0.1" in env["XACIONA_ALLOWED_HOSTS"].split(",")
    assert env["XACIONA_DB_NAME"] == auth["target"]["database"]
    assert "XACIONACHAT_DATA" not in env


@pytest.mark.parametrize("safe", [True, False])
def test_probe_sequence_alignment_only_advances_when_needed(monkeypatch, safe):
    from contextlib import nullcontext
    from tools.database_migration import pg7_bulk_common as bulk
    import app.database.backends.postgresql as pg
    import app.database.config as config
    target = {"database": "approved", "host": "127.0.0.1", "port": 5439, "system_identifier": "123"}
    monkeypatch.setattr(handoff.intake, "_readonly_target", lambda *_: nullcontext())
    monkeypatch.setenv("XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD", "synthetic")
    statements, advances = [], []
    class Connection:
        def execute(self, statement):
            statements.append(statement)
            return self
        def fetchone(self):
            return ("approved", "xaciona_migrator", "127.0.0.1", 5439, "123")
    class Backend:
        def __init__(self, settings): pass
        def transaction(self): return nullcontext(Connection())
        def close(self): pass
    from dataclasses import dataclass
    @dataclass
    class Settings:
        postgres_database: str = "approved"
        postgres_host: str = "127.0.0.1"
        postgres_port: int = 5439
        postgres_user: str = "xaciona_app"
        postgres_password: str = "synthetic"
    monkeypatch.setattr(config, "load_database_settings", Settings)
    monkeypatch.setattr(pg, "PostgreSQLBackend", Backend)
    monkeypatch.setattr(bulk, "sequence_snapshot", lambda *_: {"found": True, "safe": safe})
    monkeypatch.setattr(bulk, "advance_sequence", lambda *a: advances.append(a) or {"safe": True})
    result = handoff.align_probe_audit_sequence({"target": target}, None)
    assert result == {"status": "passed", "alignment_required": not safe, "next_value_safe": True}
    assert len(advances) == int(not safe)
    assert any("LOCK TABLE" in s for s in statements)


def test_execute_rejects_missing_key_approval_before_subprocess(monkeypatch, tmp_path):
    monkeypatch.setattr(handoff.intake, "load_authorization", lambda *a: {"allowed_actions": []})
    monkeypatch.setattr(handoff.subprocess, "run", lambda *a, **k: pytest.fail("unexpected execution"))
    with pytest.raises(IntakeError, match="original_key_access_required"):
        handoff.execute(tmp_path / "auth", tmp_path, tmp_path / "capture", tmp_path / "run")


@pytest.mark.parametrize("missing", ["execute_migration", "stage_original_keys", "runtime_synthetic_probes", "key_reference", "expiry"])
def test_execution_needs_each_separate_approval(monkeypatch, tmp_path, missing):
    import json
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(handoff.intake, "_protect", lambda path, *_a, **_k: path)
    monkeypatch.setattr(handoff.subprocess, "run", lambda *a, **k: pytest.fail("unexpected execution"))
    actions = ["snapshot", "prepare_migration_copy", "execute_migration", "stage_original_keys", "runtime_synthetic_probes"]
    if missing in actions:
        actions.remove(missing)
    auth = {"version": 1, "source_kind": "owner-provided-offline-copy", "offline_copy_attested": True,
            "no_cloud_sync_attested": True, "approved_by": "test", "approval_reference": "test",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=-1 if missing == "expiry" else 1)).isoformat(),
            "allowed_actions": actions, "key_access_reference": "" if missing == "key_reference" else "test",
            "encryption_at_rest": {"status": "not-required-by-owner", "evidence_reference": "test"}}
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(IntakeError, match="authorization_required|original_key_access_required"):
        handoff.execute(path, tmp_path, tmp_path / "capture", tmp_path / "run")


def test_security_rejects_unbound_connection_before_staging(monkeypatch, tmp_path):
    from tools.database_migration.pg10_security_rehearsal import run_security
    auth = {"allowed_actions": ["execute_migration", "stage_original_keys"],
            "key_access_reference": "synthetic-approval",
            "target": {"database": "approved", "port": 5439, "ca_certificate": "ca.crt"}}
    monkeypatch.setattr(handoff.intake, "load_authorization", lambda *_a: auth)
    monkeypatch.setattr(handoff.intake, "_inside", lambda *_a: tmp_path / "ca.crt")
    monkeypatch.setenv("XACIONA_DB_NAME", "approved")
    monkeypatch.setenv("XACIONA_DB_HOST", "other-host")
    with pytest.raises(ValueError, match="Approved representative key staging"):
        run_security(output=tmp_path, source=tmp_path / "migration-data" / "officechat.db",
                     source_data=tmp_path / "migration-data", target_data=tmp_path / "target-data",
                     database="approved", port=5439, cert=tmp_path / "ca.crt", app_password="synthetic",
                     migrator_password="synthetic", representative_authorization=tmp_path / "auth",
                     protected_root=tmp_path)


def test_representative_acl_covers_all_pg71_paths(monkeypatch, tmp_path):
    from tools.database_migration.pg10_security_rehearsal import _representative_acl
    from tools.database_migration import pg7_synthetic_windows as windows
    data, source, credential = tmp_path / "data", tmp_path / "officechat.db", tmp_path / "credential.dpapi"
    monkeypatch.setattr(handoff.intake, "_protect", lambda path, root: path)
    def assess(paths, *, allow_sandbox_read):
        assert allow_sandbox_read is False
        assert paths["migrator_credential"] == credential
        assert paths["secrets_directory"] == data
        assert paths["report_directory"] == tmp_path
        assert set(paths) == {"audit", "rate_limit", "totp", "data_directory", "sqlite_database",
                              "xaciona_root", "secrets_directory", "migrator_credential", "report_directory"}
        return {name: {"reparse_point": False, "unexpected_allow_count": 0} for name in paths}
    monkeypatch.setattr(windows, "assess", assess)
    assert all(item["status"] == "secure" for item in
               _representative_acl(tmp_path, source, data, tmp_path, credential).values())
    with pytest.raises(ValueError, match="credential reference"):
        _representative_acl(tmp_path, source, data, tmp_path, None)


def test_runtime_rejects_changed_application_endpoint(monkeypatch, tmp_path):
    from contextlib import nullcontext
    import psycopg
    monkeypatch.setattr(handoff.intake, "_WORKER_LIVE_EXCLUSION", None)
    auth = {"allowed_actions": ["runtime_synthetic_probes"],
            "target": {"database": "approved", "host": "127.0.0.1", "port": 5439,
                       "ca_certificate": "ca.crt", "system_identifier": "123"}}
    monkeypatch.setenv("XACIONA_HANDOFF_EXCLUDED_DATA_DIR", str(tmp_path / "live"))
    monkeypatch.setenv("XACIONA_DB_NAME", "approved")
    monkeypatch.setenv("XACIONA_DB_USER", "xaciona_app")
    monkeypatch.setenv("XACIONA_DB_BACKEND", "postgresql")
    monkeypatch.setenv("XACIONA_DB_HOST", "other-host")
    monkeypatch.setenv("XACIONA_DB_PORT", "5439")
    monkeypatch.setenv("XACIONA_DB_SSL_MODE", "verify-full")
    monkeypatch.setenv("XACIONA_DB_SSL_ROOT_CERT", str(tmp_path / "ca.crt"))
    monkeypatch.setenv("XACIONACHAT_DATA", str(tmp_path / "target-data"))
    monkeypatch.setattr(handoff.intake, "load_authorization", lambda *_a: auth)
    monkeypatch.setattr(handoff.intake, "_protect", lambda path, *_a, **_k: path)
    monkeypatch.setattr(handoff, "_prepared_authorization", lambda _a, _r, run: run)
    monkeypatch.setattr(handoff.intake, "_inside", lambda *_a: tmp_path / "ca.crt")
    monkeypatch.setattr(handoff.intake, "_readonly_target", lambda *_a: nullcontext())
    monkeypatch.setattr(handoff, "_record", lambda *_a: {"status": "passed"})
    monkeypatch.setattr(psycopg, "connect", lambda **_k: pytest.fail("unexpected connection"))
    with pytest.raises(IntakeError, match="isolated_runtime_required"):
        handoff.runtime_checks(tmp_path / "auth", tmp_path, tmp_path)
