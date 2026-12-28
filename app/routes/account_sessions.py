from __future__ import annotations

from fastapi import APIRouter
from .. import main as core
from .auth import TOTPVerifyIn

router = APIRouter()

class SecurityVerifyIn(core.BaseModel):
    password: str = core.Field(min_length=1, max_length=256)
    action_scope: str = core.Field(min_length=1, max_length=160)
    code: str | None = core.Field(default=None, max_length=6)
    recovery_code: str | None = core.Field(default=None, max_length=64)

@router.post("/api/me/security/verify")
def issue_security_verification(body: SecurityVerifyIn, request: core.Request, response: core.Response,
                                context: dict = core.Depends(core.current_session_context)):
    user = context["user"]
    session = context["session"]
    scope = body.action_scope.strip()
    if not core._valid_step_up_scope(user, scope):
        raise core.HTTPException(400, "That security verification operation is not supported")
    rules = core._check_reauth_allowed(request, int(user["id"]))
    admin_delete_scope = bool(core.re.fullmatch(r"admin\.account\.delete\.v2:[1-9][0-9]*", scope))
    requires_totp_and_recovery = scope == "account.delete.v2" or admin_delete_scope
    grant_token = core.secrets.token_urlsafe(32)
    grant_hash = core.hash_token(grant_token)
    result_error = None
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT * FROM users WHERE id=? AND is_active=1", (user["id"],)).fetchone()
        if not fresh or not core.verify_password(fresh["password_hash"], body.password):
            result_error = "Your password is incorrect"
            core._audit_security_event(c, request, event_type="step_up_verification", result="failure",
                                  actor_user_id=int(user["id"]), action_scope=scope,
                                  metadata={"factor": "password"})
        elif fresh["is_admin"] and not core._user_totp_ready(fresh):
            result_error = "Administrator two-factor authentication is required"
            core._audit_security_event(c, request, event_type="step_up_verification", result="denied",
                                  actor_user_id=int(user["id"]), action_scope=scope,
                                  metadata={"reason": "admin_2fa_required"})
        elif (scope == "account.password.change.v2" or requires_totp_and_recovery) and not core._user_totp_ready(fresh):
            result_error = "Enable authenticator-app two-factor authentication before changing your password or deleting your account."
            core._audit_security_event(c, request, event_type="step_up_verification", result="denied",
                                  actor_user_id=int(user["id"]), action_scope=scope,
                                  metadata={"reason": "totp_required_for_account_security"})
        elif fresh["totp_enabled"] and not core._user_totp_ready(fresh):
            result_error = "Two-factor authentication data is unavailable. Contact your server administrator."
            core._audit_security_event(c, request, event_type="step_up_verification", result="denied",
                                  actor_user_id=int(user["id"]), action_scope=scope,
                                  metadata={"reason": "totp_secret_unavailable"})
        else:
            factor_ok = True
            factor_name = "password"
            if requires_totp_and_recovery:
                # Deleting an account requires two distinct, fresh factors: a
                # current TOTP code and one unused recovery code. Both are
                # checked in the same write transaction.
                factor_name = "totp_and_recovery"
                if not body.code or body.recovery_code is None or not core.re.fullmatch(r"\d{6}", body.code):
                    factor_ok = False
                else:
                    try:
                        secret = core._totp_fernet().decrypt(bytes(fresh["totp_secret_enc"])).decode("ascii")
                        counter = core._verify_totp(secret, body.code, last_counter=fresh["totp_last_counter"])
                    except Exception:
                        counter = None
                    factor_ok = counter is not None
                    if factor_ok:
                        factor_ok = core._consume_recovery_code(c, int(user["id"]), body.recovery_code)
                    if factor_ok:
                        c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, user["id"]))
            elif scope == "account.password.change.v2":
                factor_name = "totp"
                if not body.code or body.recovery_code or not core.re.fullmatch(r"\d{6}", body.code):
                    factor_ok = False
                else:
                    try:
                        secret = core._totp_fernet().decrypt(bytes(fresh["totp_secret_enc"])).decode("ascii")
                        counter = core._verify_totp(secret, body.code, last_counter=fresh["totp_last_counter"])
                    except Exception:
                        counter = None
                    factor_ok = counter is not None
                    if factor_ok:
                        c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, user["id"]))
            elif core._user_totp_ready(fresh):
                if body.code and body.recovery_code:
                    factor_ok = False
                elif body.code:
                    if not core.re.fullmatch(r"\d{6}", body.code):
                        factor_ok = False
                    else:
                        try:
                            secret = core._totp_fernet().decrypt(bytes(fresh["totp_secret_enc"])).decode("ascii")
                            counter = core._verify_totp(secret, body.code, last_counter=fresh["totp_last_counter"])
                        except Exception:
                            counter = None
                        factor_ok = counter is not None
                        factor_name = "totp"
                        if factor_ok:
                            c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, user["id"]))
                elif body.recovery_code:
                    factor_ok = scope != "account.totp.recovery.regenerate" and core._consume_recovery_code(c, int(user["id"]), body.recovery_code)
                    factor_name = "recovery_code"
                else:
                    factor_ok = False
            if not factor_ok:
                result_error = ("Enter a current authenticator code and one unused recovery code"
                                if requires_totp_and_recovery else
                                "Enter a current six-digit authenticator code" if scope == "account.password.change.v2" else
                                "Enter a valid, unused authenticator code or recovery code")
                core._audit_security_event(c, request, event_type="step_up_verification", result="failure",
                                      actor_user_id=int(user["id"]), action_scope=scope,
                                      metadata={"factor": factor_name})
            else:
                c.execute(
                    "INSERT INTO security_verification_grants (token_hash,user_id,session_id,action_scope,issued_at,expires_at,consumed_at) "
                    "VALUES (?,?,?,?,?,?,NULL)",
                    (grant_hash, user["id"], session["session_id"], scope, core.now(), core.now() + core.STEP_UP_GRANT_SECONDS),
                )
                core._audit_security_event(c, request, event_type="step_up_grant_issued", result="success",
                                      actor_user_id=int(user["id"]), action_scope=scope,
                                      metadata={"factor": factor_name, "expires_in": core.STEP_UP_GRANT_SECONDS})
    if result_error:
        core._record_failed_verification(rules, request, int(user["id"]))
        raise core.HTTPException(403, result_error)
    core._clear_failed_verification(rules)
    response.headers["Cache-Control"] = "no-store"
    return {"grant": grant_token, "expires_in": core.STEP_UP_GRANT_SECONDS, "action_scope": scope}

@router.get("/api/me")
def me(response: core.Response, user: dict = core.Depends(core.current_user)):
    response.headers["Cache-Control"] = "no-store"
    if user.get("is_admin") and not core._user_totp_ready(user):
        # Restricted bootstrap response: enough for the enrollment screen only.
        return {"id": user["id"], "username": user["username"],
                "display_name": user["display_name"], "is_admin": True,
                "two_factor_enabled": False}
    return core.public_user(user)

@router.get("/api/me/security/status")
def security_status(response: core.Response, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        remaining = int(c.execute(
            "SELECT COUNT(*) FROM totp_recovery_codes WHERE user_id=? AND used_at IS NULL", (user["id"],)
        ).fetchone()[0])
    response.headers["Cache-Control"] = "no-store"
    ready = core._user_totp_ready(user)
    return {"two_factor_enabled": ready,
            "administrator_required": bool(user["is_admin"]),
            "enrollment_required": bool(user["is_admin"] and not ready),
            "recovery_codes_remaining": remaining}

@router.get("/api/me/sessions")
def list_my_sessions(response: core.Response, context: dict = core.Depends(core.current_session_context)):
    user_id = context["user"]["id"]
    current_session_id = context["session"]["session_id"]
    with core.db() as c:
        rows = c.execute(
            "SELECT session_id,created_at,last_seen_at,expires_at,user_agent,ip_address "
            "FROM sessions WHERE user_id=? AND expires_at>? ORDER BY last_seen_at DESC,created_at DESC",
            (user_id, core.now()),
        ).fetchall()
    response.headers["Cache-Control"] = "no-store"
    return [{
        "session_id": row["session_id"],
        "device": core._session_device_label(row["user_agent"]),
        "ip_address": row["ip_address"] or "",
        "created_at": int(row["created_at"]),
        "last_seen_at": int(row["last_seen_at"] or row["created_at"]),
        "expires_at": int(row["expires_at"]),
        "is_current": row["session_id"] == current_session_id,
    } for row in rows]

@router.delete("/api/me/sessions/{session_id}")
async def revoke_my_session(session_id: str, response: core.Response, request: core.Request,
                            context: dict = core.Depends(core.current_session_context)):
    if not (16 <= len(session_id) <= 128):
        raise core.HTTPException(404, "Session not found")
    user_id = context["user"]["id"]
    current_session_id = context["session"]["session_id"]
    with core.db() as c:
        row = c.execute("SELECT session_id FROM sessions WHERE session_id=? AND user_id=? AND expires_at>?",
                        (session_id, user_id, core.now())).fetchone()
        if not row:
            raise core.HTTPException(404, "Session not found")
        c.execute("DELETE FROM sessions WHERE session_id=? AND user_id=?", (session_id, user_id))
        c.execute("DELETE FROM security_verification_grants WHERE session_id=?", (session_id,))
        core._audit_security_event(c, request, event_type="session_revoked", result="revoked",
                              actor_user_id=int(user_id), action_scope="account.session.revoke")
    is_current = session_id == current_session_id
    await core.hub.kick_session(session_id)
    if is_current:
        response.delete_cookie(core.COOKIE, path="/")
        core.clear_csrf_cookie(response, secure=request.url.scheme == "https")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "is_current": is_current}

class RevokeOtherSessionsIn(core.BaseModel):
    password: str | None = None
    code: str | None = None

@router.post("/api/me/sessions/revoke-others")
async def revoke_other_sessions(request: core.Request, response: core.Response,
                                context: dict = core.Depends(core.current_session_context)):
    current = context["session"]
    user_id = context["user"]["id"]
    core._require_step_up(request, context["user"], "account.sessions.revoke_others")
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        current_row = c.execute(
            "SELECT 1 FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
            (current["session_id"], current["token_hash"], user_id, core.now()),
        ).fetchone()
        if not current_row:
            raise core.HTTPException(401, "Your current session has expired. Sign in again.")
        revoked_ids = [r[0] for r in c.execute(
            "SELECT session_id FROM sessions WHERE user_id=? AND session_id<>?",
            (user_id, current["session_id"]),
        ).fetchall()]
        c.execute("DELETE FROM sessions WHERE user_id=? AND session_id<>?", (user_id, current["session_id"]))
        for session_id in revoked_ids:
            c.execute("DELETE FROM security_verification_grants WHERE session_id=?", (session_id,))
        core._audit_security_event(c, request, event_type="other_sessions_revoked", result="success",
                              actor_user_id=int(user_id), metadata={"count": len(revoked_ids)})
    for revoked_id in revoked_ids:
        await core.hub.kick_session(revoked_id)
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "revoked_count": len(revoked_ids)}

class TOTPSetupIn(core.BaseModel):
    password: str = core.Field(min_length=1, max_length=256)

@router.post("/api/me/totp/setup")
def setup_totp(body: TOTPSetupIn, request: core.Request, response: core.Response, user: dict = core.Depends(core.current_user)):
    if core._user_totp_ready(user):
        raise core.HTTPException(409, "Two-factor authentication is already enabled")
    rules = core._check_reauth_allowed(request, int(user["id"]))
    if not core.verify_password(user.get("password_hash"), body.password):
        core._record_failed_verification(rules, request, int(user["id"]))
        with core.db() as c:
            core._audit_security_event(c, request, event_type="totp_enrollment_started", result="failure",
                                  actor_user_id=int(user["id"]), metadata={"reason": "password"})
        raise core.HTTPException(403, "Your password is incorrect")
    secret = core.base64.b32encode(core.secrets.token_bytes(20)).decode("ascii").rstrip("=")
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT is_admin,is_active,totp_enabled,totp_secret_enc,password_hash,username FROM users WHERE id=?",
                          (user["id"],)).fetchone()
        if not fresh or not fresh["is_active"] or core._user_totp_ready(fresh) or fresh["password_hash"] != user["password_hash"]:
            raise core.HTTPException(409, "Account security state changed. Refresh and try again.")
        pending_secret_enc = core._totp_fernet().encrypt(secret.encode("ascii"))
        if core.get_database_backend().name == "postgresql":
            begun = bool(c.execute(
                "SELECT xaciona.pg9_member_begin_totp_enrollment(?,?,?)",
                (int(user["id"]), pending_secret_enc, str(fresh["password_hash"])),
            ).fetchone()[0])
            if not begun:
                raise core.HTTPException(
                    409,
                    "Account security state changed. Refresh and try again.",
                )
        else:
            c.execute(
                "UPDATE users SET totp_enabled=0,totp_secret_enc=NULL,"
                "totp_last_counter=-1,totp_pending_secret_enc=? WHERE id=?",
                (pending_secret_enc, user["id"]),
            )
        core._audit_security_event(c, request, event_type="totp_enrollment_started", result="success",
                              actor_user_id=int(user["id"]), metadata={"administrator_required": bool(fresh["is_admin"])})
    core._clear_failed_verification(rules)
    label = f"XACIONA:{user['username']}"
    from urllib.parse import quote
    uri = f"otpauth://totp/{quote(label)}?secret={secret}&issuer=XACIONA&algorithm=SHA1&digits=6&period=30"
    qr = core.qrcode.make(uri, image_factory=core.SvgPathImage, box_size=5, border=4)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"secret": secret, "otpauth_uri": uri, "period": 30, "digits": 6,
            "qr_svg": qr.to_string().decode("utf-8")}

@router.post("/api/me/totp/enable")
async def enable_totp(body: TOTPVerifyIn, request: core.Request, response: core.Response,
                     background_tasks: core.BackgroundTasks, context: dict = core.Depends(core.current_session_context)):
    user = context["user"]
    rules = core._check_reauth_allowed(request, int(user["id"]))
    if not body.code or body.recovery_code or not core.re.fullmatch(r"\d{6}", body.code):
        raise core.HTTPException(422, "Enter the current six-digit code from your authenticator app")
    codes: list[str] = []
    revoked_ids: list[str] = []
    old_session_id = context["session"]["session_id"]
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT * FROM users WHERE id=? AND is_active=1", (user["id"],)).fetchone()
        if not fresh or fresh["totp_enabled"] or not fresh["totp_pending_secret_enc"]:
            raise core.HTTPException(400, "Authenticator setup expired. Start setup again.")
        expected_pending_secret_enc = bytes(fresh["totp_pending_secret_enc"])
        secret = core._totp_fernet().decrypt(expected_pending_secret_enc).decode("ascii")
        counter = core._verify_totp(secret, body.code, last_counter=fresh["totp_last_counter"])
        if counter is None:
            core._record_failed_verification(rules, request, int(user["id"]))
            core._audit_security_event(c, request, event_type="totp_enrollment_completed", result="failure",
                                  actor_user_id=int(user["id"]), metadata={"reason": "invalid_code"})
            raise core.HTTPException(400, "The code is incorrect, expired, or already used. Try the current code.")

        if core.get_database_backend().name == "postgresql":
            completed = bool(c.execute(
                "SELECT xaciona.pg9_member_complete_totp_enrollment(?,?,?)",
                (int(user["id"]), expected_pending_secret_enc, int(counter)),
            ).fetchone()[0])
            if not completed:
                raise core.HTTPException(
                    400,
                    "Authenticator setup expired. Start setup again.",
                )
        else:
            c.execute(
                "UPDATE users SET totp_enabled=1,totp_secret_enc=totp_pending_secret_enc,"
                "totp_pending_secret_enc=NULL,totp_last_counter=? WHERE id=?",
                (counter, user["id"]),
            )
        codes = core._generate_recovery_codes(c, int(user["id"]))
        revoked_ids, old_session_id = core._rotate_current_session(c, context, request, response)
        c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user["id"],))
        core._audit_security_event(c, request, event_type="totp_enrollment_completed", result="success",
                              actor_user_id=int(user["id"]), metadata={"recovery_codes_generated": len(codes),
                                                                       "administrator_required": bool(fresh["is_admin"])})
    core._clear_failed_verification(rules)
    for revoked_id in revoked_ids:
        await core.hub.kick_session(revoked_id)
    background_tasks.add_task(core.hub.kick_session, old_session_id)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"enabled": True, "recovery_codes": codes, "recovery_codes_remaining": len(codes),
            "session_rotated": True}

class TOTPDisableIn(core.BaseModel):
    password: str | None = None
    code: str | None = None

@router.post("/api/me/totp/disable")
async def disable_totp(request: core.Request, response: core.Response,
                       context: dict = core.Depends(core.current_session_context)):
    user = context["user"]
    if user.get("is_admin"):
        with core.db() as c:
            core._audit_security_event(c, request, event_type="totp_disable_attempt", result="denied",
                                  actor_user_id=int(user["id"]), action_scope="account.totp.disable",
                                  metadata={"reason": "global_admin_must_keep_totp"})
        raise core.HTTPException(403, "Global administrators must keep two-factor authentication enabled. Demote this account first.")
    core._require_step_up(request, user, "account.totp.disable")
    current_session_id = context["session"]["session_id"]
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT totp_enabled FROM users WHERE id=?", (user["id"],)).fetchone()
        if fresh and fresh["totp_enabled"]:
            if core.get_database_backend().name == "postgresql":
                outcome = str(c.execute(
                    "SELECT xaciona.pg9_member_disable_totp(?)",
                    (int(user["id"]),),
                ).fetchone()[0])

                if outcome == "administrator_must_keep_totp":
                    raise core.HTTPException(
                        403,
                        "Global administrators must keep two-factor authentication enabled. Demote this account first.",
                    )
                if outcome == "not_found":
                    raise core.HTTPException(409, "Account security state changed. Refresh and try again.")
                if outcome not in ("disabled", "already_disabled"):
                    raise RuntimeError(f"Unexpected PostgreSQL TOTP-disable result: {outcome!r}")
                changed = outcome == "disabled"
            else:
                c.execute(
                    "UPDATE users SET totp_enabled=0,totp_secret_enc=NULL,"
                    "totp_pending_secret_enc=NULL,totp_last_counter=-1 WHERE id=?",
                    (user["id"],),
                )
                changed = True

            if changed:
                c.execute("DELETE FROM totp_recovery_codes WHERE user_id=?", (user["id"],))
                c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
                c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user["id"],))
                revoked_ids = [r[0] for r in c.execute(
                    "SELECT session_id FROM sessions WHERE user_id=? AND session_id<>?",
                    (user["id"], current_session_id),
                ).fetchall()]
                c.execute(
                    "DELETE FROM sessions WHERE user_id=? AND session_id<>?",
                    (user["id"], current_session_id),
                )
                core._audit_security_event(
                    c, request, event_type="totp_disabled",
                    result="success", actor_user_id=int(user["id"]),
                )
            else:
                revoked_ids = []
        else:
            revoked_ids = []
    for revoked_id in revoked_ids:
        await core.hub.kick_session(revoked_id)
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": False, "sessions_revoked": len(revoked_ids)}

@router.post("/api/me/totp/recovery-codes/regenerate")
def regenerate_recovery_codes(request: core.Request, response: core.Response, user: dict = core.Depends(core.current_user)):
    if not core._user_totp_ready(user):
        raise core.HTTPException(409, "Enable two-factor authentication before generating recovery codes")
    core._require_step_up(request, user, "account.totp.recovery.regenerate")
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        codes = core._generate_recovery_codes(c, int(user["id"]))
        c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (user["id"],))
        core._audit_security_event(c, request, event_type="recovery_codes_regenerated", result="success",
                              actor_user_id=int(user["id"]), metadata={"count": len(codes)})
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {"recovery_codes": codes, "recovery_codes_remaining": len(codes)}
