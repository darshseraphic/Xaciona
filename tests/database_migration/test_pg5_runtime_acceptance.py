from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tools.database_migration.pg5_runtime_acceptance import (
    RuntimeAcceptanceError,
    _eligible_user,
    _recv_matching,
    _row_dict,
    _session_cookie_values,
    _write_report,
)


class FakeCore:
    COOKIE = "oc_session"

    @staticmethod
    def hash_token(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def csrf_token_hash(value: str) -> str:
        return hashlib.sha256(("csrf:" + value).encode("utf-8")).hexdigest()

    @staticmethod
    def _user_totp_ready(_user):
        return True


class FakeWebSocket:
    def __init__(self, items):
        self.items = iter(items)

    def receive_json(self):
        return next(self.items)


class FakeRow(dict):
    def keys(self):
        return super().keys()


def test_runtime_cookie_values_are_hashed_and_session_id_is_unique() -> None:
    values = _session_cookie_values(FakeCore, 9, 1234)
    assert len(values) == 5
    raw_token, raw_csrf, token_hash, csrf_hash, session_id = values
    assert raw_token and raw_csrf and raw_token not in token_hash
    assert token_hash == hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    assert csrf_hash == hashlib.sha256(("csrf:" + raw_csrf).encode("utf-8")).hexdigest()
    assert session_id.startswith("pg5-probe-")


def test_runtime_fixture_user_eligibility_respects_active_and_admin_totp() -> None:
    assert _eligible_user(FakeCore, {"is_active": 1, "is_admin": 0})
    assert _eligible_user(FakeCore, {"is_active": 1, "is_admin": 1})
    assert not _eligible_user(FakeCore, {"is_active": 0, "is_admin": 0})

    class NoTotpCore(FakeCore):
        @staticmethod
        def _user_totp_ready(_user):
            return False

    assert not _eligible_user(NoTotpCore, {"is_active": 1, "is_admin": 1})


def test_websocket_event_reader_skips_unrelated_events() -> None:
    socket = FakeWebSocket([{"type": "groups_changed"}, {"type": "message", "message": {"id": 42}}])
    assert _recv_matching(socket, "message")["message"]["id"] == 42


def test_websocket_event_reader_fails_when_expected_event_missing() -> None:
    with pytest.raises(RuntimeAcceptanceError):
        _recv_matching(FakeWebSocket([{"type": "pong"}]), "message", limit=1)


def test_row_dict_preserves_named_values() -> None:
    assert _row_dict(FakeRow(id=3, state="active")) == {"id": 3, "state": "active"}


def test_runtime_report_writer_is_exclusive_and_sanitized(tmp_path: Path) -> None:
    path = tmp_path / "runtime.json"
    report = {
        "phase": "PG-5.6",
        "status": "passed",
        "raw_tokens_reported": False,
        "message_bodies_reported": False,
    }
    _write_report(path, report)
    assert "raw_tokens_reported" in path.read_text(encoding="utf-8")
    with pytest.raises(RuntimeAcceptanceError):
        _write_report(path, report)


def test_websocket_probe_headers_use_explicit_allowlisted_host_and_matching_origin() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _websocket_probe_headers

    headers = _websocket_probe_headers(
        "http://127.0.0.1", "oc_session", "raw-session", "oc_csrf", "raw-csrf"
    )

    assert headers["Host"] == "127.0.0.1"
    assert headers["Origin"] == "http://127.0.0.1"
    assert headers["Cookie"] == "oc_session=raw-session; oc_csrf=raw-csrf"


def test_websocket_probe_headers_reject_non_origin_base_url() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _websocket_probe_headers

    with pytest.raises(RuntimeAcceptanceError):
        _websocket_probe_headers(
            "http://127.0.0.1/unexpected", "oc_session", "raw-session", "oc_csrf", "raw-csrf"
        )


def test_websocket_probe_headers_pass_xaciona_host_and_origin_validation() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _websocket_probe_headers
    from app.request_security import configured_allowed_hosts, host_allowed, same_origin_request

    headers = _websocket_probe_headers(
        "http://127.0.0.1", "oc_session", "raw-session", "oc_csrf", "raw-csrf"
    )
    scope = {
        "type": "websocket",
        "scheme": "ws",
        "headers": [
            (b"host", headers["Host"].encode("ascii")),
            (b"origin", headers["Origin"].encode("ascii")),
        ],
    }
    assert host_allowed(scope, configured_allowed_hosts())
    assert same_origin_request(scope, require_origin_header=True)


def test_runtime_test_allowlist_preserves_existing_hosts_and_adds_loopback() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _runtime_test_allowed_hosts

    assert _runtime_test_allowed_hosts("xaciona.office.local,localhost") == "xaciona.office.local,localhost,127.0.0.1"
    assert _runtime_test_allowed_hosts(None) == "localhost,127.0.0.1,::1,xaciona.local"


def test_runtime_host_rejection_callback_is_in_memory_and_sanitized() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _capture_test_host_rejection

    events: list[str] = []
    callback = _capture_test_host_rejection(events)
    callback(event_type="host_header_rejected", result="denied", source_hint="127.0.0.1", metadata={"secret": "not-captured"})

    assert events == ["host_header_rejected:denied"]
    assert "127.0.0.1" not in repr(events)
    assert "not-captured" not in repr(events)


def test_pg7_audit_capture_records_only_safe_event_type_and_result() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _capture_test_security_audit

    events: list[str] = []
    callback = _capture_test_security_audit(events)
    callback(
        object(), object(), event_type="csrf_token_invalid", result="denied",
        actor_user_id=42, metadata={"secret": "must-not-be-recorded"},
        source_hint="192.0.2.99",
    )

    assert events == ["csrf_token_invalid:denied"]
    assert "must-not-be-recorded" not in repr(events)
    assert "192.0.2.99" not in repr(events)
    assert "42" not in repr(events)


def test_pg56_exception_diagnostics_exposes_only_safe_postgres_object_details() -> None:
    from tools.database_migration.pg5_runtime_acceptance import _safe_exception_diagnostics

    class FakeDiag:
        severity_nonlocalized = "ERROR"
        schema_name = "xaciona"
        table_name = "security_audit_events"
        column_name = None
        constraint_name = None
        message_primary = "permission denied for table security_audit_events"

    class FakeInsufficientPrivilege(Exception):
        sqlstate = "42501"
        diag = FakeDiag()

    result = _safe_exception_diagnostics(
        FakeInsufficientPrivilege("permission denied for table security_audit_events; secret=do-not-log"),
        "http_request_security_middleware",
    )

    assert result == {
        "stage": "http_request_security_middleware",
        "exception_type": "FakeInsufficientPrivilege",
        "sqlstate": "42501",
        "server_severity": "ERROR",
        "schema": "xaciona",
        "table": "security_audit_events",
        "category": "insufficient_privilege",
    }
    assert "do-not-log" not in repr(result)
    assert "message_primary" not in result
