"""PG-7.7 real FastAPI/PostgreSQL security runtime acceptance.

Creates one synthetic TOTP-enabled administrator, exercises the real sign-in,
rate-limit, recovery-code and audit-console workflows, then removes all fixture
accounts/sessions/capabilities/buckets/alerts. The resulting central audit
records are intentionally retained as durable test evidence.
"""
from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import secrets
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration.pg7_bulk_common import read_json, utc_now, validate_report, write_json

PHASE = "PG-7.7"


class PG77Error(RuntimeError):
    pass


def _same_origin_headers(base_url: str) -> dict[str, str]:
    """Return the Origin header required by the application's CSRF boundary.

    The unauthenticated login and TOTP challenge endpoints intentionally reject
    unsafe requests that omit both Origin and Referer. TestClient does not add
    either header automatically, so the runtime acceptance client must emulate
    a same-origin browser request instead of weakening the production middleware.
    """
    parsed = urlsplit(str(base_url))
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise PG77Error("PG-7.7 TestClient base URL cannot produce a valid same-origin Origin header.")
    return {"Origin": f"{parsed.scheme}://{parsed.netloc}"}


def _safe_response_diagnostic(response: Any) -> str:
    """Describe an HTTP failure without including credentials or cookie values."""
    try:
        payload = response.json()
    except Exception:
        payload = {}
    code = payload.get("code") if isinstance(payload, dict) else None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    parts = [f"HTTP {getattr(response, 'status_code', 'unknown')}"]
    if isinstance(code, str) and code:
        parts.append(f"code={code[:80]}")
    if isinstance(detail, str) and detail:
        parts.append(f"detail={detail[:180]}")
    request_id = getattr(response, "headers", {}).get("X-Xaciona-Request-ID")
    if isinstance(request_id, str) and request_id:
        parts.append(f"request_id={request_id[:80]}")
    return "; ".join(parts)


class _RateLimitFailureCapture(logging.Handler):
    """Capture safe PostgreSQL diagnostics for the middleware rate-limit 503.

    The public response deliberately remains generic. This temporary handler
    records only exception class, SQLSTATE, and PostgreSQL diagnostic object
    names; it never records SQL text, bind values, credentials, cookies, or
    exception context that could contain request data.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.details: dict[str, str] | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if "Persistent rate-limit service failed" not in record.getMessage():
            return
        exc = record.exc_info[1] if record.exc_info else None
        if exc is None:
            self.details = {"exception_type": "UnknownException"}
            return
        chain = []
        current = exc
        for _ in range(8):
            if current is None or current in chain:
                break
            chain.append(current)
            current = current.__cause__ or current.__context__
        database_exc = next((item for item in chain if getattr(item, "sqlstate", None)), chain[-1])
        details = {"exception_type": type(database_exc).__name__}
        sqlstate = getattr(database_exc, "sqlstate", None)
        if isinstance(sqlstate, str) and len(sqlstate) <= 5:
            details["sqlstate"] = sqlstate
        diag = getattr(database_exc, "diag", None)
        if diag is not None:
            for key in ("message_primary", "schema_name", "table_name", "column_name", "constraint_name", "routine_name"):
                value = getattr(diag, key, None)
                if isinstance(value, str) and value:
                    details[key] = " ".join(value.split())[:160]
        self.details = details


def _format_rate_limit_failure(details: dict[str, str] | None) -> str:
    if not details:
        return "rate-limit database exception details were not captured"
    allowed = ("exception_type", "sqlstate", "message_primary", "schema_name", "table_name", "column_name", "constraint_name", "routine_name")
    return "; ".join(f"{key}={details[key]}" for key in allowed if key in details)


def _safe_runtime_exception_diagnostic(exc: Exception) -> str:
    """Return a bounded diagnostic without SQL text, bind values, or secrets."""
    if isinstance(exc, PG77Error):
        return " ".join(str(exc).split())[:400]
    current: BaseException | None = exc
    chain: list[BaseException] = []
    for _ in range(8):
        if current is None or current in chain:
            break
        chain.append(current)
        current = current.__cause__ or current.__context__
    database_exc = next((item for item in chain if getattr(item, "sqlstate", None)), chain[0] if chain else exc)
    details = [f"exception_type={type(database_exc).__name__}"]
    sqlstate = getattr(database_exc, "sqlstate", None)
    if isinstance(sqlstate, str) and len(sqlstate) <= 5:
        details.append(f"sqlstate={sqlstate}")
    diag = getattr(database_exc, "diag", None)
    if diag is not None:
        for key in ("message_primary", "schema_name", "table_name", "column_name", "constraint_name", "routine_name"):
            value = getattr(diag, key, None)
            if isinstance(value, str) and value:
                details.append(f"{key}={' '.join(value.split())[:160]}")
    return "; ".join(details)[:600]


def _verify_prerequisites(target_database: str, pg75: Path, pg76: Path) -> dict[str, Any]:
    p75 = validate_report(read_json(pg75, "PG-7.5 VerifyOnly"), phase="PG-7.5", mode="verify_only",
                          target_database=target_database)
    p76 = validate_report(read_json(pg76, "PG-7.6 VerifyOnly"), phase="PG-7.6", mode="verify_only",
                          target_database=target_database)
    startup = p75.get("startup_guard", {})
    if (p75.get("audit_chain", {}).get("status") != "verified"
            or startup.get("released") is not True
            or startup.get("ready_marker_signed") is not True):
        raise PG77Error("PG-7.5 audit-chain VerifyOnly and authenticated signed startup release are required.")
    if p76.get("schema_migrations", {}).get("current_version") != "0004":
        raise PG77Error(
            "PG-7.6 schema migration 0004 must be verified before runtime acceptance; "
            "it grants the reviewed users, login_challenges, and sessions runtime privileges."
        )
    return {"pg75_verify": p75.get("generated_at"), "pg76_verify": p76.get("generated_at")}


def _migrator_backend(target_database: str) -> PostgreSQLBackend:
    settings = load_database_settings()
    password = os.environ.get("XACIONA_PG_MIGRATOR_PASSWORD", "")
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_app" or settings.postgres_database != target_database:
        raise PG77Error("PG-7.7 application process must be configured as xaciona_app for the requested staging database.")
    if not password or len(password) < 32:
        raise PG77Error("PG-7.7 requires the separately protected migrator credential in the process environment.")
    return PostgreSQLBackend(replace(settings, postgres_user="xaciona_migrator", postgres_password=password,
                                     postgres_pool_min_size=0, postgres_pool_max_size=2))


def run_pg77(*, target_database: str, staging_data_dir: Path, pg75_verify_report: Path,
             pg76_verify_report: Path, report_path: Path) -> dict[str, Any]:
    prereq = _verify_prerequisites(target_database, pg75_verify_report, pg76_verify_report)
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_app" or settings.postgres_database != target_database:
        raise PG77Error("Runtime acceptance must execute through the restricted xaciona_app role.")
    staging_data_dir = Path(staging_data_dir).resolve(strict=True)
    required = [staging_data_dir / name for name in ("audit.key", "rate_limit.key", "totp.key", ".xaciona-pg7-audit-chain-ready")]
    if any(not path.is_file() for path in required):
        raise PG77Error("Verified staging keys or PG-7.5 signed ready marker are missing.")

    # Import the application only after environment configuration has selected
    # xaciona_app and the staging DATA directory.
    from app import main as core
    from app import audit, rate_limit
    from app.security import hash_password
    import app.security_factors as security_factors

    password = secrets.token_urlsafe(36)
    username = "pg7-runtime-" + uuid.uuid4().hex[:12]
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    now = int(time.time())
    user_id: int | None = None
    scope = "pg77_probe_" + uuid.uuid4().hex
    audit_scope = "pg7.runtime.acceptance." + uuid.uuid4().hex
    raw_rate_key = secrets.token_urlsafe(32)
    bucket_hash: str | None = None
    login_source_bucket_hash: str | None = None
    login_source_telemetry_fingerprint: str | None = None
    synthetic_event_id: int | None = None
    runtime_client_host = "pg77-" + uuid.uuid4().hex[:12]
    fixture = {"temporary_user_created": False, "temporary_sessions_removed": 0,
               "temporary_login_challenges_removed": 0, "temporary_recovery_codes_removed": 0,
               "temporary_verification_grants_removed": 0, "temporary_rate_limit_rows_removed": 0,
               "temporary_telemetry_rows_removed": 0, "temporary_alerts_removed": 0,
               "temporary_user_removed": False, "temporary_login_source_rows_removed": 0,
               "temporary_login_source_telemetry_rows_removed": 0,
               "synthetic_audit_events_retained": 0,
               "cleanup_failed": False, "raw_credentials_reported": False,
               "totp_secret_reported": False}
    checks: dict[str, bool] = {}
    migrator = _migrator_backend(target_database)
    maintenance_env_name = "XACIONA_DISABLE_BACKGROUND_MAINTENANCE"
    previous_maintenance_env = os.environ.get(maintenance_env_name)
    failure_message: str | None = None
    try:
        encrypted_secret = Fernet((staging_data_dir / "totp.key").read_bytes()).encrypt(secret.encode("ascii"))
        with migrator.transaction() as conn:
            conn.execute("SET LOCAL ROLE xaciona_owner")
            conn.execute("SET LOCAL search_path TO xaciona")
            cur = conn.execute(
                "INSERT INTO xaciona.users(username,display_name,password_hash,is_admin,is_active,created_at,totp_enabled,totp_secret_enc,totp_last_counter) "
                "VALUES(?,?,?,?,?,?,?,?,?) RETURNING id",
                (username, "PG7 Runtime Synthetic", hash_password(password), 1, 1, now, 1, encrypted_secret, -1),
            )
            row = cur.fetchone()
            user_id = int(row[0])
            fixture["temporary_user_created"] = True

        # The TestClient lifespan runs the actual startup guard, database health,
        # audit-key/chain verification and rate-limit-key marker validation.
        from fastapi.testclient import TestClient
        os.environ[maintenance_env_name] = "1"
        with TestClient(core.app, base_url="http://127.0.0.1", client=(runtime_client_host, 50000)) as client:
            # The production middleware requires Origin/Referer on unsafe
            # unauthenticated requests. Starlette TestClient does not synthesize
            # browser Origin headers, so explicitly emulate the same-origin
            # browser requests for password and TOTP challenge submission.
            same_origin_headers = _same_origin_headers(str(client.base_url))

            unauth = client.get("/api/admin/security/audit/integrity")
            checks["unauthenticated_admin_audit_denied"] = unauth.status_code in (401, 403)

            # Give this run a unique synthetic peer address so the middleware's
            # login_source bucket cannot inherit attempts from earlier acceptance
            # runs. Capture the middleware's internal database exception while
            # keeping the HTTP response generic and security-safe.
            login_source_bucket_hash = rate_limit.fingerprint("login_source", runtime_client_host)
            login_source_telemetry_fingerprint = login_source_bucket_hash[:20]
            limiter_capture = _RateLimitFailureCapture()
            core.logger.addHandler(limiter_capture)
            try:
                login = client.post(
                    "/api/login",
                    json={"username": username, "password": password},
                    headers=same_origin_headers,
                )
            finally:
                core.logger.removeHandler(limiter_capture)
                limiter_capture.close()
            checks["http_password_login_requires_totp"] = login.status_code == 200 and login.json().get("requires_2fa") is True
            if not checks["http_password_login_requires_totp"]:
                detail = _safe_response_diagnostic(login)
                if login.status_code == 503:
                    detail += "; " + _format_rate_limit_failure(limiter_capture.details)
                raise PG77Error(
                    "The real HTTP login endpoint did not issue the expected TOTP challenge ("
                    + detail + ")."
                )
            code = security_factors._totp_code(secret, int(core.now() // 30))
            second = client.post(
                "/api/login/2fa", json={"code": code}, headers=same_origin_headers
            )
            checks["http_totp_login"] = second.status_code == 200 and client.cookies.get(core.COOKIE) is not None
            if not checks["http_totp_login"]:
                raise PG77Error("The real HTTP TOTP verification endpoint did not establish a session.")

            integrity = client.get("/api/admin/security/audit/integrity")
            checks["http_admin_audit_integrity"] = integrity.status_code == 200 and integrity.json().get("status") == "verified"
            listing = client.get("/api/admin/security/audit?limit=10")
            checks["http_admin_audit_listing"] = listing.status_code == 200 and isinstance(listing.json().get("events"), list)
            alerts = client.get("/api/admin/security/audit/alerts?status=all")
            checks["http_admin_audit_alerts"] = alerts.status_code == 200
            export = client.get("/api/admin/security/audit/export?format=json&limit=50")
            checks["http_admin_audit_export"] = export.status_code == 200 and "application/json" in export.headers.get("content-type", "")
            activity = client.get("/api/me/security/activity")
            checks["http_personal_security_activity"] = activity.status_code == 200 and isinstance(activity.json(), list)

            # Exercise normal persistent rate-limit state and the telemetry INSERT
            # path using synthetic values. The key is never emitted to reports.
            bucket_hash = rate_limit.fingerprint(scope, raw_rate_key)
            first = rate_limit.consume_request_budget(scope, raw_rate_key, 1, 3600, timestamp=now)
            second_budget = rate_limit.consume_request_budget(scope, raw_rate_key, 1, 3600, timestamp=now)
            checks["persistent_rate_limit_enforced"] = first == 0 and second_budget > 0
            with core.db() as conn:
                bucket = conn.execute("SELECT 1 FROM rate_limit_buckets WHERE scope=? AND key_hash=?", (scope, bucket_hash)).fetchone()
                telemetry = conn.execute("SELECT COUNT(*) AS n FROM security_events WHERE scope=?", (scope,)).fetchone()
            checks["security_event_telemetry_written"] = bucket is not None and int(telemetry["n"]) >= 1

            # Recovery-code hashes are written and consumed through xaciona_app;
            # the cleartext exists only in this process and is never reported.
            with core.db() as conn:
                recovery = security_factors._generate_recovery_codes(conn, user_id, count=2)
                first_use = security_factors._consume_recovery_code(conn, user_id, recovery[0])
                replay = security_factors._consume_recovery_code(conn, user_id, recovery[0])
                remaining = int(conn.execute("SELECT COUNT(*) FROM totp_recovery_codes WHERE user_id=? AND used_at IS NULL", (user_id,)).fetchone()[0])
            checks["recovery_code_single_use"] = first_use is True and replay is False and remaining == 1

            # Generate one synthetic critical event to exercise alert creation,
            # read, and restricted acknowledgement through the real API.
            with core.db() as conn:
                synthetic_event_id = audit.write_event(
                    conn, event_type="pg77_runtime_probe", result="denied", actor_user_id=user_id,
                    action_scope=audit_scope, metadata={"synthetic": True},
                    source_hint="local/unknown", severity="critical",
                )
            alert_list = client.get("/api/admin/security/audit/alerts?status=open")
            matched = []
            if alert_list.status_code == 200:
                matched = [item for item in alert_list.json() if item.get("event_id") == synthetic_event_id]
            checks["audit_alert_created_and_listed"] = bool(matched)
            if matched:
                csrf = client.cookies.get(core.CSRF_COOKIE)
                ack_headers = dict(same_origin_headers)
                if csrf:
                    ack_headers[core.CSRF_HEADER] = csrf
                ack = client.post(
                    f"/api/admin/security/audit/alerts/{matched[0]['id']}/acknowledge",
                    headers=ack_headers,
                )
                checks["audit_alert_acknowledgement"] = ack.status_code == 200 and ack.json().get("status") == "acknowledged"
            else:
                checks["audit_alert_acknowledgement"] = False

            final_integrity = client.get("/api/admin/security/audit/integrity")
            checks["audit_chain_valid_after_runtime"] = final_integrity.status_code == 200 and final_integrity.json().get("status") == "verified"

        if not all(checks.values()):
            failed = sorted(key for key, value in checks.items() if not value)
            raise PG77Error("PG-7.7 runtime acceptance checks failed: " + ", ".join(failed))
    except Exception as exc:
        failure_message = _safe_runtime_exception_diagnostic(exc)
    finally:
        # Remove only exact synthetic fixture rows. Append-only audit events are
        # intentionally retained as durable test evidence and reported by count.
        if user_id is not None:
            try:
                with migrator.transaction() as conn:
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    conn.execute("SET LOCAL search_path TO xaciona")
                    fixture["temporary_sessions_removed"] = int(conn.execute("DELETE FROM xaciona.sessions WHERE user_id=?", (user_id,)).rowcount)
                    fixture["temporary_login_challenges_removed"] = int(conn.execute("DELETE FROM xaciona.login_challenges WHERE user_id=?", (user_id,)).rowcount)
                    fixture["temporary_recovery_codes_removed"] = int(conn.execute("DELETE FROM xaciona.totp_recovery_codes WHERE user_id=?", (user_id,)).rowcount)
                    fixture["temporary_verification_grants_removed"] = int(conn.execute("DELETE FROM xaciona.security_verification_grants WHERE user_id=?", (user_id,)).rowcount)
                    if synthetic_event_id is not None:
                        fixture["temporary_alerts_removed"] = int(conn.execute(
                            "DELETE FROM xaciona.security_audit_alerts WHERE event_id=?", (synthetic_event_id,)
                        ).rowcount)
                    if bucket_hash is not None:
                        fixture["temporary_telemetry_rows_removed"] = int(conn.execute(
                            "DELETE FROM xaciona.security_events WHERE scope=?", (scope,)
                        ).rowcount)
                        fixture["temporary_rate_limit_rows_removed"] = int(conn.execute(
                            "DELETE FROM xaciona.rate_limit_buckets WHERE scope=? AND key_hash=?", (scope, bucket_hash)
                        ).rowcount)
                    if login_source_bucket_hash is not None:
                        fixture["temporary_login_source_telemetry_rows_removed"] = int(conn.execute(
                            "DELETE FROM xaciona.security_events WHERE scope='login_source' AND key_fingerprint=?",
                            (login_source_telemetry_fingerprint,),
                        ).rowcount)
                        fixture["temporary_login_source_rows_removed"] = int(conn.execute(
                            "DELETE FROM xaciona.rate_limit_buckets WHERE scope='login_source' AND key_hash=?",
                            (login_source_bucket_hash,),
                        ).rowcount)
                    # Keep only this run's append-only test event as durable evidence.
                    fixture["synthetic_audit_events_retained"] = int(conn.execute(
                        "SELECT COUNT(*) FROM xaciona.security_audit_events WHERE action_scope=?", (audit_scope,)
                    ).fetchone()[0])
                    fixture["temporary_user_removed"] = int(conn.execute("DELETE FROM xaciona.users WHERE id=?", (user_id,)).rowcount) == 1
                # Verify that the account-bound fixtures are gone. Audit events
                # intentionally remain because they are append-only evidence.
                with migrator.transaction() as conn:
                    conn.execute("SET LOCAL ROLE xaciona_owner")
                    conn.execute("SET LOCAL search_path TO xaciona")
                    remaining = conn.execute(
                        "SELECT "
                        "(SELECT COUNT(*) FROM xaciona.users WHERE id=?) + "
                        "(SELECT COUNT(*) FROM xaciona.sessions WHERE user_id=?) + "
                        "(SELECT COUNT(*) FROM xaciona.login_challenges WHERE user_id=?) + "
                        "(SELECT COUNT(*) FROM xaciona.totp_recovery_codes WHERE user_id=?) + "
                        "(SELECT COUNT(*) FROM xaciona.security_verification_grants WHERE user_id=?) + "
                        "(SELECT COUNT(*) FROM xaciona.security_audit_alerts WHERE event_id=?) + "
                        "(SELECT COUNT(*) FROM xaciona.security_events WHERE scope=?) + "
                        "(SELECT COUNT(*) FROM xaciona.rate_limit_buckets WHERE scope=? AND key_hash=?) + "
                        "(SELECT COUNT(*) FROM xaciona.rate_limit_buckets WHERE scope='login_source' AND key_hash=?) + "
                        "(SELECT COUNT(*) FROM xaciona.security_events WHERE scope='login_source' AND key_fingerprint=?)",
                        (user_id, user_id, user_id, user_id, user_id, synthetic_event_id or -1,
                         scope, scope, bucket_hash or "", login_source_bucket_hash or "",
                         login_source_telemetry_fingerprint or ""),
                    ).fetchone()[0]
                    if int(remaining) != 0:
                        fixture["cleanup_failed"] = True
            except Exception:
                fixture["cleanup_failed"] = True
        try:
            if previous_maintenance_env is None:
                os.environ.pop(maintenance_env_name, None)
            else:
                os.environ[maintenance_env_name] = previous_maintenance_env
        finally:
            migrator.close()

    checks["runtime_fixture_cleanup"] = not fixture.get("cleanup_failed", False)
    failed_checks = sorted(key for key, value in checks.items() if value is not True)
    issues = []
    if failure_message:
        issues.append({"code": "pg77_runtime_failed", "severity": "error", "message": failure_message})
    if fixture.get("cleanup_failed"):
        issues.append({"code": "pg77_fixture_cleanup_failed", "severity": "error",
                       "message": "One or more exact synthetic fixture rows could not be removed or independently verified."})
    if failed_checks and not issues:
        issues.append({"code": "pg77_runtime_checks_failed", "severity": "error",
                       "message": "Runtime checks failed: " + ", ".join(failed_checks)})
    accepted = not issues and not failed_checks
    report = {"report_version": 1, "phase": PHASE, "mode": "runtime_acceptance", "generated_at": utc_now(),
              "status": "passed" if accepted else "blocked", "issues": issues,
              "checks": checks, "failed_checks": failed_checks, "fixtures": fixture, "prerequisites": prereq,
              "target": {"database": target_database, "application_role": "xaciona_app", "staging_data_directory_name": staging_data_dir.name},
              "audit_events_retained_as_test_evidence": True, "raw_tokens_reported": False,
              "file_contents_reported": False, "writes_performed": bool(fixture.get("temporary_user_created") or synthetic_event_id is not None),
              "sqlite_source_modified": False, "production_cutover_authorized": False,
              "redis": {"used_for_durable_state": False, "required": False, "authoritative": False}}
    write_json(report_path, report)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.7 real HTTP security runtime acceptance")
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--staging-data-directory", required=True, type=Path)
    parser.add_argument("--pg75-verify-report", required=True, type=Path)
    parser.add_argument("--pg76-verify-report", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = run_pg77(target_database=args.target_database, staging_data_dir=args.staging_data_directory,
                          pg75_verify_report=args.pg75_verify_report, pg76_verify_report=args.pg76_verify_report,
                          report_path=args.report)
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if result["status"] == "passed" else 2
    except Exception as exc:
        report = {"report_version": 1, "phase": PHASE, "mode": "runtime_acceptance", "generated_at": utc_now(),
                  "status": "blocked", "issues": [{"code": "pg77_runtime_failed", "severity": "error", "message": str(exc)}],
                  "writes_performed": False, "sqlite_source_modified": False, "production_cutover_authorized": False,
                  "target": {"database": args.target_database}}
        try:
            write_json(args.report, report)
            print(json.dumps(report, indent=2))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(report))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
