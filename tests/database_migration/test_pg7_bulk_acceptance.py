from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.database_migration.pg7_recovery import PG74Error, _plan as recovery_plan
from tools.database_migration.pg7_audit import PG75Error, _plan as audit_plan
from tools.database_migration.pg7_hardening import PG76Error, _validate_privileges
from tools.database_migration.pg7_runtime_acceptance import (
    PG77Error, _same_origin_headers, _safe_response_diagnostic,
    _safe_runtime_exception_diagnostic, _verify_prerequisites,
)
from tools.database_migration.pg7_integrity import PG78Error, _require_reports


def _digest(rows: int, value: str) -> dict[str, object]:
    import hashlib
    return {"rows": rows, "sha256": hashlib.sha256(b"").hexdigest() if rows == 0 else value * 64}


def test_pg74_plan_only_inserts_into_empty_tables():
    src = {"tables": {"totp_recovery_codes": _digest(12, "a"), "security_verification_grants": _digest(0, "b")}}
    dst = {"totp_recovery_codes": _digest(0, "c"), "security_verification_grants": _digest(0, "d")}
    assert recovery_plan(src, dst, "totp_recovery_codes") == "insert_source_snapshot"
    assert recovery_plan(src, dst, "security_verification_grants") == "already_matches_source"


def test_pg74_plan_rejects_partial_conflicting_target():
    src = {"tables": {"totp_recovery_codes": _digest(12, "a")}}
    dst = {"totp_recovery_codes": _digest(2, "b")}
    with pytest.raises(PG74Error):
        recovery_plan(src, dst, "totp_recovery_codes")


def test_pg75_plan_requires_pg72_security_state_to_match():
    src = {"security_state": _digest(2, "a"), "tables": {"security_audit_events": _digest(33, "b"),
           "security_audit_checkpoints": _digest(1, "c"), "security_audit_chain_state": _digest(1, "d"),
           "security_audit_alerts": _digest(0, "e")}}
    dst = {"security_state": _digest(1, "f"), "tables": {k: _digest(0, "0") for k in src["tables"]}}
    with pytest.raises(PG75Error):
        audit_plan(src, dst)


def test_pg75_plan_rejects_mixed_partially_imported_audit_chain():
    tables = {"security_audit_events": _digest(33, "b"), "security_audit_checkpoints": _digest(1, "c"),
              "security_audit_chain_state": _digest(1, "d"), "security_audit_alerts": _digest(0, "e")}
    src = {"security_state": _digest(2, "a"), "tables": tables}
    dst = {"security_state": _digest(2, "a"), "tables": dict(tables)}
    dst["tables"]["security_audit_events"] = _digest(0, "0")
    with pytest.raises(PG75Error):
        audit_plan(src, dst)


def _valid_privilege_snapshot():
    names = ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state",
             "security_audit_alerts", "security_state", "security_events", "totp_recovery_codes",
             "security_verification_grants", "rate_limit_buckets", "server_settings",
             "users", "login_challenges", "sessions")
    tables = {}
    for name in names:
        if name.startswith("security_audit_") or name == "security_state":
            tables[name] = {"select": True, "insert": False, "update": False, "delete": False,
                            "truncate": False, "references": False, "trigger": False}
        elif name == "security_events":
            tables[name] = {"select": True, "insert": True, "update": False, "delete": True,
                            "truncate": False, "references": False, "trigger": False}
        elif name in {"totp_recovery_codes", "security_verification_grants"}:
            tables[name] = {"select": True, "insert": True, "update": True, "delete": True,
                            "truncate": False, "references": False, "trigger": False}
        elif name == "server_settings":
            tables[name] = {"select": False, "insert": False, "update": False, "delete": False,
                            "truncate": False, "references": False, "trigger": False}
        elif name == "users":
            tables[name] = {"select": True, "insert": False, "update": False, "delete": False,
                            "truncate": False, "references": False, "trigger": False}
        elif name in {"login_challenges", "sessions"}:
            tables[name] = {"select": True, "insert": True, "update": True, "delete": True,
                            "truncate": False, "references": False, "trigger": False}
        else:
            tables[name] = {"select": True, "insert": True, "update": True, "delete": True,
                            "truncate": False, "references": False, "trigger": False}
    funcs = ("pg7_lock_audit_chain_state", "pg7_append_audit_event", "pg7_next_audit_checkpoint_id",
             "pg7_archive_audit_prefix", "pg7_record_audit_integrity_alert", "pg7_ack_audit_alert",
             "pg7_set_rate_limit_cleanup_at", "pg7_set_storage_limit_gb")
    return {"tables": tables, "functions": [{"name": f, "security_definer": True, "search_path_pinned": True,
            "app_execute": True, "owner": "xaciona_owner", "public_execute": False} for f in funcs],
            "sequences": {"security_events": {"found": True, "usage": True, "select": False, "update": False},
                          "totp_recovery_codes": {"found": True, "usage": True, "select": False, "update": False}},
            "migration_ledger_access": False, "schema_create": False,
            "server_settings_select_columns": {"key": True, "value": True, "updated_at": False, "updated_by_user_id": False},
            "users_update_columns": {
                "id": False, "username": False, "display_name": False, "password_hash": False,
                "is_admin": False, "is_active": True, "created_at": False, "bio": False,
                "avatar_mime": False, "avatar_blob": False, "username_updated_at": False,
                "deactivated_until": True, "totp_enabled": False, "totp_secret_enc": False,
                "totp_pending_secret_enc": False, "totp_last_counter": True,
            },
            "users_column_privileges": {
                column: {"insert": False, "references": False}
                for column in (
                    "id", "username", "display_name", "password_hash", "is_admin", "is_active",
                    "created_at", "bio", "avatar_mime", "avatar_blob", "username_updated_at",
                    "deactivated_until", "totp_enabled", "totp_secret_enc",
                    "totp_pending_secret_enc", "totp_last_counter",
                )
            },
            "application_role": {"login": True, "superuser": False, "createdb": False, "createrole": False,
                                  "replication": False, "bypassrls": False, "inherit": False},
            "owner_role": {"login": False, "superuser": False, "createdb": False, "createrole": False,
                           "replication": False, "bypassrls": False},
            "application_role_memberships": 0}


def test_pg76_accepts_exact_least_privilege_policy():
    _validate_privileges(_valid_privilege_snapshot())



def test_pg76_rejects_missing_users_select():
    snapshot = _valid_privilege_snapshot()
    snapshot["tables"]["users"]["select"] = False
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_table_wide_users_update():
    snapshot = _valid_privilege_snapshot()
    snapshot["tables"]["users"]["update"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_unreviewed_users_column_update():
    snapshot = _valid_privilege_snapshot()
    snapshot["users_update_columns"]["password_hash"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_missing_login_challenge_or_session_crud():
    snapshot = _valid_privilege_snapshot()
    snapshot["tables"]["login_challenges"]["insert"] = False
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_direct_audit_event_insert():
    snapshot = _valid_privilege_snapshot()
    snapshot["tables"]["security_audit_events"]["insert"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_unpinned_security_definer_function():
    snapshot = _valid_privilege_snapshot()
    snapshot["functions"][0]["search_path_pinned"] = False
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def _write_report(path: Path, phase: str, mode: str, *, status="passed", **extra):
    payload = {"phase": phase, "mode": mode, "status": status,
               "target": {"database": "xaciona_pg42_test"},
               "sqlite_source_modified": False, "production_cutover_authorized": False, **extra}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_pg77_requires_pg75_release_and_pg76_0004_auth_runtime_permissions(tmp_path):
    p75 = _write_report(tmp_path / "p75.json", "PG-7.5", "verify_only",
                        audit_chain={"status": "verified"},
                        startup_guard={"released": True, "ready_marker_signed": True})
    p76 = _write_report(tmp_path / "p76.json", "PG-7.6", "verify_only",
                        schema_migrations={"current_version": "0004"})
    assert _verify_prerequisites("xaciona_pg42_test", p75, p76)


def test_pg77_blocks_without_signed_startup_release(tmp_path):
    p75 = _write_report(tmp_path / "p75.json", "PG-7.5", "verify_only",
                        audit_chain={"status": "verified"}, startup_guard={"released": False, "ready_marker_signed": False})
    p76 = _write_report(tmp_path / "p76.json", "PG-7.6", "verify_only",
                        schema_migrations={"current_version": "0004"})
    with pytest.raises(PG77Error):
        _verify_prerequisites("xaciona_pg42_test", p75, p76)


def test_pg77_rejects_pg76_0003_even_when_pg75_startup_is_released(tmp_path):
    p75 = _write_report(tmp_path / "p75.json", "PG-7.5", "verify_only",
                        audit_chain={"status": "verified"},
                        startup_guard={"released": True, "ready_marker_signed": True})
    p76 = _write_report(tmp_path / "p76.json", "PG-7.6", "verify_only",
                        schema_migrations={"current_version": "0003"})
    with pytest.raises(PG77Error, match="0004"):
        _verify_prerequisites("xaciona_pg42_test", p75, p76)


def test_pg78_requires_pg76_and_pg77_same_target(tmp_path):
    p76 = _write_report(tmp_path / "p76.json", "PG-7.6", "verify_only")
    p77 = _write_report(tmp_path / "p77.json", "PG-7.7", "runtime_acceptance")
    assert _require_reports("xaciona_pg42_test", p76, p77)


def test_pg78_rejects_runtime_report_that_authorizes_cutover(tmp_path):
    p76 = _write_report(tmp_path / "p76.json", "PG-7.6", "verify_only")
    p77 = _write_report(tmp_path / "p77.json", "PG-7.7", "runtime_acceptance",
                        production_cutover_authorized=True)
    with pytest.raises(PG78Error):
        _require_reports("xaciona_pg42_test", p76, p77)


def test_pg76_rejects_public_execute_on_security_definer_functions():
    snapshot = _valid_privilege_snapshot()
    snapshot["functions"][0]["public_execute"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_unexpected_pg7_function():
    snapshot = _valid_privilege_snapshot()
    snapshot["functions"].append({"name": "pg7_unreviewed_function", "security_definer": True,
                                  "search_path_pinned": True, "app_execute": True,
                                  "owner": "xaciona_owner", "public_execute": False})
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_runtime_role_with_membership():
    snapshot = _valid_privilege_snapshot()
    snapshot["application_role_memberships"] = 1
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_rejects_direct_rate_limit_truncate():
    snapshot = _valid_privilege_snapshot()
    snapshot["tables"]["rate_limit_buckets"]["truncate"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg75_requires_pg73_and_pg74_verified_snapshots_to_match_source(monkeypatch):
    import hashlib
    import tools.database_migration.pg7_audit as pg75

    class _Row(tuple):
        pass

    class _Cursor:
        def fetchall(self):
            return [_Row(("rate_limit_last_cleanup_at", "123", 123, None))]

    class _Source:
        def execute(self, query, params=()):
            assert "rate_limit_last_cleanup_at" in query
            return _Cursor()

    digests = {
        "rate_limit_buckets": _digest(11, "a"),
        "security_events": _digest(0, "0"),
        "totp_recovery_codes": _digest(12, "b"),
        "security_verification_grants": _digest(0, "0"),
    }

    def fake_digest_rows(_source, table, _columns):
        return digests[table]

    monkeypatch.setattr(pg75, "digest_rows", fake_digest_rows)
    digest = hashlib.sha256()
    pg75._hash_record(digest, ("rate_limit_last_cleanup_at", "123", 123, None))
    cleanup = {"rows": 1, "sha256": digest.hexdigest()}
    pg73 = {"source_inventory": {
        "tables": {k: digests[k] for k in ("rate_limit_buckets", "security_events")},
        "rate_limit_last_cleanup_at": cleanup,
    }}
    pg74 = {"source_inventory": {"tables": {
        "totp_recovery_codes": digests["totp_recovery_codes"],
        "security_verification_grants": digests["security_verification_grants"],
    }}}

    result = pg75._verify_prior_security_source_snapshots(_Source(), pg73, pg74)
    assert result["pg73_rate_limit_snapshot_unchanged"] is True
    assert result["pg74_recovery_snapshot_unchanged"] is True

    changed_pg73 = json.loads(json.dumps(pg73))
    changed_pg73["source_inventory"]["tables"]["rate_limit_buckets"]["sha256"] = "f" * 64
    with pytest.raises(PG75Error):
        pg75._verify_prior_security_source_snapshots(_Source(), changed_pg73, pg74)


def test_pg76_rejects_function_without_pinned_search_path():
    snapshot = _valid_privilege_snapshot()
    snapshot["functions"][0]["search_path_pinned"] = False
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg75_empty_source_alert_table_is_a_safe_noop_during_initial_import():
    source_tables = {
        "security_audit_events": _digest(33, "b"),
        "security_audit_checkpoints": _digest(1, "c"),
        "security_audit_chain_state": _digest(1, "d"),
        "security_audit_alerts": _digest(0, "0"),
    }
    source = {"security_state": _digest(2, "a"), "tables": source_tables}
    target = {"security_state": _digest(2, "a"), "tables": {
        key: _digest(0, "0") for key in source_tables
    }}
    plans = audit_plan(source, target)
    assert plans["security_audit_events"] == "insert_source_snapshot"
    assert plans["security_audit_alerts"] == "no_op_both_empty"


def test_pg75_still_rejects_partially_imported_nonempty_tables():
    source_tables = {
        "security_audit_events": _digest(33, "b"),
        "security_audit_checkpoints": _digest(1, "c"),
        "security_audit_chain_state": _digest(1, "d"),
        "security_audit_alerts": _digest(2, "e"),
    }
    source = {"security_state": _digest(2, "a"), "tables": source_tables}
    target = {"security_state": _digest(2, "a"), "tables": dict(source_tables)}
    target["tables"] = dict(target["tables"])
    target["tables"]["security_audit_events"] = _digest(0, "0")
    with pytest.raises(PG75Error):
        audit_plan(source, target)


def test_pg77_testclient_origin_header_matches_base_url():
    assert _same_origin_headers("http://127.0.0.1") == {"Origin": "http://127.0.0.1"}
    assert _same_origin_headers("https://localhost:8443/") == {"Origin": "https://localhost:8443"}


def test_pg77_testclient_origin_rejects_unsafe_base_url():
    for value in ("file:///tmp/app", "http://user:pass@localhost", "http://localhost/path?x=1"):
        with pytest.raises(PG77Error):
            _same_origin_headers(value)


def test_pg77_response_diagnostic_excludes_unrelated_response_data():
    class Response:
        status_code = 403
        headers = {"X-Xaciona-Request-ID": "request-123"}

        @staticmethod
        def json():
            return {"code": "ORIGIN_REQUIRED", "detail": "A valid same-origin Origin or Referer is required.",
                    "password": "never-report-this"}

    result = _safe_response_diagnostic(Response())
    assert "HTTP 403" in result
    assert "ORIGIN_REQUIRED" in result
    assert "same-origin" in result
    assert "never-report-this" not in result
    assert "password" not in result


def test_pg77_rate_limit_failure_capture_reports_safe_postgres_diagnostics():
    import logging
    from tools.database_migration.pg7_runtime_acceptance import (
        _RateLimitFailureCapture,
        _format_rate_limit_failure,
    )

    class FakeDiag:
        message_primary = 'permission denied for table rate_limit_buckets'
        schema_name = 'xaciona'
        table_name = 'rate_limit_buckets'
        column_name = None
        constraint_name = None
        routine_name = None

    class FakeDatabaseError(Exception):
        sqlstate = '42501'
        diag = FakeDiag()

    handler = _RateLimitFailureCapture()
    try:
        try:
            raise FakeDatabaseError('sensitive bind values must not be included')
        except FakeDatabaseError:
            record = logging.LogRecord(
                name='xaciona.security', level=logging.ERROR, pathname=__file__,
                lineno=1, msg='Persistent rate-limit service failed while processing %s',
                args=('/api/login',), exc_info=__import__('sys').exc_info(),
            )
            handler.emit(record)
        assert handler.details == {
            'exception_type': 'FakeDatabaseError',
            'sqlstate': '42501',
            'message_primary': 'permission denied for table rate_limit_buckets',
            'schema_name': 'xaciona',
            'table_name': 'rate_limit_buckets',
        }
        formatted = _format_rate_limit_failure(handler.details)
        assert 'sqlstate=42501' in formatted
        assert 'rate_limit_buckets' in formatted
        assert 'sensitive bind values' not in formatted
    finally:
        handler.close()


def test_pg76_rejects_users_column_insert_or_references_privileges():
    snapshot = _valid_privilege_snapshot()
    snapshot["users_column_privileges"]["password_hash"]["insert"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)

    snapshot = _valid_privilege_snapshot()
    snapshot["users_column_privileges"]["id"]["references"] = True
    with pytest.raises(PG76Error):
        _validate_privileges(snapshot)


def test_pg76_requires_complete_users_column_privilege_inventory():
    snapshot = _valid_privilege_snapshot()
    snapshot.pop("users_column_privileges")
    with pytest.raises(PG76Error, match="inventory is incomplete"):
        _validate_privileges(snapshot)


def test_pg77_runtime_exception_diagnostic_is_bounded_and_excludes_sql_text():
    class Diagnostic:
        message_primary = "permission denied for table users"
        schema_name = "xaciona"
        table_name = "users"
        column_name = None
        constraint_name = None
        routine_name = None

    class DatabaseError(Exception):
        sqlstate = "42501"
        diag = Diagnostic()

    rendered = _safe_runtime_exception_diagnostic(DatabaseError("secret sql bind value must not appear"))
    assert "sqlstate=42501" in rendered
    assert "message_primary=permission denied for table users" in rendered
    assert "schema_name=xaciona" in rendered
    assert "secret sql bind value" not in rendered


def test_pg77_runtime_error_message_is_bounded():
    rendered = _safe_runtime_exception_diagnostic(PG77Error("safe runtime failure"))
    assert rendered == "safe runtime failure"
