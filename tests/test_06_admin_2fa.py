"""Integration tests for this XACIONA subsystem."""
from __future__ import annotations

import pytest
from tests.helpers import TestClient, _FastAPITestClient, app, PW, login, _next, _test_totp_code

def test_legacy_global_admin_is_restricted_until_totp_enrollment(admin):
    """Simulate a pre-Layer-4 administrator who has never enrolled TOTP."""
    from app.db import db
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "legacy_admin_l4", "password": PW}).status_code == 200
    with db() as conn:
        uid = int(conn.execute("SELECT id FROM users WHERE username='legacy_admin_l4'").fetchone()[0])
        conn.execute("UPDATE users SET is_admin=1,totp_enabled=0,totp_secret_enc=NULL WHERE id=?", (uid,))

    client = _FastAPITestClient(app)
    login_result = client.post("/api/login", json={"username": "legacy_admin_l4", "password": PW})
    assert login_result.status_code == 200
    assert login_result.json()["is_admin"] is True
    assert login_result.json()["two_factor_enabled"] is False

    me_result = client.get("/api/me")
    assert me_result.status_code == 200
    assert set(me_result.json()) == {"id", "username", "display_name", "is_admin", "two_factor_enabled"}
    assert client.get("/api/me/security/status").json()["enrollment_required"] is True
    blocked = client.get("/api/groups")
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "ADMIN_2FA_REQUIRED"

    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass

    setup = client.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200, setup.text
    assert setup.headers.get("cache-control") == "no-store"
    secret = setup.json()["secret"]
    enabled = client.post("/api/me/totp/enable", json={"code": _totp_code(secret, now() // 30)})
    assert enabled.status_code == 200, enabled.text
    assert enabled.headers.get("cache-control") == "no-store"
    assert len(enabled.json()["recovery_codes"]) == 12
    assert client.get("/api/groups").status_code == 200


def test_admin_cannot_disable_totp_and_must_promote_only_enrolled_users(admin):
    assert admin.post("/api/me/totp/disable", json={}).status_code == 403
    direct_admin = admin.post("/api/admin/users", json={
        "username": "direct_admin_l4", "password": PW, "is_admin": True,
    })
    assert direct_admin.status_code == 422

    assert admin.post("/api/admin/users", json={"username": "promotion_l4", "password": PW}).status_code == 200
    target_id = next(u["id"] for u in admin.get("/api/admin/accounts").json()
                     if u.get("username") == "promotion_l4")
    denied = admin.patch(f"/api/admin/users/{target_id}", json={"is_admin": True})
    assert denied.status_code == 409


def test_step_up_grants_are_scope_session_bound_and_single_use(admin):
    from app.db import db
    from app.main import now

    admin_id = int(admin.get("/api/me").json()["id"])
    from app.main import _totp_code, _totp_fernet
    with db() as conn:
        row = conn.execute("SELECT totp_secret_enc FROM users WHERE id=?", (admin_id,)).fetchone()
        secret = _totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
        counter = now() // 30
        conn.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter - 2, admin_id))
    grant_response = admin.post("/api/me/security/verify", json={
        "password": PW, "code": _totp_code(secret, counter), "action_scope": "admin.account.create",
    })
    assert grant_response.status_code == 200, grant_response.text
    grant = grant_response.json()["grant"]

    other_session = _FastAPITestClient(app)
    admin_username = admin.get("/api/me").json()["username"]
    login_response = other_session.post("/api/login", json={"username": admin_username, "password": PW})
    assert login_response.status_code == 200 and login_response.json().get("requires_2fa") is True
    # Reset only the test DB's TOTP replay counter to exercise a second device
    # using a fresh login challenge with a controlled current code.
    with db() as conn:
        conn.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter - 2, admin_id))
    assert other_session.post("/api/login/2fa", json={"code": _totp_code(secret, counter)}).status_code == 200
    cross_session = other_session.post("/api/admin/users", json={
        "username": "cross_session_l4", "password": PW,
    }, headers={"X-Xaciona-Step-Up": grant})
    assert cross_session.status_code == 403

    wrong_scope = admin.post("/api/groups", json={"name": "Wrong scope test"},
                             headers={"X-Xaciona-Step-Up": grant})
    assert wrong_scope.status_code == 403

    accepted = admin.post("/api/admin/users", json={"username": "grant_once_l4", "password": PW},
                          headers={"X-Xaciona-Step-Up": grant})
    assert accepted.status_code == 200, accepted.text
    replay = admin.post("/api/admin/users", json={"username": "grant_replay_l4", "password": PW},
                        headers={"X-Xaciona-Step-Up": grant})
    assert replay.status_code == 403


def test_member_recovery_code_login_is_single_use(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "recovery_once_l4", "password": PW}).status_code == 200
    member = _FastAPITestClient(app)
    assert member.post("/api/login", json={"username": "recovery_once_l4", "password": PW}).status_code == 200
    setup = member.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = member.post("/api/me/totp/enable", json={"code": _totp_code(setup.json()["secret"], now() // 30)})
    assert enabled.status_code == 200
    recovery = enabled.json()["recovery_codes"][0]
    assert enabled.headers.get("cache-control") == "no-store"
    from app.db import db
    from app.main import _recovery_code_hash
    with db() as conn:
        rows = conn.execute("SELECT code_hash FROM totp_recovery_codes WHERE user_id=(SELECT id FROM users WHERE username='recovery_once_l4')").fetchall()
        stored_hashes = {row["code_hash"] for row in rows}
        assert len(rows) == 12 and all(len(value) == 64 for value in stored_hashes)
        assert _recovery_code_hash(recovery) in stored_hashes
        assert recovery.replace("-", "").upper() not in stored_hashes
    rejected_regeneration = member.post("/api/me/security/verify", json={
        "password": PW, "recovery_code": recovery,
        "action_scope": "account.totp.recovery.regenerate",
    })
    assert rejected_regeneration.status_code == 403
    assert member.post("/api/logout").status_code == 200

    first = _FastAPITestClient(app)
    assert first.post("/api/login", json={"username": "recovery_once_l4", "password": PW}).json()["requires_2fa"]
    accepted = first.post("/api/login/2fa", json={"recovery_code": recovery})
    assert accepted.status_code == 200, accepted.text

    second = _FastAPITestClient(app)
    assert second.post("/api/login", json={"username": "recovery_once_l4", "password": PW}).json()["requires_2fa"]
    replay = second.post("/api/login/2fa", json={"recovery_code": recovery})
    assert replay.status_code == 401


def test_offline_admin_2fa_recovery_is_audited_and_keeps_admin_role(admin):
    from app.db import db
    from app.main import _recovery_code_hash
    from tools.recover_admin_2fa import confirmation_phrase, reset_admin_2fa

    assert admin.post("/api/admin/users", json={"username": "offline_recovery_l4", "password": PW}).status_code == 200
    member, login_response = login("offline_recovery_l4")
    assert login_response.status_code == 200
    with db() as conn:
        uid = int(conn.execute("SELECT id FROM users WHERE username='offline_recovery_l4'").fetchone()[0])
        conn.execute("UPDATE users SET is_admin=1,totp_enabled=1,totp_secret_enc=?,totp_pending_secret_enc=?,totp_last_counter=123 WHERE id=?",
                     (b"encrypted-test-seed", b"pending-test-seed", uid))
        conn.execute("INSERT INTO totp_recovery_codes (user_id,code_hash,created_at,used_at) VALUES (?,?,?,NULL)",
                     (uid, _recovery_code_hash("A" * 32), int(__import__("time").time())))
        conn.execute("INSERT INTO login_challenges (token_hash,user_id,created_at,expires_at,attempts) VALUES (?,?,?,?,0)",
                     ("offline-recovery-test-challenge", uid, 1, 9999999999))
        conn.execute("INSERT INTO security_verification_grants (token_hash,user_id,session_id,action_scope,issued_at,expires_at,consumed_at) VALUES (?,?,?,?,?,?,NULL)",
                     ("offline-recovery-test-grant", uid, "offline-session", "account.delete.v2", 1, 9999999999))

    with pytest.raises(ValueError):
        reset_admin_2fa("offline_recovery_l4", "wrong phrase")

    result = reset_admin_2fa("offline_recovery_l4", confirmation_phrase("offline_recovery_l4"))
    assert result == "offline_recovery_l4"
    with db() as conn:
        row = conn.execute("SELECT is_admin,totp_enabled,totp_secret_enc,totp_pending_secret_enc,totp_last_counter FROM users WHERE id=?", (uid,)).fetchone()
        assert row["is_admin"] == 1 and row["totp_enabled"] == 0
        assert row["totp_secret_enc"] is None and row["totp_pending_secret_enc"] is None
        assert row["totp_last_counter"] == -1
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM login_challenges WHERE user_id=?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM security_verification_grants WHERE user_id=?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM totp_recovery_codes WHERE user_id=?", (uid,)).fetchone()[0] == 0
        audit = conn.execute("SELECT event_type,result,metadata_json FROM security_audit_events WHERE target_user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        assert audit["event_type"] == "admin_2fa_offline_recovery"
        assert audit["result"] == "success"
        assert '"forced_reenrollment":true' in audit["metadata_json"]


def test_member_must_enroll_totp_before_admin_promotion(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "promote_after_2fa", "password": PW}).status_code == 200
    member = _FastAPITestClient(app)
    assert member.post("/api/login", json={"username": "promote_after_2fa", "password": PW}).status_code == 200
    setup = member.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = member.post("/api/me/totp/enable", json={
        "code": _totp_code(setup.json()["secret"], now() // 30),
    })
    assert enabled.status_code == 200
    target_id = next(u["id"] for u in admin.get("/api/admin/accounts").json()
                     if u.get("username") == "promote_after_2fa")
    promoted = admin.patch(f"/api/admin/users/{target_id}", json={"is_admin": True})
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["is_admin"] is True
    # Role changes revoke the member's existing session so the new role is
    # not carried forward under stale authorization state.
    assert member.get("/api/me").status_code == 401
    relogin = _FastAPITestClient(app)
    login_result = relogin.post("/api/login", json={"username": "promote_after_2fa", "password": PW})
    assert login_result.status_code == 200
    assert login_result.json()["requires_2fa"] is True


def test_step_up_grant_expiry_is_enforced(admin):
    from app.db import db
    from app.main import now

    admin_id = int(admin.get("/api/me").json()["id"])
    grant_response = admin.post("/api/me/security/verify", json={
        "password": PW,
        "code": _test_totp_code(admin_id),
        "action_scope": "admin.account.create",
    })
    assert grant_response.status_code == 200, grant_response.text
    grant = grant_response.json()["grant"]
    from app.security import hash_token
    with db() as conn:
        conn.execute("UPDATE security_verification_grants SET expires_at=? WHERE token_hash=?",
                     (now() - 1, hash_token(grant)))
    expired = admin.post("/api/admin/users", json={"username": "expired_grant_l4", "password": PW},
                         headers={"X-Xaciona-Step-Up": grant})
    assert expired.status_code == 403


def test_unused_recovery_code_can_authorize_eligible_step_up_once(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "recovery_stepup_l4", "password": PW}).status_code == 200
    member = _FastAPITestClient(app)
    assert member.post("/api/login", json={"username": "recovery_stepup_l4", "password": PW}).status_code == 200
    setup = member.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = member.post("/api/me/totp/enable", json={
        "code": _totp_code(setup.json()["secret"], now() // 30),
    })
    assert enabled.status_code == 200
    recovery = enabled.json()["recovery_codes"][0]
    issued = member.post("/api/me/security/verify", json={
        "password": PW,
        "recovery_code": recovery,
        "action_scope": "account.sessions.revoke_others",
    })
    assert issued.status_code == 200, issued.text
    grant = issued.json()["grant"]
    completed = member.post("/api/me/sessions/revoke-others", json={},
                             headers={"X-Xaciona-Step-Up": grant})
    assert completed.status_code == 200, completed.text
    replay = member.post("/api/me/security/verify", json={
        "password": PW,
        "recovery_code": recovery,
        "action_scope": "account.sessions.revoke_others",
    })
    assert replay.status_code == 403




def test_totp_verification_accepts_uninitialized_replay_counter():
    from app.security_factors import _verify_totp, _totp_code

    secret = "JBSWY3DPEHPK3PXP"
    timestamp = 1_800_000_000
    code = _totp_code(secret, timestamp // 30)
    assert _verify_totp(secret, code, timestamp=timestamp, last_counter=None) == timestamp // 30
