"""Seed only a newly created WP-5 synthetic SQLite workspace."""
from __future__ import annotations

import argparse
import base64
import os
import secrets
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def seed(directory: Path) -> dict:
    directory = directory.resolve(strict=True)
    if not directory.is_relative_to(ROOT / "artifacts") or not any(
        part.startswith("pg10-wp5-") for part in directory.parts
    ):
        raise ValueError("Synthetic fixture must be inside a WP-5 artifact directory")
    database = directory / "officechat.db"
    if not database.is_file() or any((directory / name).exists() for name in ("audit.key", "rate_limit.key", "totp.key")):
        raise ValueError("Expected a fresh synthetic source")
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as probe:
        if probe.execute("SELECT COUNT(*) FROM users WHERE username LIKE 'synthetic_%'").fetchone()[0] != 3:
            raise ValueError("Unexpected synthetic users")
        if probe.execute("SELECT COUNT(*) FROM users").fetchone()[0] != 3:
            raise ValueError("Unexpected source users")
    if os.environ.get("XACIONA_DB_BACKEND") != "sqlite" or Path(os.environ["XACIONACHAT_DATA"]).resolve() != directory:
        raise ValueError("Synthetic SQLite configuration required")
    from app import main as core
    from app import audit, rate_limit, security_factors
    from app.db import db
    from starlette.requests import Request
    from starlette.responses import Response

    request = Request({"type": "http", "method": "POST", "scheme": "https", "path": "/synthetic",
                       "query_string": b"", "headers": [], "client": ("127.0.0.1", 12345),
                       "server": ("localhost", 443)})
    now = int(time.time())
    active, pending = (base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=") for _ in range(2))
    cipher = security_factors._totp_fernet()
    with db() as conn:
        audit.initialize_audit_key(conn)
        audit.initialize_audit_chain(conn)
        conn.execute("UPDATE users SET totp_enabled=1,totp_secret_enc=?,totp_last_counter=? WHERE id=2",
                     (cipher.encrypt(active.encode("ascii")), now // 30 - 1))
        conn.execute("UPDATE users SET totp_pending_secret_enc=? WHERE id=3", (cipher.encrypt(pending.encode("ascii")),))
        codes = security_factors._generate_recovery_codes(conn, 2, count=3)
        if not security_factors._consume_recovery_code(conn, 2, codes[0]):
            raise RuntimeError("Synthetic recovery-code consumption failed")
        security_factors._start_session(conn, 2, request, Response())
        session_id = conn.execute("SELECT session_id FROM sessions WHERE user_id=2").fetchone()["session_id"]
        for issued, expires, consumed in ((now - 360, now - 60, None), (now - 600, now - 300, None),
                                           (now - 120, now + 180, now - 60)):
            token = secrets.token_urlsafe(32)
            conn.execute("INSERT INTO security_verification_grants "
                         "(token_hash,user_id,session_id,action_scope,issued_at,expires_at,consumed_at) "
                         "VALUES (?,2,?,'account.profile.update',?,?,?)",
                         (core.hash_token(token), session_id, issued, expires, consumed))
        # Exercise the application's signed retention checkpoint and its
        # predecessor using only an expired, newly generated synthetic event.
        audit.write_event(conn, event_type="login_success", result="success", actor_user_id=2,
                          severity="informational", timestamp=now - audit.AUDIT_RETENTION_SECONDS - 3600)
        if audit.archive_expired_events(conn, timestamp=now) != 1:
            raise RuntimeError("Synthetic checkpoint creation failed")
        for event_type, result, severity, actor, target in (
            ("login_success", "success", "informational", 2, None),
            ("access_denied", "denied", "high", 3, 2),
            ("account_protection", "failure", "critical", 1, 3),
            ("step_up_grant_issued", "success", "low", 2, 2),
        ):
            audit.write_event(conn, event_type=event_type, result=result, severity=severity,
                              actor_user_id=actor, target_user_id=target, action_scope="synthetic.security",
                              metadata={"fixture": True}, correlation_id=secrets.token_hex(12),
                              session_token=secrets.token_urlsafe(24), resource_type="user", resource_id=target)
        alert = conn.execute("SELECT id FROM security_audit_alerts ORDER BY id LIMIT 1").fetchone()
        conn.execute("UPDATE security_audit_alerts SET status='acknowledged',acknowledged_at=?,"
                     "acknowledged_by_user_id=1 WHERE id=?", (now, alert["id"]))
        if audit.verify_chain(conn)["status"] != "verified":
            raise RuntimeError("Synthetic audit verification failed")
    rate_limit.initialize_key()
    rate_limit.consume_request_budget("fixture_budget", "synthetic-one", 4, 60, timestamp=now)
    rate_limit.consume_request_budget("fixture_budget", "synthetic-two", 8, 60, timestamp=now)
    rate_limit.record_failures([("fixture_failure", "synthetic-three", 2, 60)], timestamp=now)
    rate_limit.record_failures([("fixture_failure", "synthetic-three", 2, 60)], timestamp=now)
    # On this fresh fixture there are no expired records. The application
    # records its normal cleanup watermark without removing any rows.
    if rate_limit.cleanup_rate_limit_data(timestamp=now) != (0, 0):
        raise RuntimeError("Unexpected expired synthetic records")
    return {"status": "passed", "audit_verified": True, "synthetic_keys_generated": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        seed(args.directory)
    except Exception as exc:
        print("Synthetic fixture failed:", type(exc).__name__)
        raise SystemExit(1)
