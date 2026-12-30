"""PG-4.6 application-role session resolver and account-query acceptance.

A short-lived synthetic session is inserted by xaciona_migrator, resolved by
the actual app.auth_context.auth_context_from_token function using xaciona_app,
then revoked and verified absent. A separate expired probe is rejected. All
probe rows are removed in finally; no real user's credentials or session tokens
are inspected or emitted.
"""
from __future__ import annotations
from .exclusive_publication import publish_exclusive

import hashlib
import json
import os
import secrets
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend


class RuntimeAcceptanceError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_report(path: Path, report: dict[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise RuntimeAcceptanceError("The PG-4.6 runtime report destination already exists.")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise RuntimeAcceptanceError("A partial PG-4.6 runtime report already exists.")
    payload = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    created = False
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        created = publish_exclusive(temporary, destination)
    finally:
        try:
            if created:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass


def run_pg46_runtime_acceptance(*, report_path: Path) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_database.split("_", 2)[:2] != ["xaciona", "pg42"]:
        raise RuntimeAcceptanceError("PG-4.6 runtime acceptance requires an isolated xaciona_pg42_* PostgreSQL target.")
    if settings.postgres_user != "xaciona_app" or not settings.postgres_password:
        raise RuntimeAcceptanceError("The application runtime probe must connect using the xaciona_app identity.")
    migrator_password = os.environ.get("XACIONA_MIGRATOR_DB_PASSWORD", "")
    if not migrator_password:
        raise RuntimeAcceptanceError("The protected xaciona_migrator credential is required for temporary probe-row management.")

    migrator_settings = replace(
        settings,
        postgres_user="xaciona_migrator",
        postgres_password=migrator_password,
        postgres_pool_min_size=0,
        postgres_pool_max_size=1,
    )
    app_backend: PostgreSQLBackend | None = None
    migrator_backend = PostgreSQLBackend(migrator_settings)
    raw_valid_token = secrets.token_urlsafe(32)
    raw_expired_token = secrets.token_urlsafe(32)
    valid_hash = hashlib.sha256(raw_valid_token.encode("utf-8")).hexdigest()
    expired_hash = hashlib.sha256(raw_expired_token.encode("utf-8")).hexdigest()
    valid_session_id = secrets.token_urlsafe(24)
    expired_session_id = secrets.token_urlsafe(24)
    probe_user_id: int | None = None
    inserted_hashes: list[str] = []
    core = None

    report: dict[str, Any] = {
        "report_version": 1,
        "phase": "PG-4.6",
        "generated_at": _utc_now(),
        "status": "blocked",
        "target": {"backend": "postgresql", "database": settings.postgres_database, "application_role": "xaciona_app"},
        "checks": {},
        "probe": {
            "temporary_sessions_created": 0,
            "temporary_sessions_removed": 0,
            "temporary_sessions_remaining": None,
            "raw_tokens_reported": False,
        },
        "writes_performed": True,
        "production_cutover_authorized": False,
        "issues": [],
    }

    try:
        # Select an active account without returning any identity to the report.
        with migrator_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            connection.execute("SET LOCAL search_path TO xaciona")
            identity = connection.execute(
                "SELECT current_database() AS database_name, session_user AS session_role, current_user AS effective_role"
            ).fetchone()
            if (
                identity is None
                or identity["database_name"] != settings.postgres_database
                or identity["session_role"] != "xaciona_migrator"
                or identity["effective_role"] != "xaciona_owner"
            ):
                raise RuntimeAcceptanceError("Migrator role identity does not match the PG-4.6 staging contract.")
            from .pg10_runtime_fixture_guard import account_fixture
            probe_user_id = account_fixture(connection)
            if probe_user_id is None:
                row = connection.execute(
                    "SELECT id FROM xaciona.users WHERE is_active=1 ORDER BY is_admin,id LIMIT 1"
                ).fetchone()
                if row is None:
                    raise RuntimeAcceptanceError("PG-4.6 requires at least one active migrated account for the application session-resolver probe.")
                probe_user_id = int(row["id"])

            now = int(time.time())
            connection.execute(
                "INSERT INTO xaciona.sessions "
                "(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
                "VALUES (?,?,?,?,?,?,?,?,NULL)",
                (valid_hash, probe_user_id, now, now + 180, valid_session_id, now,
                 "XACIONA PG-4.6 runtime acceptance probe", "127.0.0.1"),
            )
            inserted_hashes.append(valid_hash)
            connection.execute(
                "INSERT INTO xaciona.sessions "
                "(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
                "VALUES (?,?,?,?,?,?,?,?,NULL)",
                (expired_hash, probe_user_id, now - 180, now - 60, expired_session_id, now - 180,
                 "XACIONA PG-4.6 expired-session probe", "127.0.0.1"),
            )
            inserted_hashes.append(expired_hash)
        report["probe"]["temporary_sessions_created"] = 2

        # Import app.main first. app.auth_context imports app.main itself, and
        # app.main imports auth_context during composition. Starting with
        # app.auth_context creates a partially-initialized-module cycle.
        # Environment already selects xaciona_app before this import.
        from app import main as core_module
        from app.auth_context import auth_context_from_token
        core = core_module
        resolved = auth_context_from_token(raw_valid_token, touch=False)
        report["checks"]["actual_application_session_resolution"] = bool(
            resolved
            and int(resolved["user"]["id"]) == probe_user_id
            and resolved["session"]["session_id"] == valid_session_id
        )
        expired_result = auth_context_from_token(raw_expired_token, touch=False)
        report["checks"]["expired_session_rejected"] = expired_result is None

        # Run the same account/profile/challenge read shapes through core.db(),
        # which is backed by the actual xaciona_app PostgreSQL identity.
        with core.db() as app_connection:
            app_identity = app_connection.execute(
                "SELECT current_database() AS database_name, session_user AS session_role, "
                "current_user AS effective_role, current_schema() AS schema_name"
            ).fetchone()
            report["checks"]["application_role_identity"] = bool(
                app_identity
                and app_identity["database_name"] == settings.postgres_database
                and app_identity["session_role"] == "xaciona_app"
                and app_identity["effective_role"] == "xaciona_app"
                and app_identity["schema_name"] == "xaciona"
            )
            app_connection.execute(
                "SELECT COUNT(*) FROM join_requests WHERE status='pending' AND data_purged=0"
            ).fetchone()
            app_connection.execute(
                "SELECT * FROM user_settings WHERE user_id=?", (probe_user_id,)
            ).fetchone()
            app_connection.execute(
                "SELECT excluded_user_id FROM privacy_exceptions WHERE user_id=? AND setting=? ORDER BY excluded_user_id",
                (probe_user_id, "avatar_visibility"),
            ).fetchall()
            app_connection.execute(
                "SELECT lc.user_id,lc.expires_at,u.is_active,u.totp_enabled "
                "FROM login_challenges lc JOIN users u ON u.id=lc.user_id "
                "WHERE lc.token_hash=? AND lc.expires_at>? LIMIT 1",
                ("0" * 64, int(time.time())),
            ).fetchone()
        report["checks"]["application_role_account_queries"] = True

        # Close app pool before revocation. The cleanup is done through migrator.
        core.close_database_backend()
        core = None
        with migrator_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            connection.execute("SET LOCAL search_path TO xaciona")
            delete_cursor = connection.execute(
                "DELETE FROM xaciona.sessions WHERE token_hash IN (?,?)",
                (valid_hash, expired_hash),
            )
            removed = int(delete_cursor.rowcount)
        report["probe"]["temporary_sessions_removed"] = max(0, removed)
        report["checks"]["probe_session_cleanup_count"] = removed == 2

        # A fresh application backend must no longer resolve the revoked probe.
        # Keep the same import order as the first probe to avoid the
        # app.auth_context <-> app.main composition cycle.
        from app import main as core_module_after_revoke
        from app.auth_context import auth_context_from_token as resolve_after_revoke
        core = core_module_after_revoke
        revoked_result = resolve_after_revoke(raw_valid_token, touch=False)
        report["checks"]["revoked_session_rejected"] = revoked_result is None
        core.close_database_backend()
        core = None

        with migrator_backend.transaction() as connection:
            connection.execute("SET LOCAL ROLE xaciona_owner")
            connection.execute("SET LOCAL search_path TO xaciona")
            remaining = int(connection.execute(
                "SELECT COUNT(*) FROM xaciona.sessions WHERE token_hash IN (?,?)",
                (valid_hash, expired_hash),
            ).fetchone()[0])
        report["probe"]["temporary_sessions_remaining"] = remaining
        checks_passed = all(report["checks"].values()) and remaining == 0
        report["status"] = "passed" if checks_passed else "blocked"
        if not checks_passed:
            report["issues"].append({
                "severity": "error",
                "code": "pg46_runtime_acceptance_failed",
                "message": "One or more application-role session/account runtime checks failed.",
            })
        return report
    finally:
        if core is not None:
            try:
                core.close_database_backend()
            except Exception:
                pass
        # Best-effort cleanup protects the target even if a preceding step fails.
        if inserted_hashes:
            try:
                with migrator_backend.transaction() as connection:
                    connection.execute("SET LOCAL ROLE xaciona_owner")
                    connection.execute("SET LOCAL search_path TO xaciona")
                    connection.execute(
                        "DELETE FROM xaciona.sessions WHERE token_hash IN (?,?)",
                        (valid_hash, expired_hash),
                    )
            except Exception:
                pass
        try:
            with migrator_backend.transaction() as connection:
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")
                remaining = int(connection.execute(
                    "SELECT COUNT(*) FROM xaciona.sessions WHERE token_hash IN (?,?)",
                    (valid_hash, expired_hash),
                ).fetchone()[0])
            report["probe"]["temporary_sessions_remaining"] = remaining
        except Exception:
            report["probe"]["temporary_sessions_remaining"] = None
        migrator_backend.close()
        raw_valid_token = ""
        raw_expired_token = ""
        valid_hash = ""
        expired_hash = ""
        if report["status"] == "blocked":
            pass
        # The caller writes the report after return; the report never contains the secrets above.


def run_and_write(report_path: Path) -> dict[str, Any]:
    report = run_pg46_runtime_acceptance(report_path=report_path)
    _write_report(report_path, report)
    return report
