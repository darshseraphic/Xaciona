"""PG-5.6 real FastAPI HTTP/WebSocket acceptance using disposable fixtures.

The test uses the real XACIONA application, app database adapter, HTTP routes
and /ws endpoint against xaciona_app. Migrator-owned synthetic sessions,
temporary block rows, a temporary DM (if needed), and a temporary message are
removed in a finally block. No fixture content, token, cookie, user identity or
message body is written to the report.
"""
from __future__ import annotations
from .exclusive_publication import publish_exclusive

import hashlib
import json
import os
import secrets
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from app.database.backends.postgresql import PostgreSQLBackend
from app.database.config import load_database_settings


class RuntimeAcceptanceError(RuntimeError):
    """Sanitized PG-5.6 acceptance failure."""


def _runtime_test_allowed_hosts(raw: str | None) -> str:
    """Preserve configured hosts and add only loopback for this isolated test process."""
    default_hosts = ("localhost", "127.0.0.1", "::1", "xaciona.local")
    values = [part.strip() for part in (raw or "").split(",") if part.strip()]
    if not values:
        values = list(default_hosts)
    if "127.0.0.1" not in values:
        values.append("127.0.0.1")
    return ",".join(dict.fromkeys(values))


def _capture_test_host_rejection(events: list[str]):
    """Capture rejected-host audit attempts in memory for this isolated probe.

    Host enforcement remains active. Any captured event still fails the
    test-host allowlist check; only its PG-7 persistence side effect is omitted.
    """
    def capture(*, event_type: str, result: str, **_kwargs: Any) -> None:
        events.append(f"{str(event_type)[:120]}:{str(result)[:32]}")
    return capture


def _capture_test_security_audit(events: list[str]):
    """Capture application audit calls in memory during PG-5-only acceptance.

    Messaging/authorization routes can emit durable audit records as a side
    effect. The audit tables, chain key and grants are PG-7 scope, so this
    isolated child-process probe records only event type/result and never writes
    those events to PostgreSQL. Application authorization and route behavior
    remain active and are still asserted by PG-5.6.
    """
    def capture(_connection: Any, _request: Any, *, event_type: str, result: str,
                **_kwargs: Any) -> None:
        safe_type = "".join(ch for ch in str(event_type) if ch.isalnum() or ch in "._-")[:120]
        safe_result = "".join(ch for ch in str(result) if ch.isalnum() or ch in "._-")[:32]
        events.append(f"{safe_type}:{safe_result}")
    return capture


def _safe_exception_diagnostics(exc: BaseException, stage: str) -> dict[str, Any]:
    """Expose PostgreSQL object diagnostics without SQL text or bound values."""
    import re

    result: dict[str, Any] = {
        "stage": stage,
        "exception_type": type(exc).__name__,
    }
    sqlstate = getattr(exc, "sqlstate", None)
    if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
        result["sqlstate"] = sqlstate
    diag = getattr(exc, "diag", None)
    if diag is not None:
        for attribute, key in (
            ("severity_nonlocalized", "server_severity"),
            ("schema_name", "schema"),
            ("table_name", "table"),
            ("column_name", "column"),
            ("constraint_name", "constraint"),
        ):
            value = getattr(diag, attribute, None)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", value):
                result[key] = value
    if sqlstate == "42501":
        result["category"] = "insufficient_privilege"
    return result


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise RuntimeAcceptanceError("The PG-5.6 runtime report destination already exists.")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise RuntimeAcceptanceError("A partial PG-5.6 runtime report already exists; inspect it before retrying.")
    payload = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
    created = False
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        created = publish_exclusive(temporary, destination)
    except FileExistsError as exc:
        raise RuntimeAcceptanceError("The PG-5.6 report destination was created concurrently.") from exc
    except OSError as exc:
        raise RuntimeAcceptanceError("The sanitized PG-5.6 runtime report could not be written.") from exc
    finally:
        try:
            if created:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _row_dict(row: Any) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _eligible_user(core: Any, user: Mapping[str, Any]) -> bool:
    if not bool(user.get("is_active")):
        return False
    if bool(user.get("is_admin")):
        try:
            return bool(core._user_totp_ready(dict(user)))
        except Exception:
            return False
    return True


def _select_runtime_fixture(connection: Any, core: Any) -> tuple[int, int, int, int]:
    from .pg10_runtime_fixture_guard import conversation_fixture
    synthetic = conversation_fixture(connection)
    if synthetic is not None:
        return synthetic
    rows = connection.execute(
        "SELECT g.id AS group_id,g.kind,m.user_id,m.role,u.* "
        "FROM xaciona.groups g "
        "JOIN xaciona.members m ON m.group_id=g.id "
        "JOIN xaciona.users u ON u.id=m.user_id "
        "WHERE g.kind IN ('chat','dm') AND u.is_active=1 "
        "ORDER BY CASE WHEN g.kind='dm' THEN 0 ELSE 1 END,g.id,m.user_id"
    ).fetchall()
    by_group: dict[int, list[dict[str, Any]]] = {}
    kind_by_group: dict[int, str] = {}
    for row in rows:
        item = _row_dict(row)
        group_id = int(item["group_id"])
        by_group.setdefault(group_id, []).append(item)
        kind_by_group[group_id] = str(item["kind"])

    def group_rank(group_id: int) -> tuple[int, int]:
        members = [item for item in by_group[group_id] if _eligible_user(core, item)]
        has_manager = any(item["role"] == "admin" or bool(item.get("is_admin")) for item in members)
        has_non_manager = any(
            item["role"] in {"member", "readonly"} and not bool(item.get("is_admin"))
            for item in members
        )
        if kind_by_group[group_id] == "chat" and has_manager and has_non_manager:
            return (0, group_id)
        if kind_by_group[group_id] == "chat":
            return (1, group_id)
        return (2, group_id)

    for group_id in sorted(by_group, key=group_rank):
        members = by_group[group_id]
        eligible = [item for item in members if _eligible_user(core, item)]
        senders = sorted(
            [item for item in eligible if item["role"] in {"admin", "member"}],
            key=lambda item: (not (item["role"] == "admin" or bool(item.get("is_admin"))), int(item["id"])),
        )
        for sender in senders:
            recipients = sorted(
                [item for item in eligible if int(item["id"]) != int(sender["id"])],
                key=lambda item: (item["role"] == "admin" or bool(item.get("is_admin")), int(item["id"])),
            )
            for recipient in recipients:
                if int(sender["id"]) == int(recipient["id"]):
                    continue
                sender_id, recipient_id = int(sender["id"]), int(recipient["id"])
                blocked = connection.execute(
                    "SELECT COUNT(*) FROM xaciona.blocked_users WHERE "
                    "(blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?)",
                    (sender_id, recipient_id, recipient_id, sender_id),
                ).fetchone()
                if int(blocked[0]) == 0:
                    # A third active user outside this conversation is used to
                    # exercise private-history denial and temporary DM creation.
                    all_users = connection.execute(
                        "SELECT * FROM xaciona.users WHERE is_active=1 ORDER BY id"
                    ).fetchall()
                    for candidate_row in all_users:
                        candidate = _row_dict(candidate_row)
                        candidate_id = int(candidate["id"])
                        if candidate_id in {sender_id, recipient_id} or not _eligible_user(core, candidate):
                            continue
                        in_group = connection.execute(
                            "SELECT 1 FROM xaciona.members WHERE group_id=? AND user_id=?",
                            (group_id, candidate_id),
                        ).fetchone()
                        if in_group:
                            continue
                        candidate_blocked = connection.execute(
                            "SELECT COUNT(*) FROM xaciona.blocked_users WHERE "
                            "(blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?)",
                            (sender_id, candidate_id, candidate_id, sender_id),
                        ).fetchone()
                        if int(candidate_blocked[0]) == 0:
                            return group_id, sender_id, recipient_id, candidate_id
    raise RuntimeAcceptanceError(
        "PG-5.6 requires an existing chat/DM with two active eligible participants and a third active non-member account for HTTP/WebSocket acceptance."
    )


def _recv_matching(websocket: Any, event_type: str, *, limit: int = 12) -> Mapping[str, Any]:
    for _ in range(limit):
        payload = websocket.receive_json()
        if isinstance(payload, dict) and payload.get("type") == event_type:
            return payload
    raise RuntimeAcceptanceError(f"The PG-5.6 WebSocket did not deliver the expected {event_type!r} event.")


def _session_cookie_values(core: Any, user_id: int, now: int) -> tuple[str, str, str, str, str]:
    raw_token = secrets.token_urlsafe(32)
    raw_csrf = secrets.token_urlsafe(32)
    token_hash = core.hash_token(raw_token)
    csrf_hash = core.csrf_token_hash(raw_csrf)
    session_id = "pg5-probe-" + secrets.token_hex(16)
    return raw_token, raw_csrf, token_hash, csrf_hash, session_id


def _websocket_probe_headers(
    base_url: str,
    cookie_name: str,
    raw_token: str,
    csrf_cookie_name: str,
    raw_csrf: str,
) -> dict[str, str]:
    """Build explicit, allowlisted Host/Origin headers for TestClient WebSockets.

    Starlette's TestClient WebSocket transport can retain its default
    ``testserver`` authority even when the HTTP client has a different
    ``base_url``. XACIONA intentionally rejects that host. Set Host explicitly
    to the same authority used by Origin so the real host/origin security
    middleware is exercised with an approved local test authority.
    """
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise RuntimeAcceptanceError("PG-5.6 requires a valid HTTP(S) test base URL.")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise RuntimeAcceptanceError("PG-5.6 test base URL must contain only an origin.")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return {
        "Host": parsed.netloc,
        "Origin": origin,
        "Cookie": f"{cookie_name}={raw_token}; {csrf_cookie_name}={raw_csrf}",
    }


def run_pg5_runtime_acceptance(*, report_path: Path) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql" or not settings.postgres_database.startswith("xaciona_pg42_"):
        raise RuntimeAcceptanceError("PG-5.6 requires an isolated xaciona_pg42_* PostgreSQL target.")
    if settings.postgres_user != "xaciona_app" or not settings.postgres_password:
        raise RuntimeAcceptanceError("PG-5.6 application acceptance must run as xaciona_app.")
    migrator_password = os.environ.get("XACIONA_MIGRATOR_DB_PASSWORD", "")
    if not migrator_password:
        raise RuntimeAcceptanceError("The protected xaciona_migrator credential is required for disposable fixture cleanup.")

    migrator_settings = replace(
        settings, postgres_user="xaciona_migrator", postgres_password=migrator_password,
        postgres_pool_min_size=0, postgres_pool_max_size=1,
    )
    migrator_backend = PostgreSQLBackend(migrator_settings)
    core = None
    session_fixtures: list[tuple[str, str]] = []  # token hash, session id
    temp_message_id: int | None = None
    temp_dm_id: int | None = None
    temp_block: tuple[int, int] | None = None
    # Keep the fixture identity even after the normal-path deletion so the
    # finally block can independently verify that no probe block remains.
    temp_block_fixture: tuple[int, int] | None = None
    new_state_rows: list[tuple[int, int]] = []
    restored_states: list[tuple[int, int, dict[str, Any] | None]] = []
    existing_temp_dm_id: int | None = None
    temporary_dm_name: str | None = None
    group_id: int | None = None
    sender_id: int | None = None
    recipient_id: int | None = None
    nonmember_id: int | None = None
    selected_group_kind: str | None = None
    sender_group_role: str | None = None
    recipient_group_role: str | None = None
    sender_is_admin = False
    recipient_is_admin = False
    runtime_started_at = int(time.time())
    previous_maintenance_setting = os.environ.get("XACIONA_DISABLE_BACKGROUND_MAINTENANCE")
    previous_allowed_hosts_setting = os.environ.get("XACIONA_ALLOWED_HOSTS")
    host_rejection_events: list[str] = []
    pg7_audit_events_captured: list[str] = []
    runtime_stage = "configuration_and_dependency_validation"
    run_id = uuid.uuid4().hex
    sentinel = f"XACIONA-PG5-RUNTIME-{run_id}"
    secret_values: list[str] = [sentinel]
    report: dict[str, Any] = {
        "report_version": 1,
        "phase": "PG-5.6",
        "generated_at": _utc_now(),
        "status": "blocked",
        "target": {"backend": "postgresql", "database": settings.postgres_database, "application_role": "xaciona_app"},
        "checks": {},
        "fixtures": {
            "temporary_sessions_created": 0,
            "temporary_sessions_removed": 0,
            "temporary_sessions_remaining": None,
            "temporary_message_created": False,
            "temporary_message_removed": False,
            "temporary_dm_created": False,
            "temporary_dm_removed": False,
            "temporary_block_created": False,
            "temporary_block_removed": False,
            "temporary_conversation_state_rows_removed": 0,
            "temporary_conversation_state_rows_remaining": None,
            "existing_conversation_state_restored": False,
            "raw_tokens_reported": False,
            "message_bodies_reported": False,
            "unexpected_host_rejection_events": 0,
            "pg7_audit_events_captured_in_memory": 0,
        },
        "production_cutover_authorized": False,
        "writes_performed": True,
        "issues": [],
    }

    try:
        runtime_stage = "application_import_and_test_host_setup"
        # Runtime acceptance runs in a dedicated child process. Preserve every
        # configured host and add only loopback for this local TestClient run.
        # This is not persisted and cannot change the production server allowlist.
        import app.request_security as request_security
        os.environ["XACIONA_ALLOWED_HOSTS"] = _runtime_test_allowed_hosts(previous_allowed_hosts_setting)

        # Import app.main before TestClient startup. app.auth_context imports
        # app.main and the inverse order can reproduce a partially initialized cycle.
        from app import main as core_module
        core = core_module
        from app.request_security import CSRF_COOKIE
        from fastapi.testclient import TestClient
        from unittest.mock import patch

        runtime_stage = "migrator_fixture_selection_and_session_creation"
        now = int(time.time())
        with migrator_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            connection.execute("SET LOCAL search_path TO xaciona")
            identity = connection.execute(
                "SELECT current_database() AS database_name,session_user AS session_role,current_user AS effective_role"
            ).fetchone()
            if identity is None or identity["database_name"] != settings.postgres_database or identity["session_role"] != "xaciona_migrator" or identity["effective_role"] != "xaciona_owner":
                raise RuntimeAcceptanceError("PG-5.6 migrator fixture connection identity is invalid.")
            group_id, sender_id, recipient_id, nonmember_id = _select_runtime_fixture(connection, core)
            group_access = connection.execute(
                "SELECT g.kind,sm.role AS sender_role,su.is_admin AS sender_is_admin,"
                "rm.role AS recipient_role,ru.is_admin AS recipient_is_admin "
                "FROM xaciona.groups g "
                "JOIN xaciona.members sm ON sm.group_id=g.id AND sm.user_id=? "
                "JOIN xaciona.users su ON su.id=sm.user_id "
                "JOIN xaciona.members rm ON rm.group_id=g.id AND rm.user_id=? "
                "JOIN xaciona.users ru ON ru.id=rm.user_id WHERE g.id=?",
                (sender_id, recipient_id, group_id),
            ).fetchone()
            if group_access is None:
                raise RuntimeAcceptanceError("The selected PG-5 runtime group no longer has its expected member records.")
            selected_group_kind = str(group_access["kind"])
            sender_group_role = str(group_access["sender_role"])
            recipient_group_role = str(group_access["recipient_role"])
            sender_is_admin = bool(group_access["sender_is_admin"])
            recipient_is_admin = bool(group_access["recipient_is_admin"])
            if selected_group_kind != "chat" or not (sender_group_role == "admin" or sender_is_admin) or recipient_group_role == "admin" or recipient_is_admin:
                raise RuntimeAcceptanceError(
                    "PG-5.6 requires a migrated non-DM chat with a manager and a non-manager participant to verify group-management authorization."
                )
            # GET /api/groups lazily creates state rows for every group belonging
            # to the sender. Track only those missing rows; existing rows are not
            # changed by that GET. The WebSocket store_message path also creates
            # missing rows for every participant in the selected conversation and
            # updates hidden_at/updated_at for recipients, so snapshot that group's
            # complete existing state before exercising it.
            sender_groups = connection.execute(
                "SELECT group_id FROM xaciona.members WHERE user_id=?", (sender_id,)
            ).fetchall()
            for item in sender_groups:
                key = (sender_id, int(item["group_id"]))
                exists = connection.execute(
                    "SELECT 1 FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?", key
                ).fetchone()
                if not exists and key not in new_state_rows:
                    new_state_rows.append(key)
            selected_group_members = connection.execute(
                "SELECT user_id FROM xaciona.members WHERE group_id=? ORDER BY user_id", (group_id,)
            ).fetchall()
            for item in selected_group_members:
                state_user_id = int(item["user_id"])
                key = (state_user_id, group_id)
                state_row = connection.execute(
                    "SELECT archived_at,pinned_at,favorite,manual_unread,last_read_message_id,hidden_at,updated_at "
                    "FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?", key
                ).fetchone()
                if state_row is None:
                    if key not in new_state_rows:
                        new_state_rows.append(key)
                elif not any(saved[0] == state_user_id and saved[1] == group_id for saved in restored_states):
                    restored_states.append((state_user_id, group_id, _row_dict(state_row)))

            temporary_dm_name = f"dm:{min(sender_id, nonmember_id)}:{max(sender_id, nonmember_id)}"
            existing_dm_row = connection.execute(
                "SELECT id FROM xaciona.groups WHERE name=? AND kind='dm'", (temporary_dm_name,)
            ).fetchone()
            existing_temp_dm_id = int(existing_dm_row["id"]) if existing_dm_row else None
            if existing_temp_dm_id is not None:
                state_row = connection.execute(
                    "SELECT archived_at,pinned_at,favorite,manual_unread,last_read_message_id,hidden_at,updated_at "
                    "FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                    (sender_id, existing_temp_dm_id),
                ).fetchone()
                if not any(saved[0] == sender_id and saved[1] == existing_temp_dm_id for saved in restored_states):
                    restored_states.append((sender_id, existing_temp_dm_id, _row_dict(state_row) if state_row else None))

            user_ids = (sender_id, recipient_id, nonmember_id)
            session_data: dict[int, tuple[str, str, str, str, str]] = {}
            for user_id in user_ids:
                raw_token, raw_csrf, token_hash, csrf_hash, session_id = _session_cookie_values(core, user_id, now)
                secret_values.extend((raw_token, raw_csrf, token_hash, csrf_hash, session_id))
                connection.execute(
                    "INSERT INTO xaciona.sessions "
                    "(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (token_hash, user_id, now, now + 600, session_id, now,
                     "XACIONA PG-5.6 runtime probe", "127.0.0.1", csrf_hash),
                )
                session_fixtures.append((token_hash, session_id))
                session_data[user_id] = (raw_token, raw_csrf, token_hash, csrf_hash, session_id)
            report["fixtures"]["temporary_sessions_created"] = len(session_fixtures)

        # The FastAPI TestClient enters the real application lifespan. Background
        # maintenance is disabled only for this short test process; message-history
        # expiry cleanup is patched to a no-op so acceptance cannot delete source
        # history that PG-5 explicitly preserves, even if expired rows appear later.
        os.environ["XACIONA_DISABLE_BACKGROUND_MAINTENANCE"] = "1"
        base_url = "http://127.0.0.1"
        sender_token, sender_csrf = session_data[sender_id][0], session_data[sender_id][1]
        recipient_token, recipient_csrf = session_data[recipient_id][0], session_data[recipient_id][1]
        nonmember_token, nonmember_csrf = session_data[nonmember_id][0], session_data[nonmember_id][1]
        sender_cookies = {core.COOKIE: sender_token, CSRF_COOKIE: sender_csrf}
        recipient_cookies = {core.COOKIE: recipient_token, CSRF_COOKIE: recipient_csrf}
        nonmember_cookies = {core.COOKIE: nonmember_token, CSRF_COOKIE: nonmember_csrf}
        # Explicit Host is required for Starlette TestClient's WebSocket
        # transport; otherwise it may use its default "testserver" authority,
        # which XACIONA correctly rejects before routing.
        sender_ws_headers = _websocket_probe_headers(
            base_url, core.COOKIE, sender_token, CSRF_COOKIE, sender_csrf
        )
        recipient_ws_headers = _websocket_probe_headers(
            base_url, core.COOKIE, recipient_token, CSRF_COOKIE, recipient_csrf
        )

        # PG-5.6 validates messaging routes and WebSockets, not the PG-7 audit
        # chain/rate-limit-key migration. Keep those PG-7 initializers out of
        # this fixture so opening TestClient cannot create unrelated security
        # markers/checkpoints or new local key files in the staging data dir.
        # The HTTP middleware also calls core._audit_security_event directly
        # for rejected origin/CSRF/admin requests. Capture those test-only PG-7
        # side effects in memory as well; do not grant audit-table DML.
        runtime_stage = "fastapi_lifespan_startup_and_application_role_queries"
        with patch.object(core, "initialize_audit_key", lambda _connection: None), \
             patch.object(core, "initialize_audit_chain", lambda _connection: None), \
             patch.object(core, "initialize_rate_limit_key", lambda: None), \
             patch.object(core, "initialize_redis_ephemeral", lambda: False), \
             patch.object(core, "close_redis_ephemeral", lambda: None), \
             patch.object(request_security, "record_standalone_event", _capture_test_host_rejection(host_rejection_events)), \
             patch.object(core, "_audit_security_event", _capture_test_security_audit(pg7_audit_events_captured)), \
             TestClient(core.app, base_url=base_url) as client:
            runtime_stage = "application_role_messaging_query_contracts"
            app_identity = None
            with core.db() as app_connection:
                app_identity = app_connection.execute(
                    "SELECT current_database() AS database_name,session_user AS session_role,current_user AS effective_role,current_schema() AS schema_name"
                ).fetchone()
                report["checks"]["application_role_identity"] = bool(
                    app_identity
                    and app_identity["database_name"] == settings.postgres_database
                    and app_identity["session_role"] == "xaciona_app"
                    and app_identity["effective_role"] == "xaciona_app"
                    and app_identity["schema_name"] == "xaciona"
                )
                app_connection.execute("SELECT COUNT(*) FROM groups").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM members").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM conversation_user_state").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM messages").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_reactions").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_stars").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_reports").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_user_deletions").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_user_hidden").fetchone()
                # Read-only semantic queries ensure migrated visibility and
                # reference tables remain independently queryable by the app role.
                attachment_orphans = int(app_connection.execute(
                    "SELECT COUNT(*) FROM messages m LEFT JOIN files f ON f.id=m.file_id "
                    "WHERE m.file_id IS NOT NULL AND f.id IS NULL"
                ).fetchone()[0])
                reply_orphans = int(app_connection.execute(
                    "SELECT COUNT(*) FROM messages m LEFT JOIN messages p ON p.id=m.reply_to_id "
                    "WHERE m.reply_to_id IS NOT NULL AND p.id IS NULL"
                ).fetchone()[0])
                dm_anomalies = int(app_connection.execute(
                    "SELECT COUNT(*) FROM groups g WHERE g.kind='dm' AND ("
                    "g.name <> 'dm:' || (SELECT MIN(m.user_id) FROM members m WHERE m.group_id=g.id) || ':' || "
                    "(SELECT MAX(m.user_id) FROM members m WHERE m.group_id=g.id) OR "
                    "(SELECT COUNT(*) FROM members m WHERE m.group_id=g.id) <> 2)"
                ).fetchone()[0])
                app_connection.execute("SELECT COUNT(*) FROM message_user_deletions").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_user_hidden").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_reactions").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_stars").fetchone()
                app_connection.execute("SELECT COUNT(*) FROM message_reports").fetchone()
                report["checks"]["message_attachment_references_resolve"] = attachment_orphans == 0
                report["checks"]["message_reply_references_resolve"] = reply_orphans == 0
                report["checks"]["direct_message_canonical_identity"] = dm_anomalies == 0
                deletion_hidden_are_distinct = bool(app_connection.execute(
                    "SELECT 'xaciona.message_user_deletions'::regclass::oid <> "
                    "'xaciona.message_user_hidden'::regclass::oid"
                ).fetchone()[0])
                report["checks"]["deletion_and_hidden_state_are_separate"] = deletion_hidden_are_distinct
            report["checks"]["application_role_messaging_queries"] = True

            # Exercise authorization policies used by the live group routes.
            probe_user = {"id": sender_id, "is_admin": False}
            report["checks"]["member_can_post_to_chat"] = bool(core.can_post({"kind": "chat"}, "member", probe_user))
            report["checks"]["readonly_cannot_post_to_chat"] = not bool(core.can_post({"kind": "chat"}, "readonly", probe_user))
            report["checks"]["member_cannot_manage_group"] = not bool(core.can_manage({"kind": "chat"}, "member", probe_user))
            report["checks"]["group_admin_can_manage_group"] = bool(core.can_manage({"kind": "chat"}, "admin", probe_user))
            report["checks"]["dm_cannot_be_managed_as_group"] = not bool(core.can_manage({"kind": "dm"}, "admin", probe_user))
            if not all(report["checks"].get(name) for name in (
                "member_can_post_to_chat", "readonly_cannot_post_to_chat", "member_cannot_manage_group",
                "group_admin_can_manage_group", "dm_cannot_be_managed_as_group",
                "message_attachment_references_resolve", "message_reply_references_resolve",
                "direct_message_canonical_identity", "deletion_and_hidden_state_are_separate",
            )):
                raise RuntimeAcceptanceError("One or more migrated messaging authorization/reference contracts failed.")

            runtime_stage = "http_group_listing"
            groups_response = client.get("/api/groups", cookies=sender_cookies)
            if groups_response.status_code != 200:
                raise RuntimeAcceptanceError("The real GET /api/groups endpoint did not accept the migrated sender session.")
            visible_groups = groups_response.json()
            report["checks"]["http_group_listing"] = any(int(item.get("id", -1)) == group_id for item in visible_groups)
            if not report["checks"]["http_group_listing"]:
                archived_response = client.get("/api/groups?archived=true", cookies=sender_cookies)
                report["checks"]["http_group_listing"] = archived_response.status_code == 200 and any(
                    int(item.get("id", -1)) == group_id for item in archived_response.json()
                )
            if not report["checks"]["http_group_listing"]:
                raise RuntimeAcceptanceError("The migrated participant's group/DM is not visible through the real group-list endpoint.")

            runtime_stage = "http_group_members"
            members_response = client.get(f"/api/groups/{group_id}/members", cookies=sender_cookies)
            if members_response.status_code != 200:
                raise RuntimeAcceptanceError("The real group-members HTTP endpoint failed for a migrated member.")
            listed_member_ids = {int(item["id"]) for item in members_response.json()}
            report["checks"]["http_group_members"] = sender_id in listed_member_ids and recipient_id in listed_member_ids
            if not report["checks"]["http_group_members"]:
                raise RuntimeAcceptanceError("The group-members endpoint did not return both migrated participants.")

            runtime_stage = "http_group_member_events_authorization"
            manager_events = client.get(f"/api/groups/{group_id}/member-events", cookies=sender_cookies)
            report["checks"]["http_group_member_events_manager_allowed"] = manager_events.status_code == 200
            nonmanager_events = client.get(f"/api/groups/{group_id}/member-events", cookies=recipient_cookies)
            report["checks"]["http_group_member_events_nonmanager_denied"] = nonmanager_events.status_code == 403
            if not report["checks"]["http_group_member_events_manager_allowed"] or not report["checks"]["http_group_member_events_nonmanager_denied"]:
                raise RuntimeAcceptanceError("Group membership-event visibility did not enforce manager-only access.")

            runtime_stage = "http_starred_messages"
            starred_response = client.get("/api/me/starred", cookies=sender_cookies)
            report["checks"]["http_starred_messages_query"] = starred_response.status_code == 200
            if not report["checks"]["http_starred_messages_query"]:
                raise RuntimeAcceptanceError("The real starred-message endpoint failed for a migrated participant.")

            # Verify existing DM canonical identity/reuse or create a disposable
            # second DM through the actual HTTP endpoint and remove it afterward.
            runtime_stage = "http_direct_message_create_and_reuse"
            dm_response = client.post(
                "/api/dm", json={"user_id": nonmember_id}, cookies=sender_cookies,
                headers={"Origin": base_url, "X-XACIONA-CSRF": sender_csrf},
            )
            if dm_response.status_code != 200:
                raise RuntimeAcceptanceError("The real POST /api/dm endpoint failed to create/reuse a direct conversation.")
            dm_payload = dm_response.json()
            temp_dm_id = int(dm_payload["id"])
            canonical_name = f"dm:{min(sender_id, nonmember_id)}:{max(sender_id, nonmember_id)}"
            report["fixtures"]["temporary_dm_created"] = existing_temp_dm_id is None
            with migrator_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")
                dm_row = connection.execute("SELECT name,kind FROM xaciona.groups WHERE id=?", (temp_dm_id,)).fetchone()
                dm_members = [int(row[0]) for row in connection.execute(
                    "SELECT user_id FROM xaciona.members WHERE group_id=? ORDER BY user_id", (temp_dm_id,)
                )]
                if dm_row is None or dm_row["name"] != canonical_name or dm_row["kind"] != "dm" or dm_members != sorted((sender_id, nonmember_id)):
                    raise RuntimeAcceptanceError("The direct-message endpoint did not preserve the canonical two-member identity.")
            dm_reuse = client.post(
                "/api/dm", json={"user_id": nonmember_id}, cookies=sender_cookies,
                headers={"Origin": base_url, "X-XACIONA-CSRF": sender_csrf},
            )
            report["checks"]["http_dm_create_and_reuse"] = dm_reuse.status_code == 200 and int(dm_reuse.json().get("id", -1)) == temp_dm_id
            if not report["checks"]["http_dm_create_and_reuse"]:
                raise RuntimeAcceptanceError("The direct-message endpoint did not reuse the canonical conversation.")

            # Temporarily block the newly tested pair; the actual DM endpoint
            # must reject opening it. The directional block is removed in finally.
            with migrator_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")
                connection.execute(
                    "INSERT INTO xaciona.blocked_users(blocker_id,blocked_id,created_at) VALUES (?,?,?)",
                    (sender_id, nonmember_id, int(time.time())),
                )
                temp_block = (sender_id, nonmember_id)
                temp_block_fixture = temp_block
            report["fixtures"]["temporary_block_created"] = True
            runtime_stage = "http_blocked_direct_message_denial"
            blocked_response = client.post(
                "/api/dm", json={"user_id": nonmember_id}, cookies=sender_cookies,
                headers={"Origin": base_url, "X-XACIONA-CSRF": sender_csrf},
            )
            report["checks"]["blocked_dm_rejected"] = blocked_response.status_code == 403
            if not report["checks"]["blocked_dm_rejected"]:
                raise RuntimeAcceptanceError("The direct-message endpoint did not reject the temporary blocked relationship.")
            with migrator_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")
                connection.execute("DELETE FROM xaciona.blocked_users WHERE blocker_id=? AND blocked_id=?", temp_block)
            temp_block = None
            report["fixtures"]["temporary_block_removed"] = True

            # A non-member must not read private history. The test uses a
            # synthetic direct conversation created above and the third account.
            runtime_stage = "http_private_history_authorization"
            nonmember_response = client.get(
                f"/api/groups/{group_id}/messages", cookies=nonmember_cookies
            )
            report["checks"]["private_history_denied"] = nonmember_response.status_code == 404
            if not report["checks"]["private_history_denied"]:
                raise RuntimeAcceptanceError("The real history endpoint did not conceal a private conversation from a non-member.")

            # Exercise actual message history and cursor ordering while disabling
            # only the route's expiry cleanup hook; PG-5 must not delete history.
            runtime_stage = "websocket_delivery_and_message_history"
            with patch.object(core, "cleanup_expired_messages", lambda: 0):
                with client.websocket_connect("/ws", headers=sender_ws_headers) as sender_ws:
                    with client.websocket_connect("/ws", headers=recipient_ws_headers) as recipient_ws:
                        sender_ws.send_json({"type": "ping"})
                        _recv_matching(sender_ws, "pong")
                        report["checks"]["websocket_ping_pong"] = True
                        sender_ws.send_json({"type": "send", "group_id": group_id, "body": sentinel})
                        sender_event = _recv_matching(sender_ws, "message")
                        recipient_event = _recv_matching(recipient_ws, "message")
                        message_payload = sender_event.get("message") or {}
                        temp_message_id = int(message_payload.get("id", 0)) or None
                        report["fixtures"]["temporary_message_created"] = bool(temp_message_id)
                        report["checks"]["websocket_sender_delivery"] = bool(temp_message_id and message_payload.get("body") == sentinel)
                        report["checks"]["websocket_recipient_delivery"] = bool(
                            (recipient_event.get("message") or {}).get("id") == temp_message_id
                        )
                        if not report["checks"]["websocket_sender_delivery"] or not report["checks"]["websocket_recipient_delivery"]:
                            raise RuntimeAcceptanceError("WebSocket sender/recipient message delivery did not match the temporary probe.")

                history_response = client.get(f"/api/groups/{group_id}/messages?limit=50", cookies=sender_cookies)
                if history_response.status_code != 200:
                    raise RuntimeAcceptanceError("The real message-history endpoint failed for a migrated participant.")
                history_messages = history_response.json().get("messages") or []
                history_ids = [int(item["id"]) for item in history_messages]
                report["checks"]["http_message_history"] = temp_message_id in history_ids and history_ids == sorted(history_ids)
                if not report["checks"]["http_message_history"]:
                    raise RuntimeAcceptanceError("Message-history endpoint did not return the probe in ascending ID order.")
                paged = client.get(f"/api/groups/{group_id}/messages?limit=1", cookies=sender_cookies)
                page_items = paged.json().get("messages") if paged.status_code == 200 else None
                report["checks"]["http_message_pagination"] = isinstance(page_items, list) and len(page_items) <= 1
                if not report["checks"]["http_message_pagination"]:
                    raise RuntimeAcceptanceError("The message-history cursor/limit contract failed.")
            report["checks"]["websocket_cleanup_on_disconnect"] = not core.hub.socket_sessions

        runtime_stage = "test_host_authority_validation"
        # A rejected test Host would call PG-7's durable audit writer. Capture that
        # callback in-memory in this PG-5-only harness and fail clearly if any test
        # request was rejected. Do not grant PG-5 runtime access to audit tables.
        report["fixtures"]["unexpected_host_rejection_events"] = len(host_rejection_events)
        report["fixtures"]["pg7_audit_events_captured_in_memory"] = len(pg7_audit_events_captured)
        report["checks"]["test_host_authority_allowed"] = not host_rejection_events
        if host_rejection_events:
            raise RuntimeAcceptanceError(
                "PG-5.6 test requests were rejected by the Host allowlist; the test-only loopback authority must be reviewed."
            )

        runtime_stage = "normal_path_fixture_cleanup"
        # TestClient shutdown closes application pools and sockets. Restore any
        # state touched by application read/DM routes and remove all probe data.
        if core is not None:
            core.close_database_backend()

        with migrator_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            connection.execute("SET LOCAL search_path TO xaciona")
            if temp_message_id is not None:
                for table in ("message_reactions", "message_stars", "message_reports", "message_user_deletions", "message_user_hidden"):
                    connection.execute(f"DELETE FROM xaciona.{table} WHERE message_id=?", (temp_message_id,))
                connection.execute("DELETE FROM xaciona.messages WHERE id=?", (temp_message_id,))
            elif sentinel:
                connection.execute("DELETE FROM xaciona.messages WHERE body=? AND user_id=? AND group_id=?", (sentinel, sender_id, group_id))
            if temp_block is not None:
                connection.execute("DELETE FROM xaciona.blocked_users WHERE blocker_id=? AND blocked_id=?", temp_block)
                temp_block = None
            if temp_dm_id is not None and report["fixtures"]["temporary_dm_created"]:
                connection.execute("DELETE FROM xaciona.groups WHERE id=?", (temp_dm_id,))
                report["fixtures"]["temporary_dm_removed"] = True
            for user_id, state_group_id, saved in restored_states:
                if saved is None:
                    connection.execute(
                        "DELETE FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                        (user_id, state_group_id),
                    )
                else:
                    connection.execute(
                        "UPDATE xaciona.conversation_user_state SET archived_at=?,pinned_at=?,favorite=?,manual_unread=?,"
                        "last_read_message_id=?,hidden_at=?,updated_at=? WHERE user_id=? AND group_id=?",
                        (saved["archived_at"], saved["pinned_at"], saved["favorite"], saved["manual_unread"],
                         saved["last_read_message_id"], saved["hidden_at"], saved["updated_at"], user_id, state_group_id),
                    )
            removed_state = 0
            for user_id, state_group_id in new_state_rows:
                cursor = connection.execute(
                    "DELETE FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                    (user_id, state_group_id),
                )
                removed_state += max(0, int(cursor.rowcount))
            report["fixtures"]["temporary_conversation_state_rows_removed"] = removed_state
            state_remaining = 0
            for user_id, state_group_id in new_state_rows:
                state_remaining += int(connection.execute(
                    "SELECT COUNT(*) FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                    (user_id, state_group_id),
                ).fetchone()[0])
            report["fixtures"]["temporary_conversation_state_rows_remaining"] = state_remaining
            restored_ok = True
            for user_id, state_group_id, saved in restored_states:
                current = connection.execute(
                    "SELECT archived_at,pinned_at,favorite,manual_unread,last_read_message_id,hidden_at,updated_at "
                    "FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                    (user_id, state_group_id),
                ).fetchone()
                if saved is None:
                    restored_ok = restored_ok and current is None
                else:
                    restored_ok = restored_ok and current is not None and _row_dict(current) == saved
            report["fixtures"]["existing_conversation_state_restored"] = restored_ok
            token_hashes = [item[0] for item in session_fixtures]
            if token_hashes:
                placeholders = ",".join("?" for _ in token_hashes)
                delete = connection.execute(
                    f"DELETE FROM xaciona.sessions WHERE token_hash IN ({placeholders})", tuple(token_hashes)
                )
                report["fixtures"]["temporary_sessions_removed"] = max(0, int(delete.rowcount))
            remaining_sessions = 0
            if token_hashes:
                placeholders = ",".join("?" for _ in token_hashes)
                remaining_sessions = int(connection.execute(
                    f"SELECT COUNT(*) FROM xaciona.sessions WHERE token_hash IN ({placeholders})", tuple(token_hashes)
                ).fetchone()[0])
            report["fixtures"]["temporary_sessions_remaining"] = remaining_sessions
            if temp_message_id is not None:
                report["fixtures"]["temporary_message_removed"] = int(connection.execute(
                    "SELECT COUNT(*) FROM xaciona.messages WHERE id=?", (temp_message_id,)
                ).fetchone()[0]) == 0
            elif sentinel:
                report["fixtures"]["temporary_message_removed"] = int(connection.execute(
                    "SELECT COUNT(*) FROM xaciona.messages WHERE body=? AND user_id=? AND group_id=?",
                    (sentinel, sender_id, group_id),
                ).fetchone()[0]) == 0
            if temp_dm_id is not None and report["fixtures"]["temporary_dm_created"]:
                report["fixtures"]["temporary_dm_removed"] = int(connection.execute(
                    "SELECT COUNT(*) FROM xaciona.groups WHERE id=?", (temp_dm_id,)
                ).fetchone()[0]) == 0

        report["checks"]["runtime_fixture_cleanup"] = bool(
            report["fixtures"]["temporary_sessions_remaining"] == 0
            and report["fixtures"]["temporary_sessions_removed"] == len(session_fixtures)
            and report["fixtures"]["temporary_message_removed"]
            and (not report["fixtures"]["temporary_dm_created"] or report["fixtures"]["temporary_dm_removed"])
            and report["fixtures"]["temporary_block_removed"]
            and report["fixtures"]["temporary_conversation_state_rows_remaining"] == 0
            and report["fixtures"]["existing_conversation_state_restored"]
        )
        checks_passed = bool(report["checks"]) and all(value is True for value in report["checks"].values())
        report["status"] = "passed" if checks_passed else "blocked"
        if not checks_passed:
            report["issues"].append({
                "severity": "error", "code": "pg56_runtime_acceptance_failed",
                "message": "One or more actual application HTTP/WebSocket checks or fixture cleanup checks failed.",
            })
        report["status"] = "passed" if checks_passed else "blocked"
    except RuntimeAcceptanceError as exc:
        report["issues"].append({
            "severity": "error", "code": "pg56_runtime_acceptance_failed",
            "message": str(exc),
        })
        report["status"] = "blocked"
    except Exception as exc:
        diagnostics = _safe_exception_diagnostics(exc, runtime_stage)
        report["issues"].append({
            "severity": "error", "code": "pg56_runtime_acceptance_failed",
            "message": f"PG-5.6 application runtime acceptance failed safely ({type(exc).__name__}).",
            "diagnostics": diagnostics,
        })
        report["status"] = "blocked"
    finally:
        if core is not None:
            try:
                core.close_database_backend()
            except Exception:
                pass
        runtime_stage = "finally_fixture_cleanup"
        # Best-effort, independently verified cleanup for interruptions at any
        # point. All identifiers are generated for this run; no source records
        # or ordinary sessions are selected for deletion.
        try:
            with migrator_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")

                # Remove the probe message by its random ID when known, otherwise
                # discover a possibly committed WebSocket write by its unique body
                # sentinel. Child interaction tables are removed first.
                if temp_message_id is not None:
                    fixture_message_ids = [temp_message_id]
                else:
                    fixture_message_ids = [
                        int(row[0]) for row in connection.execute(
                            "SELECT id FROM xaciona.messages WHERE body=? ORDER BY id", (sentinel,)
                        ).fetchall()
                    ]
                for fixture_id in fixture_message_ids:
                    for table in ("message_reactions", "message_stars", "message_reports", "message_user_deletions", "message_user_hidden"):
                        connection.execute(f"DELETE FROM xaciona.{table} WHERE message_id=?", (fixture_id,))
                    connection.execute("DELETE FROM xaciona.messages WHERE id=?", (fixture_id,))
                message_remaining = int(connection.execute(
                    "SELECT COUNT(*) FROM xaciona.messages WHERE body=?", (sentinel,)
                ).fetchone()[0])
                report["fixtures"]["temporary_message_removed"] = message_remaining == 0

                # Remove only the exact DM created by this probe. If the HTTP
                # response was interrupted before its ID was recorded, locate it
                # by canonical participant name, creator and this run's time window.
                if temp_dm_id is not None and report["fixtures"]["temporary_dm_created"]:
                    connection.execute("DELETE FROM xaciona.groups WHERE id=?", (temp_dm_id,))
                elif existing_temp_dm_id is None and temporary_dm_name is not None and sender_id is not None and nonmember_id is not None:
                    candidate = connection.execute(
                        "SELECT id FROM xaciona.groups WHERE name=? AND kind='dm' AND created_by=? AND created_at>=? ORDER BY id DESC LIMIT 1",
                        (temporary_dm_name, sender_id, runtime_started_at),
                    ).fetchone()
                    if candidate:
                        candidate_id = int(candidate["id"])
                        pair = [int(row[0]) for row in connection.execute(
                            "SELECT user_id FROM xaciona.members WHERE group_id=? ORDER BY user_id", (candidate_id,)
                        )]
                        if pair == sorted((sender_id, nonmember_id)):
                            # The request may have committed the DM before its
                            # HTTP response was interrupted. Treat this exact
                            # run-window candidate as a probe fixture so its
                            # removal is reported and independently verified.
                            report["fixtures"]["temporary_dm_created"] = True
                            connection.execute("DELETE FROM xaciona.groups WHERE id=?", (candidate_id,))
                            temp_dm_id = candidate_id
                if report["fixtures"]["temporary_dm_created"] and temp_dm_id is not None:
                    report["fixtures"]["temporary_dm_removed"] = connection.execute(
                        "SELECT 1 FROM xaciona.groups WHERE id=?", (temp_dm_id,)
                    ).fetchone() is None
                elif not report["fixtures"]["temporary_dm_created"]:
                    report["fixtures"]["temporary_dm_removed"] = True

                # Remove/verify only the exact directional block inserted by this
                # probe. Never delete a pre-existing block relationship.
                if temp_block_fixture is not None:
                    connection.execute(
                        "DELETE FROM xaciona.blocked_users WHERE blocker_id=? AND blocked_id=?",
                        temp_block_fixture,
                    )
                    block_remaining = connection.execute(
                        "SELECT 1 FROM xaciona.blocked_users WHERE blocker_id=? AND blocked_id=?",
                        temp_block_fixture,
                    ).fetchone()
                    report["fixtures"]["temporary_block_removed"] = block_remaining is None
                elif not report["fixtures"]["temporary_block_created"]:
                    report["fixtures"]["temporary_block_removed"] = True

                # Restore existing participant state exactly, and delete rows
                # that were absent before the probe but created by its GET/WS paths.
                removed_state = 0
                for user_id, state_group_id in new_state_rows:
                    cursor = connection.execute(
                        "DELETE FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                        (user_id, state_group_id),
                    )
                    removed_state += max(0, int(cursor.rowcount))
                for user_id, state_group_id, saved in restored_states:
                    if saved is None:
                        connection.execute(
                            "DELETE FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                            (user_id, state_group_id),
                        )
                    else:
                        connection.execute(
                            "UPDATE xaciona.conversation_user_state SET archived_at=?,pinned_at=?,favorite=?,manual_unread=?,"
                            "last_read_message_id=?,hidden_at=?,updated_at=? WHERE user_id=? AND group_id=?",
                            (saved["archived_at"], saved["pinned_at"], saved["favorite"], saved["manual_unread"],
                             saved["last_read_message_id"], saved["hidden_at"], saved["updated_at"], user_id, state_group_id),
                        )
                report["fixtures"]["temporary_conversation_state_rows_removed"] = max(
                    int(report["fixtures"]["temporary_conversation_state_rows_removed"] or 0), removed_state
                )
                state_remaining = 0
                for user_id, state_group_id in new_state_rows:
                    state_remaining += int(connection.execute(
                        "SELECT COUNT(*) FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                        (user_id, state_group_id),
                    ).fetchone()[0])
                report["fixtures"]["temporary_conversation_state_rows_remaining"] = state_remaining
                restored_ok = True
                for user_id, state_group_id, saved in restored_states:
                    current = connection.execute(
                        "SELECT archived_at,pinned_at,favorite,manual_unread,last_read_message_id,hidden_at,updated_at "
                        "FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?",
                        (user_id, state_group_id),
                    ).fetchone()
                    if saved is None:
                        restored_ok = restored_ok and current is None
                    else:
                        restored_ok = restored_ok and current is not None and _row_dict(current) == saved
                report["fixtures"]["existing_conversation_state_restored"] = restored_ok

                # Probe sessions have random token hashes and a distinctive
                # session_id prefix. Delete by their exact hashes and verify none remain.
                token_hashes = [item[0] for item in session_fixtures]
                deleted_sessions = 0
                if token_hashes:
                    placeholders = ",".join("?" for _ in token_hashes)
                    delete = connection.execute(
                        f"DELETE FROM xaciona.sessions WHERE token_hash IN ({placeholders})", tuple(token_hashes)
                    )
                    deleted_sessions = max(0, int(delete.rowcount))
                    remaining_sessions = int(connection.execute(
                        f"SELECT COUNT(*) FROM xaciona.sessions WHERE token_hash IN ({placeholders})", tuple(token_hashes)
                    ).fetchone()[0])
                else:
                    remaining_sessions = 0
                report["fixtures"]["temporary_sessions_removed"] = max(
                    int(report["fixtures"]["temporary_sessions_removed"] or 0), deleted_sessions
                )
                report["fixtures"]["temporary_sessions_remaining"] = remaining_sessions
                # If the normal cleanup path deleted them before finally, retain
                # its verified count; if finally performed the deletion, include it.
                if remaining_sessions == 0 and report["fixtures"]["temporary_sessions_created"]:
                    report["fixtures"]["temporary_sessions_removed"] = max(
                        int(report["fixtures"]["temporary_sessions_removed"] or 0),
                        int(report["fixtures"]["temporary_sessions_created"]),
                    )
        except Exception:
            report["issues"].append({
                "severity": "error", "code": "pg56_fixture_cleanup_incomplete",
                "message": "Best-effort cleanup could not confirm removal of all PG-5.6 fixtures; inspect the staging database before another runtime attempt.",
            })
        else:
            report["checks"]["runtime_fixture_cleanup"] = bool(
                report["fixtures"]["temporary_sessions_remaining"] == 0
                and report["fixtures"]["temporary_sessions_removed"] == report["fixtures"]["temporary_sessions_created"]
                and report["fixtures"]["temporary_message_removed"] is True
                and report["fixtures"]["temporary_dm_removed"] is True
                and report["fixtures"]["temporary_block_removed"] is True
                and report["fixtures"]["temporary_conversation_state_rows_remaining"] == 0
                and report["fixtures"]["existing_conversation_state_restored"] is True
            )
            if core is not None:
                try:
                    report["checks"]["websocket_cleanup_on_disconnect"] = not bool(core.hub.socket_sessions)
                except Exception:
                    report["checks"]["websocket_cleanup_on_disconnect"] = False
            if not report["checks"]["runtime_fixture_cleanup"]:
                report["issues"].append({
                    "severity": "error", "code": "pg56_fixture_cleanup_incomplete",
                    "message": "One or more PG-5.6 disposable fixtures remain or existing conversation state was not restored.",
                })
        try:
            migrator_backend.close()
        except Exception:
            report["issues"].append({
                "severity": "error", "code": "pg56_pool_close_failed",
                "message": "The PG-5.6 migrator connection pool did not close cleanly.",
            })
        if previous_maintenance_setting is None:
            os.environ.pop("XACIONA_DISABLE_BACKGROUND_MAINTENANCE", None)
        else:
            os.environ["XACIONA_DISABLE_BACKGROUND_MAINTENANCE"] = previous_maintenance_setting
        if previous_allowed_hosts_setting is None:
            os.environ.pop("XACIONA_ALLOWED_HOSTS", None)
        else:
            os.environ["XACIONA_ALLOWED_HOSTS"] = previous_allowed_hosts_setting
        report["fixtures"]["unexpected_host_rejection_events"] = len(host_rejection_events)
        report["fixtures"]["pg7_audit_events_captured_in_memory"] = len(pg7_audit_events_captured)
        for index in range(len(secret_values)):
            secret_values[index] = ""
        if any(issue.get("severity") == "error" for issue in report["issues"]):
            report["status"] = "blocked"

    return report


def run_and_write(report_path: Path) -> dict[str, Any]:
    result = run_pg5_runtime_acceptance(report_path=report_path)
    _write_report(report_path, result)
    return result


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="XACIONA PG-5.6 actual HTTP/WebSocket runtime acceptance")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = run_and_write(args.report)
        print(json.dumps(result, sort_keys=True, indent=2))
        print(f"Report: {args.report}")
        print(f"PG-5.6 runtime acceptance: {result['status']}")
        return 0 if result["status"] == "passed" else 2
    except RuntimeAcceptanceError as exc:
        print(f"PG-5.6 runtime acceptance blocked: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"PG-5.6 runtime acceptance failed safely ({type(exc).__name__}).", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
