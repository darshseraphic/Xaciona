"""Live PostgreSQL acceptance harness for PG-3.9.8, PG-3.9.9 and PG-3.9.10.

Backend-only. Uses the isolated xaciona_pg39_test DB and xaciona_app role.
Creates disposable test users and a private DM, then removes only those fixtures.
If the administrator recovery-code DPAPI backup is missing, the harness uses
fresh password+TOTP step-up to regenerate the *unbacked* codes and hands them
through a short-lived file to the PowerShell wrapper for CurrentUser DPAPI
protection. It never prints recovery-code values.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(os.environ.get("XACIONA_PG39_PROJECT_ROOT", "")).resolve()
if not PROJECT_ROOT.is_dir():
    raise SystemExit("XACIONA_PG39_PROJECT_ROOT must point to the XACIONA project root")
sys.path.insert(0, str(PROJECT_ROOT))

from app import main as core  # noqa: E402
from app.database.config import load_database_settings  # noqa: E402
from app.audit import verify_chain  # noqa: E402
from tests.helpers import TestClient  # noqa: E402

EXPECTED_DATABASE = "xaciona_pg39_test"
EXPECTED_ROLE = "xaciona_app"
TEST_DATA_DIR = Path(os.environ.get("XACIONACHAT_DATA", "")).resolve()
ADMIN_USERNAME = os.environ.get("XACIONA_PG39_ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.environ.get("XACIONA_PG39_ADMIN_PASSWORD", "")
REPORT_PATH = Path(os.environ["XACIONA_PG39_REPORT"]).resolve()
RECOVERY_EXPORT = Path(os.environ["XACIONA_PG39_RECOVERY_EXPORT"]).resolve()
ADMIN_RECOVERY_BACKUP_PRESENT = os.environ.get("XACIONA_PG39_RECOVERY_BACKUP_PRESENT", "0") == "1"

RUN_ID = uuid.uuid4().hex[:10]
TEST_PASSWORDS = {
    key: uuid.uuid4().hex + "-P9!"
    for key in ("security", "uploader", "peer", "outsider", "concurrent")
}
TEST_USERS: dict[str, dict[str, Any]] = {}
TEST_CLIENTS: list[TestClient] = []
TEST_DM_ID: int | None = None
TEST_UPLOAD_IDS: set[str] = set()
TEST_FILE_IDS: set[str] = set()
TEST_APPROVAL_IDS: set[str] = set()
SECURITY_RECOVERY_CODES: list[str] = []
CLEANUP_DONE = False

RESULTS: dict[str, Any] = {
    "run_id": RUN_ID,
    "database": EXPECTED_DATABASE,
    "runtime_role": EXPECTED_ROLE,
    "stages": {
        "PG-3.9.8": {"status": "not_run", "checks": []},
        "PG-3.9.9": {"status": "not_run", "checks": []},
        "PG-3.9.10": {"status": "not_run", "checks": []},
    },
    "cleanup": {"status": "not_run"},
}


def emit(message: str) -> None:
    print(message, flush=True)


def require(condition: Any, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def passed(stage: str, check: str, detail: str | None = None) -> None:
    item: dict[str, Any] = {"name": check, "status": "passed"}
    if detail:
        item["detail"] = detail
    RESULTS["stages"][stage]["checks"].append(item)
    emit("   PASS: " + check + (f" — {detail}" if detail else ""))


def stage_start(stage: str, title: str) -> None:
    RESULTS["stages"][stage]["status"] = "running"
    emit(f"\n=== {stage}: {title} ===")


def stage_done(stage: str) -> None:
    RESULTS["stages"][stage]["status"] = "passed"
    emit(f"=== {stage}: PASSED ===")


def db_user(user_id: int):
    with core.db() as conn:
        return conn.execute(
            "SELECT id,username,is_admin,is_active,totp_enabled,totp_secret_enc,totp_last_counter "
            "FROM users WHERE id=?", (user_id,),
        ).fetchone()


def next_totp_code(user_id: int, timeout_seconds: int = 75) -> str:
    """Return a TOTP code whose counter is newer than the DB replay counter."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        row = db_user(user_id)
        require(row is not None and bool(row["totp_enabled"]) and row["totp_secret_enc"],
                "TOTP is not available for the requested test account")
        secret = core._totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
        current = core.now() // 30
        last = int(row["totp_last_counter"] if row["totp_last_counter"] is not None else -1)
        for counter in (current, current + 1, current - 1):
            if counter >= 0 and counter > last and counter <= current + 1:
                return core._totp_code(secret, counter)
        time.sleep(0.35)
    raise TimeoutError("Could not obtain a fresh TOTP counter before timeout")


def code_for_secret(secret: str, last_counter: int = -1) -> str:
    current = core.now() // 30
    for counter in (current, current + 1, current - 1):
        if counter >= 0 and counter > last_counter and counter <= current + 1:
            return core._totp_code(secret, counter)
    raise RuntimeError("No fresh TOTP counter is available")


def register_client(client: TestClient) -> TestClient:
    TEST_CLIENTS.append(client)
    return client


def login_admin(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
    require(response.status_code == 200,
            f"Administrator password login failed: HTTP {response.status_code}")
    payload = response.json()
    if payload.get("requires_2fa"):
        with core.db() as conn:
            row = conn.execute("SELECT id FROM users WHERE lower(username)=lower(?)", (ADMIN_USERNAME,)).fetchone()
        require(row is not None, "Configured administrator account was not found")
        verified = client.post("/api/login/2fa", json={"code": next_totp_code(int(row["id"]))})
        require(verified.status_code == 200,
                f"Administrator TOTP login failed: HTTP {verified.status_code}")
        payload = verified.json()
    require(client.cookies.get(core.COOKIE), "Administrator login did not establish a session")
    me = client.get("/api/me")
    require(me.status_code == 200 and me.json().get("is_admin") is True,
            "The protected account is not the expected administrator")
    return me.json()


def issue_admin_grant(client: TestClient, admin_id: int, scope: str) -> str:
    response = client.post("/api/me/security/verify", json={
        "password": ADMIN_PASSWORD,
        "code": next_totp_code(admin_id),
        "action_scope": scope,
    })
    require(response.status_code == 200,
            f"Administrator step-up verification failed for {scope}: HTTP {response.status_code} {response.text[:200]}")
    token = response.json().get("grant")
    require(bool(token), "Administrator step-up endpoint returned no grant")
    return str(token)


def create_test_users() -> None:
    from app.chat_services import create_user
    with core.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for label in ("security", "uploader", "peer", "outsider", "concurrent"):
            username = f"pg39_{label}_{RUN_ID}"
            uid = create_user(conn, username, TEST_PASSWORDS[label], f"PG39 {label.title()} {RUN_ID}", is_admin=False)
            TEST_USERS[label] = {"id": int(uid), "username": username}
    emit("Disposable backend test accounts created.")


def login_user(label: str, client: TestClient | None = None) -> TestClient:
    identity = TEST_USERS[label]
    client = register_client(client or TestClient(core.app))
    response = client.post("/api/login", json={"username": identity["username"], "password": TEST_PASSWORDS[label]})
    require(response.status_code == 200, f"Test account {label} password login failed: HTTP {response.status_code}")
    if response.json().get("requires_2fa"):
        verified = client.post("/api/login/2fa", json={"code": next_totp_code(int(identity["id"]))})
        require(verified.status_code == 200,
                f"Test account {label} TOTP login failed: HTTP {verified.status_code}")
    require(client.cookies.get(core.COOKIE), f"Test account {label} has no authenticated session")
    me = client.get("/api/me")
    require(me.status_code == 200 and int(me.json()["id"]) == int(identity["id"]),
            f"Test account {label} authenticated as an unexpected identity")
    return client


def enroll_test_totp(client: TestClient, user_id: int) -> list[str]:
    setup = client.post("/api/me/totp/setup", json={"password": TEST_PASSWORDS["security"]})
    require(setup.status_code == 200, f"Disposable TOTP setup failed: HTTP {setup.status_code} {setup.text[:200]}")
    secret = str(setup.json()["secret"])
    # Invalid format must be rejected without enabling the pending seed.
    invalid = client.post("/api/me/totp/enable", json={"code": "12"})
    require(invalid.status_code == 422, "TOTP enable accepted a malformed authenticator code")
    enabled = client.post("/api/me/totp/enable", json={"code": code_for_secret(secret)})
    require(enabled.status_code == 200, f"Disposable TOTP enable failed: HTTP {enabled.status_code} {enabled.text[:200]}")
    codes = enabled.json().get("recovery_codes")
    require(isinstance(codes, list) and len(codes) == 12 and len(set(codes)) == 12,
            "TOTP enrollment did not produce twelve unique recovery codes")
    return [str(code) for code in codes]


def ensure_admin_recovery_backup(admin_client: TestClient, admin_id: int) -> None:
    status = admin_client.get("/api/me/security/status")
    require(status.status_code == 200, "Administrator security status endpoint failed")
    body = status.json()
    require(body.get("two_factor_enabled") is True and body.get("administrator_required") is True
            and body.get("enrollment_required") is False,
            "Existing administrator TOTP enrollment is not healthy")
    passed("PG-3.9.8", "Existing administrator mandatory TOTP enrollment is healthy",
           f"{body.get('recovery_codes_remaining')} unused recovery-code hashes currently stored")

    if ADMIN_RECOVERY_BACKUP_PRESENT:
        RESULTS["stages"]["PG-3.9.8"]["recovery_code_dpapi_backup"] = "verified_existing_current_user_dpapi"
        passed("PG-3.9.8", "Existing administrator recovery-code DPAPI backup verified; no rotation performed")
        return

    RESULTS["stages"]["PG-3.9.8"]["recovery_code_dpapi_backup"] = "pending_powerShell_dpapi_protection"

    # The earlier setup generated hashes but the first wrapper failed to back
    # up the one-time plaintext. Regenerate once under password+fresh-TOTP
    # verification, then transfer only through a short-lived protected handoff.
    grant = issue_admin_grant(admin_client, admin_id, "account.totp.recovery.regenerate")
    regenerated = admin_client.post(
        "/api/me/totp/recovery-codes/regenerate",
        headers={"X-Xaciona-Step-Up": grant},
    )
    require(regenerated.status_code == 200,
            f"Administrator recovery-code regeneration failed: HTTP {regenerated.status_code} {regenerated.text[:200]}")
    codes = regenerated.json().get("recovery_codes")
    require(isinstance(codes, list) and len(codes) == 12 and len(set(codes)) == 12,
            "Administrator recovery-code regeneration did not return twelve unique codes")
    for code in codes:
        normalized = str(code).replace("-", "")
        require(len(normalized) == 32 and all(ch in "0123456789ABCDEF" for ch in normalized),
                "Administrator recovery-code format was unexpected")
    RECOVERY_EXPORT.parent.mkdir(parents=True, exist_ok=True)
    RECOVERY_EXPORT.write_text("\n".join(str(code) for code in codes) + "\n", encoding="ascii")
    remaining = admin_client.get("/api/me/security/status").json().get("recovery_codes_remaining")
    require(int(remaining) == 12, "Administrator recovery-code regeneration did not persist all twelve hashes")
    RESULTS["stages"]["PG-3.9.8"]["recovery_code_export_created"] = True
    passed("PG-3.9.8", "Unbacked administrator recovery codes regenerated for protected backup",
           "12 one-time values handed to the PowerShell wrapper; DPAPI protection is pending; values withheld")


def stage_398(admin_client: TestClient, admin_id: int) -> None:
    stage = "PG-3.9.8"
    stage_start(stage, "Security — TOTP, recovery codes, verification grants and security events")
    ensure_admin_recovery_backup(admin_client, admin_id)

    security_client = login_user("security")
    user_id = int(TEST_USERS["security"]["id"])
    global SECURITY_RECOVERY_CODES
    SECURITY_RECOVERY_CODES = enroll_test_totp(security_client, user_id)
    security_status = security_client.get("/api/me/security/status")
    require(security_status.status_code == 200 and security_status.json().get("two_factor_enabled") is True
            and security_status.json().get("recovery_codes_remaining") == 12,
            "Disposable account TOTP enrollment/security status did not persist")
    passed(stage, "Disposable-account TOTP enrollment and twelve recovery-code hashes persist")

    # Wrong password and invalid TOTP must not issue a grant.
    bad_password = security_client.post("/api/me/security/verify", json={
        "password": "definitely-wrong-password", "action_scope": "account.sessions.revoke_others",
        "code": next_totp_code(user_id),
    })
    require(bad_password.status_code == 403, "Step-up verification accepted an incorrect password")
    bad_code = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"], "action_scope": "account.sessions.revoke_others",
        "code": "ABC123",
    })
    require(bad_code.status_code == 403, "Step-up verification accepted an invalid TOTP value")
    invalid_scope = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"], "action_scope": "not.a.real.scope",
    })
    require(invalid_scope.status_code == 400, "Step-up endpoint accepted an unsupported action scope")
    passed(stage, "Incorrect password, invalid TOTP and unsupported action scopes are rejected")

    # Issue a grant in one session, prove it cannot be transferred to another
    # session of the same account, then consume it exactly once in its owner session.
    security_second = login_user("security")
    fresh_code = next_totp_code(user_id)
    issued = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"],
        "code": fresh_code,
        "action_scope": "account.sessions.revoke_others",
    })
    require(issued.status_code == 200, f"Valid TOTP step-up grant was not issued: HTTP {issued.status_code}")
    grant = str(issued.json()["grant"])
    foreign_use = security_second.post("/api/me/sessions/revoke-others", headers={"X-Xaciona-Step-Up": grant})
    require(foreign_use.status_code == 403, "A step-up grant was accepted from another session")
    consumed = security_client.post("/api/me/sessions/revoke-others", headers={"X-Xaciona-Step-Up": grant})
    require(consumed.status_code == 200, f"Correct session could not consume its grant: HTTP {consumed.status_code}")
    replay_grant = security_client.post("/api/me/sessions/revoke-others", headers={"X-Xaciona-Step-Up": grant})
    require(replay_grant.status_code == 403, "A one-use step-up grant was accepted more than once")
    replay_code = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"], "code": fresh_code,
        "action_scope": "account.sessions.revoke_others",
    })
    require(replay_code.status_code == 403, "A consumed TOTP counter was accepted again")
    passed(stage, "Step-up grants are session-bound, action-bound and one-use; TOTP replay is rejected")

    # The disposable account's recovery code is consumed as a step-up factor
    # exactly once; the administrator recovery-code backup is not used here.
    recovery = SECURITY_RECOVERY_CODES[0]
    recovery_grant = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"], "recovery_code": recovery,
        "action_scope": "account.sessions.revoke_others",
    })
    require(recovery_grant.status_code == 200,
            f"Unused recovery code did not issue an eligible step-up grant: HTTP {recovery_grant.status_code}")
    replay_recovery = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"], "recovery_code": recovery,
        "action_scope": "account.sessions.revoke_others",
    })
    require(replay_recovery.status_code == 403, "A consumed recovery code was accepted a second time")
    status_after_recovery = security_client.get("/api/me/security/status").json()
    require(int(status_after_recovery["recovery_codes_remaining"]) == 11,
            "Recovery-code consumption count did not decrement exactly once")
    passed(stage, "Recovery codes are hashed, one-use and replay-protected")

    # Expire a real grant in the isolated database and ensure the action endpoint rejects it.
    expiry_code = next_totp_code(user_id)
    expiry_issue = security_client.post("/api/me/security/verify", json={
        "password": TEST_PASSWORDS["security"], "code": expiry_code,
        "action_scope": "account.sessions.revoke_others",
    })
    require(expiry_issue.status_code == 200, "Could not issue a grant for expiration test")
    expiry_token = str(expiry_issue.json()["grant"])
    with core.db() as conn:
        changed = conn.execute(
            "UPDATE security_verification_grants SET expires_at=? WHERE token_hash=?",
            (core.now() - 1, core.hash_token(expiry_token)),
        )
        require(changed.rowcount == 1, "Could not mark the disposable verification grant expired")
    expired_use = security_client.post("/api/me/sessions/revoke-others",
                                       headers={"X-Xaciona-Step-Up": expiry_token})
    require(expired_use.status_code == 403, "An expired step-up grant authorized a sensitive action")
    passed(stage, "Expired verification grants cannot authorize sensitive actions")

    # Admins are never allowed to disable mandatory TOTP.
    disable_admin = admin_client.post("/api/me/totp/disable",
                                      headers={"X-Xaciona-Step-Up": "pg39-test-no-grant"})
    require(disable_admin.status_code == 403,
            "Global administrator was allowed to disable mandatory TOTP")
    passed(stage, "Mandatory administrator TOTP cannot be disabled")

    with core.db() as conn:
        rows = conn.execute(
            "SELECT COUNT(*) FROM security_audit_events WHERE actor_user_id=? "
            "AND event_type IN ('totp_enrollment_started','totp_enrollment_completed',"
            "'step_up_grant_issued','step_up_grant_consumed','step_up_grant_rejected',"
            "'recovery_codes_regenerated','totp_disable_attempt')",
            (user_id,),
        ).fetchone()[0]
        audit = verify_chain(conn)
    require(int(rows) >= 5, "Expected security-factor and verification-grant events were not persisted")
    require(audit.get("status") == "verified", f"Security-stage audit chain failed: {audit.get('reason')}")
    passed(stage, "Security events persist and the tamper-evident audit chain verifies",
           f"{int(rows)} relevant security events; {audit.get('checked_events', 0)} chain events checked")
    stage_done(stage)


def create_dm(uploader: TestClient, peer_id: int) -> int:
    global TEST_DM_ID
    response = uploader.post("/api/dm", json={"user_id": peer_id})
    require(response.status_code == 200, f"Private test DM creation failed: HTTP {response.status_code} {response.text[:160]}")
    gid = int(response.json()["id"])
    # Register immediately so cleanup can remove it even if the subsequent
    # membership invariant check fails.
    TEST_DM_ID = gid
    with core.db() as conn:
        members = {int(r[0]) for r in conn.execute("SELECT user_id FROM members WHERE group_id=?", (gid,)).fetchall()}
    expected = {int(TEST_USERS["uploader"]["id"]), int(TEST_USERS["peer"]["id"])}
    require(members == expected, "Test DM has an unexpected membership set")
    return gid


def start_upload(client: TestClient, group_id: int, name: str, payload: bytes,
                 approval_id: str | None = None) -> str:
    body: dict[str, Any] = {"group_id": group_id, "name": name, "size": len(payload)}
    if approval_id:
        body["approval_request_id"] = approval_id
    response = client.post("/api/uploads", json=body)
    require(response.status_code == 200,
            f"Upload reservation for {name!r} failed: HTTP {response.status_code} {response.text[:200]}")
    upload_id = str(response.json()["id"])
    TEST_UPLOAD_IDS.add(upload_id)
    return upload_id


def transfer_and_complete(client: TestClient, upload_id: str, payload: bytes) -> None:
    sent = client.put(f"/api/uploads/{upload_id}?offset=0", content=payload)
    require(sent.status_code == 200 and int(sent.json().get("received", -1)) == len(payload),
            f"Upload chunk transfer failed: HTTP {sent.status_code} {sent.text[:160]}")
    complete = client.post(f"/api/uploads/{upload_id}/complete")
    require(complete.status_code == 200,
            f"Upload finalization failed: HTTP {complete.status_code} {complete.text[:200]}")
    with core.db() as conn:
        row = conn.execute("SELECT id FROM files WHERE id=?", (upload_id,)).fetchone()
    require(row is not None, "Finalized upload did not persist a files record")
    TEST_FILE_IDS.add(upload_id)
    TEST_UPLOAD_IDS.discard(upload_id)


def stage_399(admin_client: TestClient, admin_id: int, uploader: TestClient,
              peer: TestClient, outsider: TestClient, group_id: int) -> None:
    stage = "PG-3.9.9"
    stage_start(stage, "File operations — metadata, approvals, transfers and access")
    payload = b"XACIONA PG39 attachment acceptance payload\x00\x01"
    preflight = uploader.post("/api/uploads/preflight", json={
        "group_id": group_id, "name": f"..\\PG39-{RUN_ID}.pdf", "size": len(payload),
        "declared_mime": "application/pdf",
    })
    require(preflight.status_code == 200 and preflight.json().get("decision") == "allowed",
            "Allowlisted PDF preflight was not accepted")
    upload_id = start_upload(uploader, group_id, f"..\\PG39-{RUN_ID}.pdf", payload)

    owner_status = uploader.get(f"/api/uploads/{upload_id}")
    require(owner_status.status_code == 200 and owner_status.json().get("received") == 0,
            "Upload status did not return the initial persisted offset")
    require(peer.get(f"/api/uploads/{upload_id}").status_code == 404,
            "A non-owner could inspect another user's active upload")
    require(peer.put(f"/api/uploads/{upload_id}?offset=0", content=payload).status_code == 404,
            "A non-owner could write another user's upload chunk")
    wrong_offset = uploader.put(f"/api/uploads/{upload_id}?offset=1", content=payload)
    require(wrong_offset.status_code == 409 and int(wrong_offset.json().get("received", -1)) == 0,
            "Out-of-order upload chunk was not rejected")
    incomplete = uploader.post(f"/api/uploads/{upload_id}/complete")
    require(incomplete.status_code == 409, "Incomplete upload was finalized")
    transfer_and_complete(uploader, upload_id, payload)
    with core.db() as conn:
        file_row = conn.execute("SELECT name,size,mime,group_id,uploader_id FROM files WHERE id=?", (upload_id,)).fetchone()
        message = conn.execute("SELECT id FROM messages WHERE file_id=?", (upload_id,)).fetchone()
    require(file_row is not None and file_row["name"] == f"PG39-{RUN_ID}.pdf"
            and int(file_row["size"]) == len(payload) and int(file_row["group_id"]) == group_id
            and int(file_row["uploader_id"]) == int(TEST_USERS["uploader"]["id"]),
            "File metadata was not stored with the sanitized name and correct ownership")
    require(message is not None, "Finalized attachment did not create its associated conversation message")
    require((core.FILES_DIR / upload_id).is_file(), "Finalized attachment blob is missing from storage")
    for client, role in ((uploader, "uploader"), (peer, "peer")):
        downloaded = client.get(f"/api/files/{upload_id}")
        require(downloaded.status_code == 200 and downloaded.content == payload,
                f"Authorized {role} could not download the exact attachment bytes")
    denied = outsider.get(f"/api/files/{upload_id}")
    require(denied.status_code == 404, "A non-member could discover or download a private-group attachment")
    passed(stage, "Upload reservation, ownership, offset checks, finalization, metadata and private file access")

    cancel_payload = b"cancel-me"
    cancel_id = start_upload(uploader, group_id, f"cancel-{RUN_ID}.pdf", cancel_payload)
    cancel_path = core.TMP_DIR / cancel_id
    require(cancel_path.is_file(), "Upload temporary blob was not created")
    cancelled = uploader.delete(f"/api/uploads/{cancel_id}")
    require(cancelled.status_code == 200, "Upload cancellation failed")
    TEST_UPLOAD_IDS.discard(cancel_id)
    with core.db() as conn:
        absent = conn.execute("SELECT 1 FROM uploads WHERE id=?", (cancel_id,)).fetchone()
    require(absent is None and not cancel_path.exists(), "Cancelled upload row or temporary blob remains")
    passed(stage, "Upload cancellation removes its database reservation and temporary blob")

    # Restricted extension approval remains metadata-only until the separate
    # global administrator grants approval after fresh password+TOTP step-up.
    restricted_name = f"PG39-{RUN_ID}-inert.exe"
    restricted_payload = b"XACIONA inert approval fixture; never execute"
    approval_response = uploader.post("/api/uploads/preflight", json={
        "group_id": group_id, "name": restricted_name, "size": len(restricted_payload),
        "declared_mime": "application/x-msdownload",
    })
    require(approval_response.status_code == 200 and approval_response.json().get("decision") == "approval_required",
            "Restricted file preflight did not require approval")
    approval_id = str(approval_response.json()["request_id"])
    TEST_APPROVAL_IDS.add(approval_id)
    with core.db() as conn:
        approval_row = conn.execute("SELECT status,name,size FROM file_upload_approval_requests WHERE id=?", (approval_id,)).fetchone()
        reserved = conn.execute("SELECT COUNT(*) FROM uploads WHERE user_id=? AND name=?",
                                (TEST_USERS["uploader"]["id"], restricted_name)).fetchone()[0]
    require(approval_row is not None and approval_row["status"] == "pending"
            and approval_row["name"] == restricted_name and int(approval_row["size"]) == len(restricted_payload)
            and int(reserved) == 0,
            "Restricted preflight stored more than metadata or unexpectedly reserved upload bytes")
    require(uploader.post("/api/uploads", json={
        "group_id": group_id, "name": restricted_name, "size": len(restricted_payload),
    }).status_code == 428, "Restricted upload bypassed its required approval")
    require(uploader.get("/api/admin/file-approvals").status_code == 403,
            "Non-administrator could inspect the global file-approval queue")
    queue = admin_client.get("/api/admin/file-approvals")
    require(queue.status_code == 200 and any(item.get("id") == approval_id for item in queue.json()),
            "Administrator approval queue did not show the test request")
    grant = issue_admin_grant(admin_client, admin_id, f"admin.file_upload_approval:{approval_id}")
    decision = admin_client.post(f"/api/admin/file-approvals/{approval_id}/decision",
                                 json={"decision": "approve", "note": "PG-3.9.9 acceptance"},
                                 headers={"X-Xaciona-Step-Up": grant})
    require(decision.status_code == 200, f"Administrator could not approve restricted test metadata: HTTP {decision.status_code}")
    require(uploader.get(f"/api/uploads/preflight/{approval_id}").json().get("status") == "approved",
            "Approved file request status did not persist")
    mismatch = uploader.post("/api/uploads", json={
        "group_id": group_id, "name": restricted_name, "size": len(restricted_payload) + 1,
        "approval_request_id": approval_id,
    })
    require(mismatch.status_code == 403, "Approval was accepted for a mismatched file size")
    restricted_upload_id = start_upload(uploader, group_id, restricted_name, restricted_payload, approval_id)
    with core.db() as conn:
        consumed = conn.execute("SELECT status,consumed_at,upload_id FROM file_upload_approval_requests WHERE id=?",
                                (approval_id,)).fetchone()
    require(consumed is not None and consumed["status"] == "consumed" and consumed["consumed_at"] is not None
            and consumed["upload_id"] == restricted_upload_id,
            "Approval was not atomically consumed by the matching upload reservation")
    replay = uploader.post("/api/uploads", json={
        "group_id": group_id, "name": restricted_name, "size": len(restricted_payload),
        "approval_request_id": approval_id,
    })
    require(replay.status_code == 403, "A consumed approval was reused")
    transfer_and_complete(uploader, restricted_upload_id, restricted_payload)
    require(peer.get(f"/api/files/{restricted_upload_id}").content == restricted_payload,
            "DM recipient could not access the approved attachment")
    passed(stage, "Restricted upload approval is metadata-only, step-up protected, exact-match and single-use")

    rejected_name = f"PG39-{RUN_ID}-rejected.ps1"
    rejected_preflight = uploader.post("/api/uploads/preflight", json={
        "group_id": group_id, "name": rejected_name, "size": 12,
        "declared_mime": "text/plain",
    })
    require(rejected_preflight.status_code == 200 and rejected_preflight.json().get("decision") == "approval_required",
            "Rejected-file preflight did not require review")
    rejected_id = str(rejected_preflight.json()["request_id"])
    TEST_APPROVAL_IDS.add(rejected_id)
    reject_grant = issue_admin_grant(admin_client, admin_id, f"admin.file_upload_approval:{rejected_id}")
    rejected = admin_client.post(f"/api/admin/file-approvals/{rejected_id}/decision",
                                 json={"decision": "reject", "note": "PG-3.9.9 rejection test"},
                                 headers={"X-Xaciona-Step-Up": reject_grant})
    require(rejected.status_code == 200, "Administrator rejection decision failed")
    rejected_use = uploader.post("/api/uploads", json={
        "group_id": group_id, "name": rejected_name, "size": 12,
        "approval_request_id": rejected_id,
    })
    require(rejected_use.status_code == 403, "Rejected metadata approval was used to start an upload")
    passed(stage, "Rejected restricted-file requests cannot be used to reserve or transfer bytes")
    stage_done(stage)


def stage_3910(uploader: TestClient, concurrent_user: TestClient, group_id: int, general_group_id: int) -> None:
    stage = "PG-3.9.10"
    stage_start(stage, "Concurrency — transactions, race conditions and advisory locks")

    # Verify BEGIN IMMEDIATE maps to a transaction-scoped advisory lock and
    # serializes two distinct pooled connections.
    first_has_lock = threading.Event()
    release_first = threading.Event()
    second_started = threading.Event()
    second_acquired = threading.Event()
    lock_errors: list[str] = []

    def first_holder() -> None:
        try:
            with core.db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                first_has_lock.set()
                if not release_first.wait(8):
                    raise TimeoutError("Timed out waiting to release the first advisory-lock transaction")
                conn.execute("SELECT 1")
        except Exception as exc:  # surfaced in the controlling thread
            lock_errors.append(f"first: {type(exc).__name__}: {exc}")
            first_has_lock.set()

    def second_waiter() -> None:
        try:
            if not first_has_lock.wait(5):
                raise TimeoutError("First transaction never acquired the advisory lock")
            with core.db() as conn:
                # Signal only after the second connection is checked out and
                # immediately before it attempts the transaction-scoped lock.
                second_started.set()
                conn.execute("BEGIN IMMEDIATE")
                second_acquired.set()
                conn.execute("SELECT 1")
        except Exception as exc:
            lock_errors.append(f"second: {type(exc).__name__}: {exc}")
            second_acquired.set()

    t1 = threading.Thread(target=first_holder, name="pg39-lock-holder", daemon=True)
    t2 = threading.Thread(target=second_waiter, name="pg39-lock-waiter", daemon=True)
    t1.start()
    unexpectedly_unblocked = False
    try:
        require(first_has_lock.wait(5), "First transaction failed to acquire BEGIN IMMEDIATE advisory lock")
        t2.start()
        require(second_started.wait(3), "Second transaction did not start its lock attempt")
        unexpectedly_unblocked = second_acquired.wait(0.25)
    finally:
        # Always release the lock holder, including assertion and timeout paths.
        release_first.set()
        t1.join(8)
        if t2.ident is not None:
            t2.join(8)
    require(not t1.is_alive() and not t2.is_alive(), "Advisory-lock worker threads did not finish")
    require(not lock_errors, "; ".join(lock_errors))
    require(not unexpectedly_unblocked and second_acquired.is_set(),
            "BEGIN IMMEDIATE did not serialize competing PostgreSQL transactions")
    passed(stage, "BEGIN IMMEDIATE advisory lock serializes competing pooled transactions")

    # Concurrent replacement votes from multiple sessions of one user must
    # leave one final selected option for a single-choice poll.
    created_poll = uploader.post(f"/api/groups/{group_id}/polls", json={
        "question": f"PG39 {RUN_ID} concurrent vote", "options": ["A", "B", "C"],
        "allow_multiple": False, "anonymous_vote": False,
    })
    require(created_poll.status_code == 200, "Could not create poll for concurrency test")
    poll_id = int(created_poll.json()["poll_id"])
    with core.db() as conn:
        option_ids = [int(row[0]) for row in conn.execute(
            "SELECT id FROM poll_options WHERE poll_id=? ORDER BY position", (poll_id,)
        ).fetchall()]
    require(len(option_ids) == 3, "Concurrency poll did not persist three options")

    vote_clients = [login_user("uploader") for _ in range(4)]
    def cast_vote(item: tuple[int, TestClient]) -> tuple[int, str]:
        index, client = item
        response = client.post(f"/api/polls/{poll_id}/vote", json={"option_ids": [option_ids[index % len(option_ids)]]})
        return response.status_code, response.text[:160]

    with ThreadPoolExecutor(max_workers=4) as pool:
        vote_results = list(pool.map(cast_vote, enumerate(vote_clients)))
    require(all(status == 200 for status, _ in vote_results),
            f"Concurrent replacement vote request failed: {vote_results}")
    with core.db() as conn:
        final_votes = int(conn.execute(
            "SELECT COUNT(*) FROM poll_votes WHERE poll_id=? AND user_id=?",
            (poll_id, TEST_USERS["uploader"]["id"]),
        ).fetchone()[0])
    require(final_votes == 1, f"Concurrent single-choice vote replacement left {final_votes} vote rows")
    passed(stage, "Concurrent single-choice vote replacement is transactionally consistent",
           f"4 simultaneous sessions produced exactly {final_votes} final vote row")

    # The per-user active-upload cap must hold across multiple simultaneous
    # sessions. Use a fresh dedicated account here so earlier PG-3.9.9 upload
    # attempts cannot exhaust its independent persistent start-rate budget.
    cap = int(core.MAX_ACTIVE_UPLOADS_PER_USER)
    attempts = cap + 2
    reservation_clients = [concurrent_user] + [login_user("concurrent") for _ in range(attempts - 1)]
    with core.db() as conn:
        server_active = int(conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0])
        user_active = int(conn.execute("SELECT COUNT(*) FROM uploads WHERE user_id=?",
                                       (TEST_USERS["concurrent"]["id"],)).fetchone()[0])
    require(user_active == 0, "Dedicated concurrency account already has active uploads; refusing to mix fixtures")
    require(server_active + cap <= int(core.MAX_ACTIVE_UPLOADS_SERVER),
            "Existing active uploads leave insufficient server-wide capacity for the concurrency acceptance test")
    def reserve(item: tuple[int, TestClient]) -> tuple[int, str | None, str]:
        index, client = item
        response = client.post("/api/uploads", json={
            "group_id": general_group_id,
            "name": f"PG39-{RUN_ID}-race-{index}.pdf",
            "size": 1,
        })
        if response.status_code == 200:
            upload_id = str(response.json()["id"])
            TEST_UPLOAD_IDS.add(upload_id)
            return response.status_code, upload_id, response.text[:100]
        return response.status_code, None, response.text[:160]

    with ThreadPoolExecutor(max_workers=attempts) as pool:
        reserve_results = list(pool.map(reserve, enumerate(reservation_clients)))
    accepted = [item for item in reserve_results if item[0] == 200]
    rejected = [item for item in reserve_results if item[0] == 429]
    unexpected = [item for item in reserve_results if item[0] not in (200, 429)]
    require(not unexpected, f"Unexpected concurrent upload reservation responses: {unexpected}")
    require(len(accepted) == cap and len(rejected) == attempts - cap,
            f"Concurrent upload cap was not enforced: accepted={len(accepted)}, rejected={len(rejected)}, cap={cap}")
    with core.db() as conn:
        active = int(conn.execute("SELECT COUNT(*) FROM uploads WHERE user_id=?",
                                  (TEST_USERS["concurrent"]["id"],)).fetchone()[0])
    require(active == cap, f"Database contains {active} active uploads; expected cap {cap}")
    for client, item in zip(reservation_clients, reserve_results):
        if item[1]:
            response = client.delete(f"/api/uploads/{item[1]}")
            require(response.status_code == 200, "Could not cancel a concurrent reservation fixture")
            TEST_UPLOAD_IDS.discard(item[1])
    passed(stage, "Concurrent upload reservations enforce the per-user active-upload cap",
           f"{len(accepted)} accepted and {len(rejected)} rejected at cap {cap}")

    with core.db() as conn:
        audit = verify_chain(conn)
    require(audit.get("status") == "verified",
            f"Audit chain failed after concurrency tests: {audit.get('reason')}")
    passed(stage, "Audit-chain integrity remains valid after concurrent transaction tests",
           f"{audit.get('checked_events', 0)} events checked")
    stage_done(stage)


def cleanup_fixtures() -> None:
    global CLEANUP_DONE
    if CLEANUP_DONE:
        return
    ids = [int(item["id"]) for item in TEST_USERS.values()]
    upload_ids = set(TEST_UPLOAD_IDS)
    file_ids = set(TEST_FILE_IDS)
    approval_ids = set(TEST_APPROVAL_IDS)
    if not (ids or upload_ids or file_ids or approval_ids or TEST_DM_ID):
        RESULTS["cleanup"] = {"status": "passed", "verification": {"remaining_test_users": 0,
            "remaining_test_groups": 0, "remaining_test_uploads": 0, "remaining_test_files": 0}}
        CLEANUP_DONE = True
        return

    # Remove only per-run file blobs and upload temp files. All IDs originate
    # from this harness or the uniquely created test DM, never from a broad scan.
    with core.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if TEST_DM_ID is not None:
            dm = conn.execute("SELECT id,name,kind FROM groups WHERE id=?", (TEST_DM_ID,)).fetchone()
            if dm is not None:
                expected_name = f"dm:{min(TEST_USERS['uploader']['id'], TEST_USERS['peer']['id'])}:" \
                                f"{max(TEST_USERS['uploader']['id'], TEST_USERS['peer']['id'])}"
                require(dm["kind"] == "dm" and dm["name"] == expected_name,
                        "Test DM ID/name mismatch; refusing to delete an unexpected group")
                file_rows = conn.execute("SELECT id FROM files WHERE group_id=?", (TEST_DM_ID,)).fetchall()
                file_ids.update(str(row[0]) for row in file_rows)
                upload_rows = conn.execute("SELECT id FROM uploads WHERE group_id=?", (TEST_DM_ID,)).fetchall()
                upload_ids.update(str(row[0]) for row in upload_rows)
        # Concurrency upload-cap fixtures use the disposable concurrent user
        # in General (not the private DM). Recover any successful reservations
        # by both owner ID and this run's unique filename prefix, including a
        # request whose HTTP response was interrupted before the harness could
        # register its returned upload ID.
        if "concurrent" in TEST_USERS:
            concurrency_uploads = conn.execute(
                "SELECT id FROM uploads WHERE user_id=? AND name LIKE ?",
                (TEST_USERS["concurrent"]["id"], f"PG39-{RUN_ID}-race-%"),
            ).fetchall()
            upload_ids.update(str(row[0]) for row in concurrency_uploads)
        if "uploader" in TEST_USERS:
            run_approvals = conn.execute(
                "SELECT id FROM file_upload_approval_requests WHERE user_id=? AND name LIKE ?",
                (TEST_USERS["uploader"]["id"], f"PG39-{RUN_ID}-%"),
            ).fetchall()
            approval_ids.update(str(row[0]) for row in run_approvals)
        for approval_id in approval_ids:
            conn.execute("DELETE FROM file_upload_approval_requests WHERE id=?", (approval_id,))
        for upload_id in upload_ids:
            (core.TMP_DIR / upload_id).unlink(missing_ok=True)
            # A failed finalization can have moved the temporary blob before
            # the database transaction rolled back; both paths are run-owned.
            (core.FILES_DIR / upload_id).unlink(missing_ok=True)
            conn.execute("DELETE FROM uploads WHERE id=?", (upload_id,))
        for file_id in file_ids:
            (core.FILES_DIR / file_id).unlink(missing_ok=True)
        if TEST_DM_ID is not None:
            conn.execute("DELETE FROM groups WHERE id=?", (TEST_DM_ID,))
        if ids:
            marks = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM users WHERE id IN ({marks})", tuple(ids))

    with core.db() as conn:
        if ids:
            marks = ",".join("?" for _ in ids)
            remaining_users = int(conn.execute(f"SELECT COUNT(*) FROM users WHERE id IN ({marks})", tuple(ids)).fetchone()[0])
        else:
            remaining_users = 0
        if TEST_DM_ID is not None:
            remaining_groups = int(conn.execute("SELECT COUNT(*) FROM groups WHERE id=?", (TEST_DM_ID,)).fetchone()[0])
        else:
            remaining_groups = 0
        if upload_ids:
            marks = ",".join("?" for _ in upload_ids)
            remaining_uploads = int(conn.execute(f"SELECT COUNT(*) FROM uploads WHERE id IN ({marks})", tuple(upload_ids)).fetchone()[0])
        else:
            remaining_uploads = 0
        if file_ids:
            marks = ",".join("?" for _ in file_ids)
            remaining_files = int(conn.execute(f"SELECT COUNT(*) FROM files WHERE id IN ({marks})", tuple(file_ids)).fetchone()[0])
        else:
            remaining_files = 0

    require(remaining_users == 0 and remaining_groups == 0 and remaining_uploads == 0 and remaining_files == 0,
            "One or more disposable PG-3.9.8-10 fixtures remain after cleanup")
    RESULTS["cleanup"] = {"status": "passed", "verification": {
        "remaining_test_users": remaining_users,
        "remaining_test_groups": remaining_groups,
        "remaining_test_uploads": remaining_uploads,
        "remaining_test_files": remaining_files,
    }, "test_users_targeted": len(ids), "test_uploads_targeted": len(upload_ids),
       "test_files_targeted": len(file_ids), "test_approvals_targeted": len(approval_ids)}
    CLEANUP_DONE = True
    emit("\nDisposable PG-3.9.8-10 fixtures deleted; absence verified.")


def save_report() -> None:
    try:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(RESULTS, indent=2, sort_keys=True), encoding="utf-8")
        emit(f"Acceptance report: {REPORT_PATH}")
    except Exception as exc:
        emit(f"WARNING: Could not write acceptance report: {type(exc).__name__}: {exc}")


def main() -> int:
    settings = load_database_settings()
    require(settings.backend == "postgresql", "Configured backend is not PostgreSQL")
    require(settings.postgres_database == EXPECTED_DATABASE, "Refusing to test a non-PG-3.9 database")
    require(settings.postgres_user == EXPECTED_ROLE, "Refusing to run as anything except xaciona_app")
    require(settings.postgres_host == "127.0.0.1" and settings.postgres_port == 5432,
            "Unexpected PostgreSQL host or port")
    require(TEST_DATA_DIR == settings.data_dir.resolve(), "PG-3.9 test data directory does not match DB settings")
    require(TEST_DATA_DIR.name == "PG39-TestData", "Unexpected PG-3.9 isolated data directory")
    require(ADMIN_USERNAME and ADMIN_PASSWORD, "Protected administrator credentials are unavailable")
    def is_within(child: Path, parent: Path) -> bool:
        try:
            child.relative_to(parent)
            return True
        except ValueError:
            return False

    require(not is_within(RECOVERY_EXPORT, TEST_DATA_DIR),
            "Recovery-code handoff must be outside the isolated data directory")
    require(not is_within(RECOVERY_EXPORT, PROJECT_ROOT),
            "Recovery-code handoff must be outside the project directory")
    require(not RECOVERY_EXPORT.exists(),
            "Unique recovery-code handoff path already exists; refusing to overwrite it")
    require(is_within(REPORT_PATH, TEST_DATA_DIR),
            "Acceptance report must remain inside the isolated PG-3.9 data directory")

    emit("============================================")
    emit(" XACIONA PG-3.9.8 / 3.9.9 / 3.9.10 ACCEPTANCE")
    emit("============================================")
    emit(f"Backend:       {settings.backend}")
    emit(f"Database:      {settings.postgres_database}")
    emit(f"Runtime role:  {settings.postgres_user}")
    emit(f"Data directory:{settings.data_dir}")
    emit(f"Run ID:        {RUN_ID}")
    emit("Frontend:      untouched (backend-only runtime checks)")

    result = 1
    try:
        with TestClient(core.app) as admin_client:
            admin = login_admin(admin_client)
            admin_id = int(admin["id"])
            emit("Administrator authenticated using existing DPAPI password and enrolled TOTP.")
            create_test_users()
            stage_398(admin_client, admin_id)

            uploader = login_user("uploader")
            peer = login_user("peer")
            outsider = login_user("outsider")
            concurrent_user = login_user("concurrent")
            global TEST_DM_ID
            TEST_DM_ID = create_dm(uploader, int(TEST_USERS["peer"]["id"]))
            stage_399(admin_client, admin_id, uploader, peer, outsider, TEST_DM_ID)
            general = next(
                (item for item in concurrent_user.get("/api/groups").json()
                 if item.get("name") == "General"),
                None,
            )
            require(general is not None, "Dedicated concurrency account is not a General-group member")
            stage_3910(uploader, concurrent_user, TEST_DM_ID, int(general["id"]))

        if RECOVERY_EXPORT.is_file():
            RESULTS["overall_status"] = "passed_pending_dpapi_protection"
            emit("\nRuntime checks passed. Administrator recovery-code DPAPI protection is pending in the PowerShell wrapper.")
        else:
            RESULTS["overall_status"] = "passed"
            emit("\n============================================")
            emit(" PG-3.9.8 / PG-3.9.9 / PG-3.9.10: ALL PASSED")
            emit("============================================")
        result = 0
    except Exception as exc:
        RESULTS["overall_status"] = "failed"
        failed_stage = next((name for name, info in RESULTS["stages"].items() if info["status"] == "running"), None)
        if failed_stage:
            RESULTS["stages"][failed_stage]["status"] = "failed"
            RESULTS["stages"][failed_stage]["error"] = f"{type(exc).__name__}: {exc}"
        emit(f"\nFAIL: {type(exc).__name__}: {exc}")
        result = 1
    finally:
        try:
            cleanup_fixtures()
            if not CLEANUP_DONE:
                raise RuntimeError("Fixture cleanup did not reach verified state")
        except Exception as cleanup_error:
            RESULTS["cleanup"] = {"status": "failed", "error": f"{type(cleanup_error).__name__}: {cleanup_error}"}
            RESULTS["overall_status"] = "failed"
            emit(f"CLEANUP FAILURE: {type(cleanup_error).__name__}: {cleanup_error}")
            result = 1
        for client in TEST_CLIENTS:
            try:
                client.close()
            except Exception:
                pass
        try:
            core.close_database_backend()
        except Exception as exc:
            RESULTS["cleanup"]["backend_close_error"] = f"{type(exc).__name__}: {exc}"
            RESULTS["cleanup"]["status"] = "failed"
            RESULTS["overall_status"] = "failed"
            result = 1
        save_report()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
