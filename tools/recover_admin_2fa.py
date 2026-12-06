"""Offline recovery helper for a global administrator who lost all TOTP factors.

Run only on the XACIONA host while the application server is stopped:
    python tools/recover_admin_2fa.py --username <username>

This utility does not create a login session or disable the mandatory admin
2FA policy. It clears the affected administrator's TOTP material and forces
that account through the normal enrollment-only flow on the next password login.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

# When executed as ``python tools/recover_admin_2fa.py``, Python places the
# tools directory (not the project root) on sys.path. Add the project root so
# the helper can import XACIONA's application package from any working dir.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import DB_PATH
from app.db import db, init_db
from app.audit import initialize_audit_key, initialize_audit_chain, write_event


def confirmation_phrase(username: str) -> str:
    return f"RESET ADMIN 2FA FOR @{username}"


def reset_admin_2fa(username: str, confirmation: str) -> str:
    """Reset a single existing global admin's 2FA using an exact confirmation.

    This function intentionally requires a pre-existing database. It does not
    initialize a fresh database or provide any network/API recovery path.
    """
    if not DB_PATH.is_file():
        raise FileNotFoundError(f"XACIONA database was not found at: {DB_PATH}")
    if not isinstance(username, str) or not username.strip():
        raise ValueError("A username is required")

    # Ensure tables exist for installations that were upgraded but have not
    # yet opened the app since the Layer 4 migration. This is additive only.
    init_db()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        initialize_audit_key(conn)
        initialize_audit_chain(conn)
        target = conn.execute(
            "SELECT id, username, is_admin FROM users WHERE username=? COLLATE NOCASE",
            (username.strip(),),
        ).fetchone()
        if target is None:
            raise LookupError("No account with that username exists")
        if not bool(target["is_admin"]):
            raise PermissionError("The selected account is not a global server administrator")

        expected = confirmation_phrase(username.strip())
        if confirmation != expected:
            raise ValueError(f'Confirmation did not match. Required phrase: {expected}')

        user_id = int(target["id"])
        timestamp = int(__import__("time").time())
        conn.execute(
            "UPDATE users SET totp_enabled=0, totp_secret_enc=NULL, "
            "totp_pending_secret_enc=NULL, totp_last_counter=-1 WHERE id=?",
            (user_id,),
        )
        # Revoke every credential or outstanding privilege artifact, while
        # keeping the account, global-admin role, messages, groups and files.
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM login_challenges WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM totp_recovery_codes WHERE user_id=?", (user_id,))
        write_event(
            conn, event_type="admin_2fa_offline_recovery", result="success",
            target_user_id=user_id, action_scope="admin.2fa.offline_recovery",
            resource_type="user", resource_id=user_id,
            metadata={"method": "local_cli", "forced_reenrollment": True},
            source_hint="local/unknown", severity="high", timestamp=timestamp,
        )
    return target["username"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reset a global administrator's 2FA enrollment state after offline identity verification."
    )
    parser.add_argument("--username", required=True, help="Exact XACIONA username of the global administrator")
    args = parser.parse_args(argv)

    if not sys.stdin.isatty():
        parser.error("This recovery command must be run interactively in a local terminal.")

    print("XACIONA offline administrator 2FA recovery")
    print("Stop the XACIONA server before continuing.")
    print("Back up the database and keep data/totp.key, data/rate_limit.key, and data/audit.key safe.")
    print("This operation revokes every session and requires the administrator to enroll again.")
    expected = confirmation_phrase(args.username.strip())
    print()
    entered = input(f"Type exactly: {expected}\n> ")
    try:
        username = reset_admin_2fa(args.username, entered)
    except (FileNotFoundError, LookupError, PermissionError, ValueError, sqlite3.Error) as exc:
        print(f"Recovery not completed: {exc}", file=sys.stderr)
        return 1

    print(f"2FA recovery state reset for @{username}.")
    print("The account remains a global administrator but is restricted to mandatory 2FA enrollment after its next password login.")
    print("No password, authenticator secret, recovery code, or session token was created or displayed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
