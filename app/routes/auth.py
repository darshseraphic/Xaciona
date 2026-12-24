from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

class SetupIn(core.BaseModel):
    username: str
    password: str
    display_name: str = ""

class LoginIn(core.BaseModel):
    username: str
    password: str

@router.get("/api/setup-status")
def setup_status():
    with core.db() as c:
        user_exists = c.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
        state = c.execute("SELECT value FROM security_state WHERE key='bootstrap_completed'").fetchone()
        if core.get_database_backend().name == "postgresql":
            # PG-7.6 deliberately removes direct application DML on security_state.
            # PostgreSQL bootstrap state is a one-way migration/bootstrap fact:
            # the application may verify it, but must never repair or rewrite it.
            if user_exists and (state is None or str(state["value"]) != "1"):
                raise core.HTTPException(503, "PostgreSQL bootstrap state is inconsistent. Contact the server administrator.")
            completed = bool(state and str(state["value"]) == "1")
        elif user_exists:
            # Preserve the legacy SQLite one-way bootstrap repair behavior.
            c.execute(
                "INSERT INTO security_state (key,value,updated_at) VALUES ('bootstrap_completed','1',?) "
                "ON CONFLICT(key) DO UPDATE SET value='1',updated_at=excluded.updated_at",
                (core.now(),),
            )
            completed = True
        else:
            if state is None:
                c.execute(
                    "INSERT INTO security_state (key,value,updated_at) VALUES ('bootstrap_completed','0',?) "
                    "ON CONFLICT(key) DO NOTHING",
                    (core.now(),),
                )
            completed = bool(state and state["value"] == "1")
        return {"needs_setup": not completed}

@router.post("/api/setup")
def setup(body: SetupIn, request: core.Request, response: core.Response):
    """Optional API bootstrap; terminal setup is the default and safer installation path."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    try:
        configured_secret = core.configured_setup_token()
    except RuntimeError as exc:
        raise core.HTTPException(503, "Browser setup is misconfigured. Use terminal setup or correct XACIONA_SETUP_TOKEN.") from exc
    if not configured_secret:
        raise core.HTTPException(403, "Browser first-run setup is disabled. Create the first administrator from the server terminal.")
    if not core.setup_token_matches(request):
        raise core.HTTPException(403, "The first-run setup authorization token is invalid.")
    if not core.setup_remote_access_enabled() and not core.setup_request_is_loopback(request, core._request_ip(request)):
        raise core.HTTPException(403, "Remote first-run setup is disabled. Run setup from the server computer.")

    already_completed = False
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        state = c.execute("SELECT value FROM security_state WHERE key='bootstrap_completed'").fetchone()
        if core.get_database_backend().name == "postgresql":
            # Browser bootstrap is not an application-role write path on the
            # PostgreSQL security target. Provisioning must use the controlled
            # migrator workflow; an existing bootstrap marker is read-only.
            user_count = int(c.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            if (state and str(state["value"]) == "1") or user_count > 0:
                already_completed = True
            else:
                raise core.HTTPException(503, "PostgreSQL first-admin bootstrap must use the controlled server provisioning workflow.")
        elif (state and state["value"] == "1") or c.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            # Commit the one-way marker before returning a conflict. Raising
            # inside the transaction would roll this update back.
            c.execute(
                "INSERT INTO security_state (key,value,updated_at) VALUES ('bootstrap_completed','1',?) "
                "ON CONFLICT(key) DO UPDATE SET value='1',updated_at=excluded.updated_at",
                (core.now(),),
            )
            already_completed = True
        else:
            uid = core.create_user(c, body.username, body.password, body.display_name, is_admin=True)
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES ('General','chat',?,?) RETURNING id",
                            (uid, core.now())).lastrowid
            c.execute("INSERT INTO members (group_id,user_id,role) VALUES (?,?,?) "
                "ON CONFLICT (group_id,user_id) DO UPDATE SET role=excluded.role", (gid, uid, "admin"))
            c.execute(
                "INSERT INTO security_state (key,value,updated_at) VALUES ('bootstrap_completed','1',?) "
                "ON CONFLICT(key) DO UPDATE SET value='1',updated_at=excluded.updated_at",
                (core.now(),),
            )
            core._start_session(c, uid, request, response)
            user = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            core._audit_security_event(c, request, event_type="first_admin_created", result="success",
                                  actor_user_id=int(uid), target_user_id=int(uid),
                                  action_scope="admin.bootstrap", metadata={"totp_enrollment_required": True})
    if already_completed:
        raise core.HTTPException(409, "Setup is already done")
    return core.public_user(user)

class SignupIn(core.BaseModel):
    username: str
    password: str
    confirm_password: str
    display_name: str = core.Field(min_length=1, max_length=20)
    bio: str = core.Field(default="", max_length=30)
    avatar_data: str | None = None

def parse_profile_avatar(data_url: str | None) -> tuple[str | None, bytes | None]:
    if not data_url:
        return None, None
    match = core.re.fullmatch(r"data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=]+)", data_url)
    if not match:
        raise core.HTTPException(422, "Profile picture must be a PNG, JPEG, GIF or WebP image")
    try:
        raw = core.base64.b64decode(match.group(2), validate=True)
    except (core.binascii.Error, ValueError):
        raise core.HTTPException(422, "The profile picture could not be read")
    if not raw or len(raw) > 30 * 1024 * 1024:
        raise core.HTTPException(413, "Profile pictures must be 30 MB or smaller")
    mime = match.group(1)
    signatures = {
        "image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
        "image/gif": raw.startswith((b"GIF87a", b"GIF89a")),
        "image/webp": len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP",
    }
    if not signatures[mime]:
        raise core.HTTPException(422, "The uploaded file is not a valid image")
    return mime, raw

@router.post("/api/signup")
async def signup(body: SignupIn):
    """Create a pending join request; no account or session exists until an admin approves it."""
    if body.password != body.confirm_password:
        raise core.HTTPException(422, "Passwords do not match")
    username = core.check_username(body.username)
    display_name = body.display_name.strip()
    bio = body.bio.strip()
    if not display_name:
        raise core.HTTPException(422, "Name is required")
    if len(display_name) > 20:
        raise core.HTTPException(422, "Name must be 20 characters or fewer")
    if len(bio) > 30:
        raise core.HTTPException(422, "Bio must be 30 characters or fewer")
    core.check_password(body.password)
    avatar_mime, avatar_blob = parse_profile_avatar(body.avatar_data)
    token = core.new_token()
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            raise core.HTTPException(503, "The server administrator must finish first-time setup before sign-up")
        if c.execute("SELECT 1 FROM users WHERE lower(username)=lower(?)", (username,)).fetchone():
            raise core.HTTPException(409, "That username is already taken")
        if c.execute("SELECT 1 FROM join_requests WHERE lower(username)=lower(?)", (username,)).fetchone():
            raise core.HTTPException(409, "A request for that username already exists")
        created = core.now()
        cur = c.execute(
            "INSERT INTO join_requests (username,password_hash,display_name,bio,avatar_mime,avatar_blob,"
            "request_token_hash,status,denied_count,data_purged,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,'pending',0,0,?,?) RETURNING id",
            (username, core.hash_password(body.password), display_name, bio, avatar_mime, avatar_blob,
             core.hash_token(token), created, created))
        request_id = int(cur.lastrowid)
    await core._notify_admins_of_join_request(request_id, username, display_name)
    return {"request_sent": True, "request_token": token, "status": "pending", "message": "Your request has been sent to the server administrator."}

class JoinRequestTokenIn(core.BaseModel):
    request_token: str

@router.post("/api/join-request/status")
def join_request_status(body: JoinRequestTokenIn, request: core.Request):
    core._request_budget_or_429("join_token_status", body.request_token, 60, 60, core._request_ip(request))
    with core.db() as c:
        row = c.execute("SELECT status,denied_count,data_purged,updated_at FROM join_requests WHERE request_token_hash=?",
                        (core.hash_token(body.request_token),)).fetchone()
    if not row:
        raise core.HTTPException(404, "This request is no longer available. Contact the server administrator.")
    return {"status": row["status"], "denied_count": row["denied_count"],
            "data_purged": bool(row["data_purged"]), "updated_at": row["updated_at"]}

@router.post("/api/join-request/resubmit")
async def resubmit_join_request(body: JoinRequestTokenIn, request: core.Request):
    core._request_budget_or_429("join_token_resubmit", body.request_token, 3, 86400, core._request_ip(request))
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM join_requests WHERE request_token_hash=?",
                        (core.hash_token(body.request_token),)).fetchone()
        if not row:
            raise core.HTTPException(404, "This request is no longer available. Contact the server administrator.")
        if row["data_purged"] or row["denied_count"] >= 3:
            raise core.HTTPException(410, "This request has been denied three times and its submitted profile data was removed.")
        if row["status"] == "pending":
            return {"status": "pending", "message": "Your request is already waiting for review."}
        c.execute("UPDATE join_requests SET status='pending',updated_at=? WHERE id=?", (core.now(), row["id"]))
        request_id, username, display_name = row["id"], row["username"], row["display_name"]
    await core._notify_admins_of_join_request(request_id, username, display_name)
    return {"status": "pending", "message": "Your request has been sent again."}

@router.get("/api/users/{uid}/avatar")
def get_user_avatar(uid: int, requester: dict = core.Depends(core.current_user)):
    with core.db() as c:
        row = c.execute("SELECT avatar_mime, avatar_blob FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone()
        if row and not core.can_view_user_field(c, uid, requester["id"], "avatar_visibility"):
            raise core.HTTPException(404, "Profile picture is not shared with you")
    if not row or not row["avatar_blob"] or not row["avatar_mime"]:
        raise core.HTTPException(404, "Profile picture not found")
    # Do not let browsers cache a missing/stale avatar across conversations or sessions.
    # The client performs an authenticated fetch and keeps a per-session object-URL cache.
    return core.Response(content=row["avatar_blob"], media_type=row["avatar_mime"],
                    headers={"Cache-Control": "private, no-store", "Vary": "Cookie",
                             "X-Content-Type-Options": "nosniff"})

@router.post("/api/login")
def login(body: LoginIn, request: core.Request, response: core.Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    ip = core._request_ip(request)
    normalized_username = body.username.strip().casefold()
    failure_rules = core._login_failure_rules(ip, normalized_username)
    # The source/account-pair cooldown blocks repeated guessing from this peer.
    # The account-wide bucket is checked only after an incorrect password so a
    # distributed attack cannot lock a legitimate user out of a valid login.
    core._check_failure_limit(failure_rules[:1])
    invalid_credentials = False
    requires_2fa = False
    user = None
    failed_target_user_id = None
    with core.db() as c:
        row = c.execute("SELECT * FROM users WHERE lower(username) = lower(?)", (body.username.strip(),)).fetchone()
        # verify_password uses a dummy Argon2 hash for unknown users so invalid
        # username and invalid password responses retain similar timing.
        ok = core.verify_password(row["password_hash"] if row else None, body.password)
        if ok and row and not row["is_active"] and row["deactivated_until"] and row["deactivated_until"] <= core.now():
            c.execute("UPDATE users SET is_active=1, deactivated_until=NULL WHERE id=?", (row["id"],))
            row = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        if ok and row and not row["is_active"] and row["deactivated_until"]:
            raise core.HTTPException(403, f"Your account is deactivated until {core.datetime.fromtimestamp(row['deactivated_until'], core.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
        if not (ok and row and row["is_active"]):
            invalid_credentials = True
            failed_target_user_id = int(row["id"]) if row else None
        else:
            # A member account marked as TOTP-enabled must never silently fall
            # back to password-only login if its encrypted seed is missing or
            # unreadable. Global administrators instead receive the restricted
            # mandatory-enrollment session so they can repair enrollment.
            if row["totp_enabled"] and not core._user_totp_ready(row) and not row["is_admin"]:
                raise core.HTTPException(503, "Two-factor authentication data is unavailable. Contact your server administrator.")
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (core.now(),))
            if core._user_totp_ready(row):
                challenge = core.new_token()
                c.execute("INSERT INTO login_challenges (token_hash,user_id,created_at,expires_at,attempts) VALUES (?,?,?,?,0) "
                          "ON CONFLICT (token_hash) DO UPDATE SET user_id=excluded.user_id, "
                          "created_at=excluded.created_at, expires_at=excluded.expires_at, attempts=excluded.attempts",
                          (core.hash_token(challenge), row["id"], core.now(), core.now() + 300))
                challenge_cache_to_set = (core.hash_token(challenge), int(row["id"]), core.now() + 300)
                response.delete_cookie(core.COOKIE, path="/")
                core.clear_csrf_cookie(response, secure=request.url.scheme == "https")
                response.set_cookie(core.TOTP_CHALLENGE_COOKIE, challenge, max_age=300, httponly=True,
                                    samesite="strict", secure=request.url.scheme == "https", path="/")
                requires_2fa = True
                user = row
            else:
                core._start_session(c, row["id"], request, response)
                core._audit_security_event(c, request, event_type="login_success", result="success",
                                      actor_user_id=int(row["id"]), metadata={"factor": "password"})
                user = row
    if invalid_credentials:
        with core.db() as audit_conn:
            core._audit_security_event(audit_conn, request, event_type="login_failed", result="failure",
                                  target_user_id=failed_target_user_id,
                                  metadata={"account_exists": failed_target_user_id is not None})
        core._record_failed_verification(failure_rules, request)
        account_scope, account_key, _, _ = failure_rules[1]
        account_retry = core.check_failure_rules([(account_scope, account_key)])
        if account_retry:
            core._rate_limit_reject(account_retry)
        raise core.HTTPException(401, "Wrong username or password")
    core._clear_failed_verification(failure_rules)
    if requires_2fa:
        if challenge_cache_to_set is not None:
            core.cache_login_challenge(*challenge_cache_to_set)
        return {"requires_2fa": True}
    response.delete_cookie(core.TOTP_CHALLENGE_COOKIE, path="/")
    return core.public_user(user)

class TOTPVerifyIn(core.BaseModel):
    code: str | None = core.Field(default=None, max_length=6)
    recovery_code: str | None = core.Field(default=None, max_length=64)

@router.post("/api/login/2fa")
def login_two_factor(body: TOTPVerifyIn, request: core.Request, response: core.Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    challenge = request.cookies.get(core.TOTP_CHALLENGE_COOKIE)
    if not challenge:
        raise core.HTTPException(401, "Your sign-in verification expired. Please log in again.")
    if bool(body.code) == bool(body.recovery_code):
        raise core.HTTPException(422, "Enter either an authenticator code or a recovery code")
    token_hash_value = core.hash_token(challenge)
    cached_challenge = core.get_login_challenge_cache(token_hash_value)
    with core.db() as c:
        challenge_row = c.execute(
            "SELECT lc.user_id,lc.expires_at,u.is_active,u.totp_enabled FROM login_challenges lc JOIN users u ON u.id=lc.user_id "
            "WHERE lc.token_hash=? AND lc.expires_at>?", (token_hash_value, core.now())
        ).fetchone()
    if not challenge_row or not challenge_row["is_active"] or not challenge_row["totp_enabled"]:
        with core.db() as c:
            c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
        core.clear_login_challenge_cache(token_hash_value)
        response.delete_cookie(core.TOTP_CHALLENGE_COOKIE, path="/")
        raise core.HTTPException(401, "Your sign-in verification expired. Please log in again.")
    expected_cached_metadata = (int(challenge_row["user_id"]), int(challenge_row["expires_at"]))
    if cached_challenge is not None and cached_challenge != expected_cached_metadata:
        # Redis is a disposable cache, never an authentication authority. Drop
        # stale/corrupt metadata and rehydrate it from the durable challenge row.
        core.clear_login_challenge_cache(token_hash_value)
        cached_challenge = None
    if cached_challenge is None:
        core.cache_login_challenge(
            token_hash_value, expected_cached_metadata[0], expected_cached_metadata[1]
        )

    failure_rules = core._totp_failure_rules(core._request_ip(request), int(challenge_row["user_id"]))
    core._check_failure_limit(failure_rules[:1], "Too many verification attempts. Please try signing in again later.")
    error_status = None
    error_message = None
    challenge_exhausted = False
    invalid_code = False
    user = None
    cooldown = 0
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT lc.*,u.* FROM login_challenges lc JOIN users u ON u.id=lc.user_id "
                        "WHERE lc.token_hash=? AND lc.expires_at>?", (token_hash_value, core.now())).fetchone()
        if not row or not row["is_active"] or not row["totp_enabled"] or not row["totp_secret_enc"]:
            c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
            error_status, error_message = 401, "Your sign-in verification expired. Please log in again."
        elif row["attempts"] >= 5:
            c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
            error_status, error_message = 429, "Too many verification attempts. Please log in again."
        else:
            factor_ok = False
            if body.code:
                if core.re.fullmatch(r"\d{6}", body.code):
                    try:
                        secret = core._totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
                        counter = core._verify_totp(secret, body.code, last_counter=row["totp_last_counter"])
                    except Exception:
                        counter = None
                    if counter is not None:
                        c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, row["id"]))
                        factor_ok = True
            elif body.recovery_code:
                factor_ok = core._consume_recovery_code(c, int(row["id"]), body.recovery_code)
                if factor_ok:
                    core._audit_security_event(c, request, event_type="recovery_code_login", result="success",
                                          actor_user_id=int(row["id"]), metadata={"factor": "recovery_code"})
            if not factor_ok:
                attempts = int(row["attempts"]) + 1
                invalid_code = True
                challenge_exhausted = attempts >= 5
                if challenge_exhausted:
                    c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
                else:
                    c.execute("UPDATE login_challenges SET attempts=? WHERE token_hash=?", (attempts, token_hash_value))
                core._audit_security_event(c, request, event_type="login_second_factor", result="failure",
                                      actor_user_id=int(row["id"]), metadata={"factor": "totp_or_recovery"})
            else:
                c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
                c.execute("DELETE FROM sessions WHERE expires_at < ?", (core.now(),))
                core._start_session(c, row["id"], request, response)
                user = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
                core._audit_security_event(c, request, event_type="login_second_factor", result="success",
                                      actor_user_id=int(row["id"]), metadata={"factor": "totp" if body.code else "recovery_code"})
                core._audit_security_event(c, request, event_type="login_success", result="success",
                                      actor_user_id=int(row["id"]), metadata={"factor": "totp" if body.code else "recovery_code"})
    if invalid_code:
        redis_attempts = core.record_login_challenge_attempt(token_hash_value)
        if redis_attempts is not None and redis_attempts >= 5:
            challenge_exhausted = True
            with core.db() as c:
                c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
        cooldown = core._record_failed_verification(failure_rules, request, int(challenge_row["user_id"]))
        if challenge_exhausted or cooldown:
            error_status, error_message = 429, "Too many verification attempts. Please log in again later."
        else:
            error_status, error_message = 401, "That authenticator or recovery code is incorrect, expired, or already used."
    if error_status:
        if error_status == 429 or "expired" in (error_message or ""):
            core.clear_login_challenge_cache(token_hash_value)
            response.delete_cookie(core.TOTP_CHALLENGE_COOKIE, path="/")
        retry = max(1, cooldown) if error_status == 429 and invalid_code else (60 if error_status == 429 else 0)
        headers = {"Retry-After": str(retry)} if retry else None
        raise core.HTTPException(error_status, error_message, headers=headers)
    core._clear_failed_verification(failure_rules)
    core.clear_login_challenge_cache(token_hash_value)
    response.delete_cookie(core.TOTP_CHALLENGE_COOKIE, path="/")
    return core.public_user(user)

@router.post("/api/logout")
async def logout(request: core.Request, response: core.Response,
                 context: dict = core.Depends(core.current_session_context)):
    token_hash_value = context["session"]["token_hash"]
    session_id = context["session"]["session_id"]
    with core.db() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash_value,))
        c.execute("DELETE FROM security_verification_grants WHERE session_id=?", (session_id,))
        core._audit_security_event(c, request, event_type="logout", result="success", actor_user_id=int(context["user"]["id"]))
    response.delete_cookie(core.COOKIE, path="/")
    core.clear_csrf_cookie(response, secure=request.url.scheme == "https")
    await core.hub.kick_session(session_id)
    return {"ok": True}
