"""PG-6.7 real HTTP acceptance for file storage, uploads, approvals and polls."""
from __future__ import annotations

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
from tools.database_migration.pg5_runtime_acceptance import (
    RuntimeAcceptanceError, _capture_test_host_rejection, _capture_test_security_audit,
    _row_dict, _safe_exception_diagnostics, _select_runtime_fixture,
    _session_cookie_values, _runtime_test_allowed_hosts,
)


def _pg67_safe_diagnostics(exc: BaseException, stage: str) -> dict[str, Any]:
    """Return SQLSTATE and allowlisted PostgreSQL object identity only.

    Never include SQL text, bound values, credentials, filenames, or raw
    exception messages in the operator report.
    """
    import re

    result = _safe_exception_diagnostics(exc, stage)
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    if isinstance(primary, str):
        patterns = (
            (r"permission denied for (?:table|relation) ([A-Za-z_][A-Za-z0-9_.$]*)", "object"),
            (r"permission denied for sequence ([A-Za-z_][A-Za-z0-9_.$]*)", "object"),
            (r"permission denied for schema ([A-Za-z_][A-Za-z0-9_.$]*)", "object"),
            (r"permission denied for column ([A-Za-z_][A-Za-z0-9_.$]*)", "object"),
            (r"permission denied for database ([A-Za-z_][A-Za-z0-9_.$]*)", "object"),
        )
        for pattern, key in patterns:
            match = re.search(pattern, primary, flags=re.IGNORECASE)
            if match:
                value = match.group(1)
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.$]{0,255}", value):
                    result[key] = value
                    result["diagnostic_source"] = "postgresql_message_primary_allowlist"
                break
    return result


def _tracked_rate_limit_fingerprint(fingerprint_fn, seen: set[tuple[str, str]]):
    """Wrap a rate-limit fingerprint function while retaining hashes only."""
    def tracked(scope: str, raw_key: str) -> str:
        key_hash = str(fingerprint_fn(scope, raw_key))
        seen.add((str(scope), key_hash))
        return key_hash
    return tracked


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_report(path: Path, payload: Mapping[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise RuntimeAcceptanceError("The PG-6.7 report destination already exists.")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise RuntimeAcceptanceError("A partial PG-6.7 report already exists; inspect it before retrying.")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(payload, sort_keys=True, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        try: temporary.unlink(missing_ok=True)
        except OSError: pass
        raise


def _request_headers(base_url: str, csrf: str) -> dict[str, str]:
    parsed = urlsplit(base_url)
    return {"Host": parsed.netloc, "Origin": f"{parsed.scheme}://{parsed.netloc}", "X-XACIONA-CSRF": csrf}


def run_pg6_runtime_acceptance(report_path: Path) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql" or not settings.postgres_database.startswith("xaciona_pg42_"):
        raise RuntimeAcceptanceError("PG-6.7 requires the isolated xaciona_pg42_* PostgreSQL staging target.")
    if settings.postgres_user != "xaciona_app" or not settings.postgres_password:
        raise RuntimeAcceptanceError("PG-6.7 HTTP tests must run with xaciona_app.")
    migrator_password = os.environ.get("XACIONA_MIGRATOR_DB_PASSWORD", "")
    if not migrator_password:
        raise RuntimeAcceptanceError("The protected xaciona_migrator credential is required for fixture cleanup.")

    migrator_settings = replace(settings, postgres_user="xaciona_migrator", postgres_password=migrator_password,
                                 postgres_pool_min_size=0, postgres_pool_max_size=1)
    migrator_backend = PostgreSQLBackend(migrator_settings)
    core = None
    sessions: list[tuple[str, str]] = []
    session_data: dict[int, tuple[str, str]] = {}
    approval_id: str | None = None
    upload_id: str | None = None
    completed_file_id: str | None = None
    missing_file_id: str | None = None
    file_message_id: int | None = None
    poll_message_ids: list[int] = []
    poll_ids: list[int] = []
    restored_states: list[tuple[int, int, dict[str, Any] | None]] = []
    group_id = sender_id = recipient_id = outsider_id = None
    host_events: list[str] = []
    audit_events: list[str] = []
    # Hash-only identities for rate-limit rows created by this synthetic runtime run.
    # The set is populated only while the temporary HMAC key is installed.
    test_rate_limit_rows: set[tuple[str, str]] = set()
    old_hosts = os.environ.get("XACIONA_ALLOWED_HOSTS")
    old_maintenance = os.environ.get("XACIONA_DISABLE_BACKGROUND_MAINTENANCE")
    db_cleanup_succeeded = False
    runtime_stage = "configuration"
    report: dict[str, Any] = {
        "report_version": 1, "phase": "PG-6.7", "generated_at": _utc_now(),
        "status": "blocked", "target": {"database": settings.postgres_database,
        "application_role": "xaciona_app", "storage_root_name": settings.data_dir.name},
        "checks": {}, "fixtures": {"temporary_sessions_created": 0, "temporary_sessions_removed": 0,
        "temporary_sessions_remaining": None, "temporary_upload_removed": False,
        "temporary_upload_blob_removed": False, "temporary_rate_limit_rows_created": 0,
        "temporary_rate_limit_rows_removed": 0, "temporary_rate_limit_rows_remaining": None,
        "temporary_file_removed": False,
        "temporary_file_blob_removed": False, "temporary_file_message_removed": False,
        "missing_legacy_file_metadata_removed": False,
        "temporary_approval_removed": False, "temporary_poll_messages_removed": False,
        "conversation_state_restored": False, "raw_tokens_reported": False,
        "file_contents_reported": False},
        "production_cutover_authorized": False, "writes_performed": True, "issues": [],
    }
    try:
        import app.request_security as request_security
        import app.rate_limit as rate_limit_module
        os.environ["XACIONA_ALLOWED_HOSTS"] = _runtime_test_allowed_hosts(old_hosts)
        os.environ["XACIONA_DISABLE_BACKGROUND_MAINTENANCE"] = "1"
        from app import main as core
        from app.request_security import CSRF_COOKIE
        from fastapi.testclient import TestClient
        from unittest.mock import patch

        runtime_stage = "migrator_fixture_setup"
        now = int(time.time())
        with migrator_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            identity = connection.execute(
                "SELECT current_database() AS database_name,session_user AS session_role,current_user AS effective_role"
            ).fetchone()
            if (identity is None or identity["database_name"] != settings.postgres_database
                    or identity["session_role"] != "xaciona_migrator" or identity["effective_role"] != "xaciona_owner"):
                raise RuntimeAcceptanceError("PG-6.7 migrator fixture identity is invalid.")
            group_id, sender_id, recipient_id, outsider_id = _select_runtime_fixture(connection, core)
            if not group_id or not sender_id or not recipient_id or not outsider_id:
                raise RuntimeAcceptanceError("No suitable migrated chat fixture is available for PG-6.7.")
            members = connection.execute("SELECT user_id FROM xaciona.members WHERE group_id=?", (group_id,)).fetchall()
            for member in members:
                uid = int(member["user_id"])
                row = connection.execute(
                    "SELECT archived_at,pinned_at,favorite,manual_unread,last_read_message_id,hidden_at,updated_at "
                    "FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?", (uid, group_id)
                ).fetchone()
                restored_states.append((uid, group_id, _row_dict(row) if row else None))
            for uid in (sender_id, recipient_id, outsider_id):
                token, csrf, token_hash, csrf_hash, session_id = _session_cookie_values(core, uid, now)
                sessions.append((token_hash, session_id))
                session_data[uid] = (token, csrf)
                connection.execute(
                    "INSERT INTO xaciona.sessions "
                    "(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (token_hash, uid, now, now + 900, session_id, now,
                     "XACIONA PG-6.7 runtime probe", "127.0.0.1", csrf_hash),
                )
            report["fixtures"]["temporary_sessions_created"] = len(sessions)

        base_url = "http://127.0.0.1"
        sender_token, sender_csrf = session_data[sender_id]
        recipient_token, recipient_csrf = session_data[recipient_id]
        outsider_token, outsider_csrf = session_data[outsider_id]
        sender_cookies = {core.COOKIE: sender_token, CSRF_COOKIE: sender_csrf}
        recipient_cookies = {core.COOKIE: recipient_token, CSRF_COOKIE: recipient_csrf}
        outsider_cookies = {core.COOKIE: outsider_token, CSRF_COOKIE: outsider_csrf}
        headers = _request_headers(base_url, sender_csrf)
        recipient_headers = _request_headers(base_url, recipient_csrf)
        outsider_headers = _request_headers(base_url, outsider_csrf)
        tracked_fingerprint = _tracked_rate_limit_fingerprint(
            rate_limit_module.fingerprint, test_rate_limit_rows
        )
        with patch.object(rate_limit_module, "_KEY", secrets.token_bytes(32)), \
             patch.object(rate_limit_module, "fingerprint", tracked_fingerprint), \
             patch.object(core, "initialize_audit_key", lambda _connection: None), \
             patch.object(core, "initialize_audit_chain", lambda _connection: None), \
             patch.object(core, "initialize_rate_limit_key", lambda: None), \
             patch.object(core, "initialize_redis_ephemeral", lambda: False), \
             patch.object(core, "close_redis_ephemeral", lambda: None), \
             patch.object(request_security, "record_standalone_event", _capture_test_host_rejection(host_events)), \
             patch.object(core, "_audit_security_event", _capture_test_security_audit(audit_events)), \
             TestClient(core.app, base_url=base_url) as client:
            runtime_stage = "application_role_identity_and_pg6_queries"
            with core.db() as connection:
                identity = connection.execute(
                    "SELECT current_database() AS database_name,session_user AS session_role,current_user AS effective_role"
                ).fetchone()
                report["checks"]["application_role_identity"] = bool(
                    identity and identity["database_name"] == settings.postgres_database
                    and identity["session_role"] == "xaciona_app" and identity["effective_role"] == "xaciona_app"
                )
                for table in ("files", "uploads", "file_upload_approval_requests", "polls", "poll_options", "poll_votes"):
                    connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
                report["checks"]["pg6_tables_queryable"] = True

            runtime_stage = "file_upload_and_download:prepare_fixture"
            # Exercise the real chunk boundary, not only a tiny single-chunk fixture.
            # The payload is synthetic, bounded, and never written to the report.
            content_size = int(core.UPLOAD_CHUNK_BYTES) + 257
            pattern = b"XACIONA-PG6-RUNTIME-CHECK\x00\x01\x02\n"
            content = (pattern * ((content_size // len(pattern)) + 1))[:content_size]
            runtime_stage = "file_upload_and_download:upload_start"
            start = client.post("/api/uploads", json={"group_id": group_id, "name": "pg6-runtime-check.txt", "size": len(content)},
                               cookies=sender_cookies, headers=headers)
            if start.status_code != 200:
                raise RuntimeAcceptanceError("The actual upload-start endpoint rejected the PG-6 synthetic file.")
            upload_id = str(start.json().get("id") or "")
            if not re_full_upload_id(upload_id):
                raise RuntimeAcceptanceError("The application returned an invalid upload identifier.")
            chunk_size = min(int(start.json().get("chunk_size", core.UPLOAD_CHUNK_BYTES)), int(core.UPLOAD_CHUNK_BYTES))
            if chunk_size < 1:
                raise RuntimeAcceptanceError("The application returned an invalid upload chunk size.")
            chunk_responses = []
            for offset in range(0, len(content), chunk_size):
                runtime_stage = "file_upload_and_download:upload_chunk"
                chunk = client.put(f"/api/uploads/{upload_id}?offset={offset}",
                                   content=content[offset:offset + chunk_size],
                                   cookies=sender_cookies, headers=headers)
                chunk_responses.append(chunk.status_code == 200 and
                                       int(chunk.json().get("received", -1)) == min(offset + chunk_size, len(content)))
            report["checks"]["http_chunked_upload"] = len(chunk_responses) >= 2 and all(chunk_responses)
            if not report["checks"]["http_chunked_upload"]:
                raise RuntimeAcceptanceError("The actual multi-chunk upload endpoint did not persist the expected byte count.")
            runtime_stage = "file_upload_and_download:upload_complete"
            complete = client.post(f"/api/uploads/{upload_id}/complete", cookies=sender_cookies, headers=headers)
            if complete.status_code != 200:
                raise RuntimeAcceptanceError("The actual upload-complete endpoint failed.")
            file_message_id = int(complete.json().get("id", 0)) or None
            completed_file_id = upload_id
            report["checks"]["http_upload_completion"] = bool(file_message_id)
            if not file_message_id:
                raise RuntimeAcceptanceError("The completed upload did not create its attachment message.")
            runtime_stage = "file_upload_and_download:authorized_download"
            download = client.get(f"/api/messages/{file_message_id}/download", cookies=recipient_cookies)
            report["checks"]["http_file_download_integrity"] = download.status_code == 200 and download.content == content
            if not report["checks"]["http_file_download_integrity"]:
                raise RuntimeAcceptanceError("The actual file download did not return the exact uploaded bytes to a group member.")
            runtime_stage = "file_upload_and_download:unauthenticated_download_denial"
            denied = client.get(f"/api/messages/{file_message_id}/download", cookies={})
            report["checks"]["unauthenticated_file_download_denied"] = denied.status_code in {401, 403}
            runtime_stage = "file_upload_and_download:nonmember_download_denial"
            outsider_download = client.get(f"/api/messages/{file_message_id}/download",
                                           cookies=outsider_cookies, headers=outsider_headers)
            report["checks"]["nonmember_file_download_denied"] = outsider_download.status_code in {403, 404}
            if not report["checks"]["nonmember_file_download_denied"]:
                raise RuntimeAcceptanceError("A non-member account was able to retrieve a private attachment.")

            # Explicitly verify the safe behavior for metadata whose historical
            # payload was intentionally excluded (or is otherwise unavailable).
            runtime_stage = "file_upload_and_download:missing_payload_probe_insert"
            missing_file_id = uuid.uuid4().hex
            with core.db() as connection:
                connection.execute(
                    "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES (?,?,?,?,?,?,?)",
                    (missing_file_id, group_id, sender_id, "pg6-missing-payload-probe.jpg", 1,
                     "image/jpeg", core.now()),
                )
            runtime_stage = "file_upload_and_download:missing_payload_probe_download"
            missing_payload = client.get(f"/api/files/{missing_file_id}",
                                         cookies=sender_cookies, headers=headers)
            report["checks"]["missing_legacy_file_payload_returns_404"] = missing_payload.status_code == 404
            if not report["checks"]["missing_legacy_file_payload_returns_404"]:
                raise RuntimeAcceptanceError("A file metadata record without a stored payload did not fail closed with HTTP 404.")

            runtime_stage = "restricted_file_approval_preflight"
            approval = client.post("/api/uploads/preflight", json={
                "group_id": group_id, "name": "pg6-runtime-probe.zip", "size": 17,
                "declared_mime": "application/zip",
            }, cookies=sender_cookies, headers=headers)
            if approval.status_code != 200:
                raise RuntimeAcceptanceError("The restricted-file approval preflight endpoint failed.")
            approval_payload = approval.json()
            approval_id = str(approval_payload.get("request_id") or "")
            report["checks"]["approval_required_before_restricted_upload"] = (
                approval_payload.get("decision") == "approval_required" and bool(approval_id)
            )
            if not report["checks"]["approval_required_before_restricted_upload"]:
                raise RuntimeAcceptanceError("Restricted file bytes were not gated behind the approval workflow.")
            restricted_start = client.post("/api/uploads", json={
                "group_id": group_id, "name": "pg6-runtime-probe.zip", "size": 17,
            }, cookies=sender_cookies, headers=headers)
            report["checks"]["restricted_upload_blocked_without_approval"] = restricted_start.status_code == 428

            runtime_stage = "poll_create_vote_and_anonymous_behavior"
            poll_response = client.post(f"/api/groups/{group_id}/polls", json={
                "question": "PG-6 runtime verification", "options": ["Option A", "Option B", "Option C"],
                "allow_multiple": False, "anonymous_vote": False,
            }, cookies=sender_cookies, headers=headers)
            if poll_response.status_code != 200:
                raise RuntimeAcceptanceError("The actual poll-create endpoint failed.")
            poll_payload = poll_response.json()
            poll_id = int(poll_payload.get("poll_id", 0)) or None
            poll_message_id = int(poll_payload.get("message_id", 0)) or None
            if not poll_id or not poll_message_id:
                raise RuntimeAcceptanceError("Poll creation did not return valid identifiers.")
            poll_ids.append(poll_id); poll_message_ids.append(poll_message_id)
            with core.db() as connection:
                option_ids = [int(row[0]) for row in connection.execute(
                    "SELECT id FROM poll_options WHERE poll_id=? ORDER BY position", (poll_id,)
                ).fetchall()]
            vote = client.post(f"/api/polls/{poll_id}/vote", json={"option_ids": [option_ids[0]]},
                               cookies=recipient_cookies, headers=recipient_headers)
            report["checks"]["http_poll_vote"] = vote.status_code == 200
            if not report["checks"]["http_poll_vote"]:
                raise RuntimeAcceptanceError("The actual poll vote endpoint rejected a valid single-choice vote.")
            result = client.get(f"/api/polls/{poll_id}/votes", cookies=sender_cookies)
            report["checks"]["http_poll_results"] = result.status_code == 200 and int(result.json().get("total_voters", -1)) == 1
            if not report["checks"]["http_poll_results"]:
                raise RuntimeAcceptanceError("The actual poll results endpoint did not return the recorded vote.")

            anonymous_response = client.post(f"/api/groups/{group_id}/polls", json={
                "question": "PG-6 anonymous poll verification", "options": ["Yes", "No", "Maybe"],
                "allow_multiple": True, "anonymous_vote": True,
            }, cookies=sender_cookies, headers=headers)
            if anonymous_response.status_code != 200:
                raise RuntimeAcceptanceError("The actual anonymous poll-create endpoint failed.")
            anonymous_poll_id = int(anonymous_response.json().get("poll_id", 0))
            anonymous_message_id = int(anonymous_response.json().get("message_id", 0))
            poll_ids.append(anonymous_poll_id); poll_message_ids.append(anonymous_message_id)
            with core.db() as connection:
                anonymous_options = [int(row[0]) for row in connection.execute(
                    "SELECT id FROM poll_options WHERE poll_id=? ORDER BY position LIMIT 2", (anonymous_poll_id,)
                ).fetchall()]
            if len(anonymous_options) != 2:
                raise RuntimeAcceptanceError("The anonymous multi-choice poll did not retain both expected options.")
            anonymous_vote = client.post(
                f"/api/polls/{anonymous_poll_id}/vote", json={"option_ids": anonymous_options},
                cookies=recipient_cookies, headers=recipient_headers,
            )
            report["checks"]["multiple_choice_poll_accepts_multiple_options"] = anonymous_vote.status_code == 200
            hidden = client.get(f"/api/polls/{anonymous_poll_id}/votes", cookies=sender_cookies)
            report["checks"]["anonymous_poll_voter_identity_hidden"] = anonymous_vote.status_code == 200 and hidden.status_code == 403
            if not report["checks"]["multiple_choice_poll_accepts_multiple_options"] or not report["checks"]["anonymous_poll_voter_identity_hidden"]:
                raise RuntimeAcceptanceError("Multiple-choice acceptance or anonymous voter-identity privacy failed.")

            report["checks"]["application_authorization_and_host"] = len(host_events) == 0
            if not report["checks"]["application_authorization_and_host"]:
                raise RuntimeAcceptanceError("The PG-6 runtime test triggered an unexpected host rejection.")

    except RuntimeAcceptanceError as exc:
        report["issues"].append({"severity": "error", "code": "pg67_runtime_failed", "message": str(exc)})
    except Exception as exc:
        report["issues"].append({"severity": "error", "code": "pg67_runtime_failed",
                                 "message": f"PG-6.7 runtime acceptance failed safely ({type(exc).__name__}).",
                                 "diagnostics": _pg67_safe_diagnostics(exc, runtime_stage)})
    finally:
        # Remove only exact disposable records and generated storage keys.
        try:
            with migrator_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")
                if file_message_id is not None:
                    connection.execute("DELETE FROM xaciona.messages WHERE id=?", (file_message_id,))
                if upload_id:
                    connection.execute("DELETE FROM xaciona.messages WHERE file_id=?", (upload_id,))
                for message_id in poll_message_ids:
                    connection.execute("DELETE FROM xaciona.messages WHERE id=?", (message_id,))
                file_key = completed_file_id or upload_id
                if file_key:
                    connection.execute("DELETE FROM xaciona.files WHERE id=?", (file_key,))
                if upload_id:
                    connection.execute("DELETE FROM xaciona.uploads WHERE id=?", (upload_id,))
                if approval_id:
                    connection.execute("DELETE FROM xaciona.file_upload_approval_requests WHERE id=?", (approval_id,))
                token_hashes = [item[0] for item in sessions]
                if token_hashes:
                    placeholders = ",".join("?" for _ in token_hashes)
                    connection.execute(f"DELETE FROM xaciona.sessions WHERE token_hash IN ({placeholders})", tuple(token_hashes))
                for uid, gid, saved in restored_states:
                    if saved is None:
                        connection.execute("DELETE FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?", (uid, gid))
                    else:
                        connection.execute(
                            "UPDATE xaciona.conversation_user_state SET archived_at=?,pinned_at=?,favorite=?,manual_unread=?,"
                            "last_read_message_id=?,hidden_at=?,updated_at=? WHERE user_id=? AND group_id=?",
                            (saved["archived_at"], saved["pinned_at"], saved["favorite"], saved["manual_unread"],
                             saved["last_read_message_id"], saved["hidden_at"], saved["updated_at"], uid, gid),
                        )
                # Rate-limit calls made by the real upload HTTP endpoints are exercised
                # against PostgreSQL, but use a disposable HMAC key. Delete only rows
                # whose (scope, hash) pair was observed through that test-only key.
                rate_rows_created = 0
                rate_rows_removed = 0
                rate_rows_remaining = 0
                for rate_scope, rate_hash in sorted(test_rate_limit_rows):
                    present = int(connection.execute(
                        "SELECT COUNT(*) FROM xaciona.rate_limit_buckets WHERE scope=? AND key_hash=?",
                        (rate_scope, rate_hash),
                    ).fetchone()[0])
                    rate_rows_created += present
                    connection.execute(
                        "DELETE FROM xaciona.rate_limit_buckets WHERE scope=? AND key_hash=?",
                        (rate_scope, rate_hash),
                    )
                    still_present = int(connection.execute(
                        "SELECT COUNT(*) FROM xaciona.rate_limit_buckets WHERE scope=? AND key_hash=?",
                        (rate_scope, rate_hash),
                    ).fetchone()[0])
                    rate_rows_remaining += still_present
                    rate_rows_removed += max(0, present - still_present)
                report["fixtures"]["temporary_rate_limit_rows_created"] = rate_rows_created
                report["fixtures"]["temporary_rate_limit_rows_removed"] = rate_rows_removed
                report["fixtures"]["temporary_rate_limit_rows_remaining"] = rate_rows_remaining

                remaining = 0
                if token_hashes:
                    placeholders = ",".join("?" for _ in token_hashes)
                    remaining = int(connection.execute(
                        f"SELECT COUNT(*) FROM xaciona.sessions WHERE token_hash IN ({placeholders})", tuple(token_hashes)
                    ).fetchone()[0])
                report["fixtures"]["temporary_sessions_removed"] = len(token_hashes) - remaining
                report["fixtures"]["temporary_sessions_remaining"] = remaining
                report["fixtures"]["temporary_upload_removed"] = bool(not upload_id or connection.execute(
                    "SELECT COUNT(*) FROM xaciona.uploads WHERE id=?", (upload_id,)
                ).fetchone()[0] == 0)
                report["fixtures"]["temporary_file_removed"] = bool(not completed_file_id or connection.execute(
                    "SELECT COUNT(*) FROM xaciona.files WHERE id=?", (completed_file_id,)
                ).fetchone()[0] == 0)
                report["fixtures"]["missing_legacy_file_metadata_removed"] = bool(not missing_file_id or connection.execute(
                    "SELECT COUNT(*) FROM xaciona.files WHERE id=?", (missing_file_id,)
                ).fetchone()[0] == 0)
                if missing_file_id:
                    connection.execute("DELETE FROM xaciona.files WHERE id=?", (missing_file_id,))
                    report["fixtures"]["missing_legacy_file_metadata_removed"] = connection.execute(
                        "SELECT COUNT(*) FROM xaciona.files WHERE id=?", (missing_file_id,)
                    ).fetchone()[0] == 0
                report["fixtures"]["temporary_file_message_removed"] = bool(not file_message_id or connection.execute(
                    "SELECT COUNT(*) FROM xaciona.messages WHERE id=?", (file_message_id,)
                ).fetchone()[0] == 0)
                report["fixtures"]["temporary_approval_removed"] = bool(not approval_id or connection.execute(
                    "SELECT COUNT(*) FROM xaciona.file_upload_approval_requests WHERE id=?", (approval_id,)
                ).fetchone()[0] == 0)
                report["fixtures"]["temporary_poll_messages_removed"] = all(
                    connection.execute("SELECT COUNT(*) FROM xaciona.messages WHERE id=?", (mid,)).fetchone()[0] == 0
                    for mid in poll_message_ids
                ) and all(
                    connection.execute("SELECT COUNT(*) FROM xaciona.polls WHERE id=?", (pid,)).fetchone()[0] == 0
                    for pid in poll_ids
                )
                state_ok = True
                for uid, gid, saved in restored_states:
                    current = connection.execute(
                        "SELECT archived_at,pinned_at,favorite,manual_unread,last_read_message_id,hidden_at,updated_at "
                        "FROM xaciona.conversation_user_state WHERE user_id=? AND group_id=?", (uid, gid)
                    ).fetchone()
                    state_ok = state_ok and ((current is None) if saved is None else (current is not None and _row_dict(current) == saved))
                report["fixtures"]["conversation_state_restored"] = state_ok
            db_cleanup_succeeded = True
        except Exception as exc:
            report["issues"].append({"severity": "error", "code": "pg67_cleanup_failed",
                                     "message": f"PG-6.7 fixture cleanup failed ({type(exc).__name__}); inspect staging before retrying."})
        # Filesystem cleanup is restricted to the random IDs returned by the real app.
        if db_cleanup_succeeded:
            for directory, key in ((settings.data_dir / "files", completed_file_id or upload_id),
                                   (settings.data_dir / "uploads_tmp", upload_id)):
                if key and re_full_upload_id(key):
                    try: (directory / key).unlink(missing_ok=True)
                    except OSError:
                        report["issues"].append({"severity": "error", "code": "pg67_storage_cleanup_failed",
                                                 "message": "A PG-6.7 synthetic storage fixture could not be removed."})
        if core is not None:
            upload_blob_path = core.TMP_DIR / upload_id if upload_id else None
            file_blob_path = core.FILES_DIR / (completed_file_id or upload_id) if (completed_file_id or upload_id) else None
        else:
            upload_blob_path = settings.data_dir / "uploads_tmp" / upload_id if upload_id else None
            file_blob_path = settings.data_dir / "files" / (completed_file_id or upload_id) if (completed_file_id or upload_id) else None
        report["fixtures"]["temporary_upload_blob_removed"] = bool(upload_blob_path is None or not upload_blob_path.exists())
        report["fixtures"]["temporary_file_blob_removed"] = bool(file_blob_path is None or not file_blob_path.exists())
        if core is not None:
            try: core.close_database_backend()
            except Exception: pass
        try: migrator_backend.close()
        except Exception: report["issues"].append({"severity": "error", "code": "pg67_pool_close_failed",
                                                    "message": "PG-6.7 migrator pool did not close cleanly."})
        if old_hosts is None: os.environ.pop("XACIONA_ALLOWED_HOSTS", None)
        else: os.environ["XACIONA_ALLOWED_HOSTS"] = old_hosts
        if old_maintenance is None: os.environ.pop("XACIONA_DISABLE_BACKGROUND_MAINTENANCE", None)
        else: os.environ["XACIONA_DISABLE_BACKGROUND_MAINTENANCE"] = old_maintenance
        report["fixtures"]["unexpected_host_rejection_events"] = len(host_events)
        report["fixtures"]["pg7_audit_events_captured_in_memory"] = len(audit_events)
        checks_passed = bool(report["checks"]) and all(value is True for value in report["checks"].values())
        fixtures = report["fixtures"]
        cleanup_passed = (
            fixtures["temporary_sessions_remaining"] == 0
            and fixtures["temporary_sessions_removed"] == fixtures["temporary_sessions_created"]
            and fixtures["temporary_rate_limit_rows_removed"] == fixtures["temporary_rate_limit_rows_created"]
            and fixtures["temporary_rate_limit_rows_remaining"] == 0
            and fixtures["temporary_upload_removed"] and fixtures["temporary_upload_blob_removed"]
            and fixtures["temporary_file_removed"] and fixtures["temporary_file_blob_removed"]
            and fixtures["missing_legacy_file_metadata_removed"]
            and fixtures["temporary_file_message_removed"] and fixtures["temporary_approval_removed"]
            and fixtures["temporary_poll_messages_removed"] and fixtures["conversation_state_restored"]
        )
        report["checks"]["runtime_fixture_cleanup"] = bool(cleanup_passed)
        report["status"] = "passed" if checks_passed and cleanup_passed and not report["issues"] else "blocked"
    return report


def re_full_upload_id(value: str) -> bool:
    import re
    return bool(re.fullmatch(r"[0-9a-f]{32}", str(value), re.IGNORECASE))


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="XACIONA PG-6.7 real application HTTP acceptance")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = run_pg6_runtime_acceptance(args.report)
        _write_report(args.report, result)
        print(json.dumps(result, sort_keys=True, indent=2))
        print(f"Report: {args.report}")
        print(f"PG-6.7 runtime acceptance: {result['status']}")
        return 0 if result["status"] == "passed" else 2
    except RuntimeAcceptanceError as exc:
        print(f"PG-6.7 runtime acceptance blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
