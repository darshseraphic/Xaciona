from __future__ import annotations

from fastapi import APIRouter
from .. import main as core
from ..request_security import csrf_token_hash, new_csrf_token, set_csrf_cookie, clear_csrf_cookie

router = APIRouter()

class PasswordIn(core.BaseModel):
    new_password: str
    old_password: str | None = None  # accepted for older clients; step-up is the authoritative check

@router.post("/api/me/password")
async def change_password(body: PasswordIn, request: core.Request, response: core.Response,
                          background_tasks: core.BackgroundTasks,
                          context: dict = core.Depends(core.current_session_context)):
    user = context["user"]
    current_session = context["session"]
    core._require_step_up(request, user, "account.password.change.v2")
    core.check_password(body.new_password)
    rotated_token = core.new_token()
    rotated_hash = core.hash_token(rotated_token)
    rotated_csrf = new_csrf_token()
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        current_row = c.execute(
            "SELECT token_hash FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
            (current_session["session_id"], current_session["token_hash"], user["id"], core.now()),
        ).fetchone()
        if not current_row:
            raise core.HTTPException(401, "Your session has expired. Sign in again.")
        fresh_user = c.execute("SELECT totp_enabled,totp_secret_enc FROM users WHERE id=? AND is_active=1", (user["id"],)).fetchone()
        if not fresh_user or not core._user_totp_ready(fresh_user):
            raise core.HTTPException(403, "Enable authenticator-app two-factor authentication before changing your password")
        revoked_ids = [r[0] for r in c.execute(
            "SELECT session_id FROM sessions WHERE user_id=? AND session_id<>?",
            (user["id"], current_session["session_id"]),
        ).fetchall()]
        new_password_hash = core.hash_password(body.new_password)
        if core.get_database_backend().name == "postgresql":
            changed = bool(c.execute(
                "SELECT xaciona.pg9_member_change_password(?,?)",
                (int(user["id"]), new_password_hash),
            ).fetchone()[0])
            if not changed:
                raise core.HTTPException(
                    409,
                    "Account security state changed. Refresh and try again.",
                )
        else:
            c.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (new_password_hash, user["id"]),
            )
        c.execute("DELETE FROM sessions WHERE user_id=? AND session_id<>?",
                  (user["id"], current_session["session_id"]))
        rotated_at = core.now()
        c.execute("UPDATE sessions SET token_hash=?,csrf_token_hash=?,last_seen_at=?,expires_at=? WHERE session_id=? AND user_id=?",
                  (rotated_hash, csrf_token_hash(rotated_csrf), rotated_at, rotated_at + core.SESSION_SECONDS,
                   current_session["session_id"], user["id"]))
        c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user["id"],))
        core._audit_security_event(c, request, event_type="password_changed", result="success", actor_user_id=int(user["id"]))
    secure = request.url.scheme == "https"
    response.set_cookie(core.COOKIE, rotated_token, max_age=core.SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=secure, path="/")
    set_csrf_cookie(response, rotated_csrf, secure=secure, max_age=core.SESSION_SECONDS)
    for revoked_id in revoked_ids:
        await core.hub.kick_session(revoked_id)
    # Run after the response has delivered the rotated HttpOnly cookie. This
    # closes every tab bound to the old token without racing the browser's
    # follow-up /api/me check against the Set-Cookie response.
    background_tasks.add_task(core.hub.kick_session, current_session["session_id"])
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "sessions_revoked": len(revoked_ids), "session_rotated": True}

class DeleteAccountIn(core.BaseModel):
    confirmation: str
    password: str | None = None  # ignored by current clients; verification is supplied via step-up grant

@router.post("/api/me/delete")
async def delete_my_account(body: DeleteAccountIn, response: core.Response,
                            request: core.Request, user: dict = core.Depends(core.current_user)):
    if body.confirmation != "DELETE":
        raise core.HTTPException(422, 'Type "DELETE" to confirm account deletion')
    core._require_step_up(request, user, "account.delete.v2")
    with core.db() as c:
        fresh_user = c.execute("SELECT totp_enabled,totp_secret_enc FROM users WHERE id=? AND is_active=1", (user["id"],)).fetchone()
        if not fresh_user or not core._user_totp_ready(fresh_user):
            raise core.HTTPException(403, "Enable authenticator-app two-factor authentication before deleting your account")
        if user["is_admin"] and c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0] <= 1:
            raise core.HTTPException(409, "Add another administrator before deleting the only admin account")
        # Preserve historical messages and file ownership references, but remove
        # credentials and personal profile data so this account can no longer be used.
        tombstone_username = f"deleted_{user['id']}_{core.uuid.uuid4().hex[:10]}"
        tombstone_password_hash = core.hash_password(core.uuid.uuid4().hex)

        if core.get_database_backend().name == "postgresql":
            # Migration 0008 combines the established 0007 tombstone operation
            # with dependent-row cleanup inside one narrowly scoped
            # SECURITY DEFINER transaction. xaciona_app receives no broad
            # DELETE privileges on the protected account tables.
            outcome = str(c.execute(
                "SELECT xaciona.pg9_member_delete_account(?,?,?)",
                (int(user["id"]), tombstone_username, tombstone_password_hash),
            ).fetchone()[0])

            if outcome == "last_active_admin":
                raise core.HTTPException(
                    409,
                    "Add another administrator before deleting the only admin account",
                )
            if outcome != "tombstoned":
                if outcome == "not_found":
                    raise core.HTTPException(404, "Account not found")
                raise RuntimeError(f"Unexpected PostgreSQL account-deletion result: {outcome!r}")
        else:
            # SQLite retains its existing direct-SQL cleanup behavior.
            c.execute(
                "UPDATE users SET username=?, display_name='Deleted User', bio='', avatar_mime=NULL, "
                "avatar_blob=NULL, password_hash=?, is_admin=0, is_active=0, deactivated_until=NULL, "
                "totp_enabled=0,totp_secret_enc=NULL,totp_pending_secret_enc=NULL,totp_last_counter=-1 "
                "WHERE id=?",
                (tombstone_username, tombstone_password_hash, user["id"]),
            )
            c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM user_settings WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM privacy_exceptions WHERE user_id=? OR excluded_user_id=?", (user["id"], user["id"]))
            c.execute("DELETE FROM blocked_users WHERE blocker_id=? OR blocked_id=?", (user["id"], user["id"]))
            c.execute("DELETE FROM uploads WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user["id"],))
            c.execute("DELETE FROM totp_recovery_codes WHERE user_id=?", (user["id"],))

        core._audit_security_event(c, request, event_type="account_deleted", result="success",
                              actor_user_id=int(user["id"]), action_scope="account.delete.v2")
    response.delete_cookie(core.COOKIE, path="/")
    clear_csrf_cookie(response, secure=request.url.scheme == "https")
    await core.hub.kick(user["id"])
    await core.hub.send_to_all({"type": "users_changed"})
    await core.hub.broadcast_presence()
    return {"ok": True}

class DeactivateAccountIn(core.BaseModel):
    period: str
    custom_until: int | None = None
    password: str | None = None  # legacy field; identity is verified using a scoped grant

@router.post("/api/me/deactivate")
async def deactivate_my_account(body: DeactivateAccountIn, request: core.Request, response: core.Response,
                                user: dict = core.Depends(core.current_user)):
    core._require_step_up(request, user, "account.deactivate")
    current = core.now()
    if body.period == "7_days":
        until = current + 7 * 86400
    elif body.period == "1_month":
        until = core.add_calendar_months(current, 1)
    elif body.period == "6_months":
        until = core.add_calendar_months(current, 6)
    elif body.period == "custom":
        until = body.custom_until or 0
        if until < current + 60 or until > current + 366 * 86400:
            raise core.HTTPException(422, "Choose a future date within the next year")
    else:
        raise core.HTTPException(422, "Choose a valid deactivation period")
    with core.db() as c:
        if user["is_admin"] and c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0] <= 1:
            raise core.HTTPException(409, "Add another administrator before deactivating the only admin account")
        c.execute("UPDATE users SET is_active=0, deactivated_until=? WHERE id=?", (until, user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user["id"],))
        core._audit_security_event(c, request, event_type="account_deactivated", result="success",
                              actor_user_id=int(user["id"]), action_scope="account.deactivate",
                              metadata={"deactivated_until": until})
    response.delete_cookie(core.COOKIE, path="/")
    clear_csrf_cookie(response, secure=request.url.scheme == "https")
    await core.hub.kick(user["id"])
    await core.hub.send_to_all({"type": "users_changed"})
    await core.hub.broadcast_presence()
    return {"ok": True, "deactivated_until": until}
