from __future__ import annotations

from .database.contracts import DatabaseConnection
from . import main as core
from .request_security import csrf_token_hash, new_csrf_token, set_csrf_cookie
from .audit import write_event as _write_audit_event

def _user_totp_ready(user) -> bool:
    """Treat an account as 2FA-enabled only when both the flag and encrypted seed exist."""
    try:
        return bool(user and user.get("totp_enabled") and user.get("totp_secret_enc"))
    except AttributeError:
        return bool(user and user["totp_enabled"] and user["totp_secret_enc"])

def _start_session(c: DatabaseConnection, user_id: int, request: core.Request, response: core.Response) -> str:
    token = core.new_token()
    csrf_token = new_csrf_token()
    timestamp = core.now()
    session_id = core.secrets.token_urlsafe(24)
    c.execute(
        "INSERT INTO sessions (token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address,csrf_token_hash) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (core.hash_token(token), user_id, timestamp, timestamp + core.SESSION_SECONDS, session_id, timestamp,
         core._safe_user_agent(request), core._request_ip(request), csrf_token_hash(csrf_token)),
    )
    secure = request.url.scheme == "https"
    response.set_cookie(core.COOKIE, token, max_age=core.SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=secure, path="/")
    set_csrf_cookie(response, csrf_token, secure=secure, max_age=core.SESSION_SECONDS)
    return session_id

def _totp_fernet() -> core.Fernet:
    """Load a server-local encryption key for TOTP seeds; never expose it to clients."""
    path = core.DATA_DIR / "totp.key"
    if not path.exists():
        # Never silently rotate the key when existing authenticator seeds depend on it.
        # Check the configured backend, not DB_PATH (which is SQLite-specific).
        # A PostgreSQL deployment can contain encrypted TOTP seeds even when no
        # local officechat.db file exists; never generate a replacement key over them.
        if core.database_health_check():
            with core.db() as probe:
                columns = core.get_database_backend().table_columns(probe, "users")
                if "totp_secret_enc" in columns and probe.execute(
                        "SELECT 1 FROM users WHERE totp_enabled=1 AND totp_secret_enc IS NOT NULL LIMIT 1").fetchone():
                    raise RuntimeError("The XACIONA TOTP key is missing. Restore data/totp.key from your server backup; do not generate a replacement key.")
        core.DATA_DIR.mkdir(parents=True, exist_ok=True)
        key = core.Fernet.generate_key()
        try:
            fd = core.os.open(path, core.os.O_WRONLY | core.os.O_CREAT | core.os.O_EXCL, 0o600)
            with core.os.fdopen(fd, "wb") as stream:
                stream.write(key)
        except FileExistsError:
            key = path.read_bytes()
    else:
        key = path.read_bytes()
    try:
        return core.Fernet(key)
    except Exception as exc:
        raise RuntimeError("XACIONA TOTP encryption key is invalid. Restore data/totp.key from backup.") from exc

def _totp_code(secret: str, counter: int) -> str:
    key = core.base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    digest = core.hmac.new(key, core.struct.pack(">Q", counter), core.hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = core.struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff
    return f"{binary % 1_000_000:06d}"

def _verify_totp(secret: str, code: str, timestamp: int | None = None, last_counter: int = -1) -> int | None:
    if not core.re.fullmatch(r"\d{6}", str(code or "")):
        return None
    current = int((timestamp if timestamp is not None else core.now()) // 30)
    # SQLite may return NULL for accounts that enabled TOTP before the
    # replay-protection counter was introduced. Treat that as "never used".
    try:
        last_counter = int(last_counter) if last_counter is not None else -1
    except (TypeError, ValueError):
        last_counter = -1
    for counter in (current, current - 1, current + 1):
        if counter <= last_counter or counter < 0:
            continue
        if core.hmac.compare_digest(_totp_code(secret, counter), code):
            return counter
    return None

def _audit_security_event(c: DatabaseConnection, request: core.Request | None, *,
                          event_type: str, result: str, actor_user_id: int | None = None,
                          target_user_id: int | None = None, action_scope: str = "",
                          metadata: dict | None = None, severity: str | None = None) -> None:
    """Append a privacy-filtered, integrity-chained event to the central audit trail."""
    source = core._mask_security_address(core._request_ip(request)) if request is not None else "local/unknown"
    session_token = request.cookies.get(core.COOKIE) if request is not None else None
    correlation_id = getattr(getattr(request, "state", None), "audit_correlation_id", None) if request is not None else None
    reason = (metadata or {}).get("reason") if isinstance(metadata, dict) else None
    _write_audit_event(
        c, event_type=event_type, result=result, actor_user_id=actor_user_id,
        target_user_id=target_user_id, action_scope=action_scope, metadata=metadata,
        source_hint=source, correlation_id=correlation_id, session_token=session_token,
        resource_type="user" if target_user_id is not None else None,
        resource_id=target_user_id, reason_code=reason, severity=severity,
    )

def _normalize_recovery_code(code: str | None) -> str:
    return core.re.sub(r"[^A-Fa-f0-9]", "", str(code or "")).upper()

def _recovery_code_hash(code: str) -> str:
    normalized = _normalize_recovery_code(code)
    return core.hashlib.sha256(normalized.encode("ascii", "ignore")).hexdigest()

def _generate_recovery_codes(c: DatabaseConnection, user_id: int, count: int = 12) -> list[str]:
    codes = [core.secrets.token_hex(16).upper() for _ in range(count)]
    timestamp = core.now()
    c.execute("DELETE FROM totp_recovery_codes WHERE user_id=?", (user_id,))
    c.executemany(
        "INSERT INTO totp_recovery_codes (user_id,code_hash,created_at,used_at) VALUES (?,?,?,NULL)",
        [(user_id, _recovery_code_hash(code), timestamp) for code in codes],
    )
    return ["-".join(code[i:i + 8] for i in range(0, len(code), 8)) for code in codes]

def _consume_recovery_code(c: DatabaseConnection, user_id: int, code: str | None) -> bool:
    normalized = _normalize_recovery_code(code)
    if len(normalized) != 32 or not core.re.fullmatch(r"[A-F0-9]{32}", normalized):
        return False
    result = c.execute(
        "UPDATE totp_recovery_codes SET used_at=? WHERE user_id=? AND code_hash=? AND used_at IS NULL",
        (core.now(), user_id, core.hashlib.sha256(normalized.encode("ascii")).hexdigest()),
    )
    return result.rowcount == 1

def _valid_step_up_scope(user: dict, scope: str) -> bool:
    if not isinstance(scope, str) or len(scope) > 160:
        return False
    personal = {
        "account.password.change.v2", "account.delete.v2", "account.deactivate",
        "account.sessions.revoke_others", "account.totp.disable",
        "account.totp.recovery.regenerate",
    }
    if scope in personal:
        return True
    group_clear = core.re.fullmatch(r"admin\.group\.clear:([1-9][0-9]*)", scope)
    if group_clear:
        if user.get("is_admin"):
            return True
        # A group administrator may clear that group's history for everyone,
        # but must obtain a fresh, session-bound verification grant first.
        with core.db() as c:
            return core.role_of(c, int(group_clear.group(1)), int(user["id"])) == "admin"
    if not user.get("is_admin"):
        return False
    return bool(
        core.re.fullmatch(r"admin\.join_request\.decide:[1-9][0-9]*", scope)
        or core.re.fullmatch(r"admin\.account\.update:[1-9][0-9]*", scope)
        or core.re.fullmatch(r"admin\.account\.delete\.v2:[1-9][0-9]*", scope)
        or core.re.fullmatch(r"admin\.group\.delete:[1-9][0-9]*", scope)
        or core.re.fullmatch(r"admin\.file_upload_approval:[a-fA-F0-9]{32}", scope)
        or scope in {"admin.account.create", "admin.server.settings.update", "admin.group.create"}
    )

def _require_step_up(request: core.Request, user: dict, expected_scope: str) -> None:
    """Consume a one-use grant only when it matches the caller's live session and exact action."""
    token = request.headers.get("x-xaciona-step-up", "")
    if not token or len(token) > 256:
        raise core.HTTPException(403, "Confirm your identity before completing this action",
                            headers={"X-Xaciona-Step-Up": "required"})
    live_context = core.auth_context_from_token(request.cookies.get(core.COOKIE), touch=False)
    if not live_context or int(live_context["user"]["id"]) != int(user["id"]):
        raise core.HTTPException(401, "Your session is no longer valid. Sign in again.")
    current_session_id = live_context["session"]["session_id"]
    digest = core.hash_token(token)
    error = None
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM security_verification_grants WHERE token_hash=?", (digest,)).fetchone()
        timestamp = core.now()
        valid = bool(row and row["user_id"] == user["id"]
                     and row["session_id"] == current_session_id
                     and row["action_scope"] == expected_scope
                     and row["expires_at"] > timestamp and row["consumed_at"] is None)
        if not valid:
            _audit_security_event(c, request, event_type="step_up_grant_rejected", result="denied",
                                  actor_user_id=int(user["id"]), action_scope=expected_scope)
            error = "Security verification expired, was already used, or does not match this session/action. Confirm your identity again."
        else:
            changed = c.execute(
                "UPDATE security_verification_grants SET consumed_at=? WHERE token_hash=? AND user_id=? AND session_id=? "
                "AND action_scope=? AND expires_at>? AND consumed_at IS NULL",
                (timestamp, digest, user["id"], current_session_id, expected_scope, timestamp),
            )
            if changed.rowcount != 1:
                _audit_security_event(c, request, event_type="step_up_grant_rejected", result="denied",
                                      actor_user_id=int(user["id"]), action_scope=expected_scope,
                                      metadata={"reason": "already_consumed"})
                error = "Security verification has already been used. Confirm your identity again."
            else:
                _audit_security_event(c, request, event_type="step_up_grant_consumed", result="success",
                                      actor_user_id=int(user["id"]), target_user_id=_scope_target_id(expected_scope),
                                      action_scope=expected_scope)
    if error:
        raise core.HTTPException(403, error)

def _scope_target_id(scope: str) -> int | None:
    match = core.re.search(r":([1-9][0-9]*)$", scope)
    return int(match.group(1)) if match else None

def _rotate_current_session(c: DatabaseConnection, context: dict, request: core.Request, response: core.Response) -> tuple[list[str], str]:
    """Rotate the current token and revoke all other sessions atomically."""
    user_id = int(context["user"]["id"])
    session = context["session"]
    current = c.execute(
        "SELECT 1 FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
        (session["session_id"], session["token_hash"], user_id, core.now()),
    ).fetchone()
    if not current:
        raise core.HTTPException(401, "Your current session has expired. Sign in again.")
    revoked = [r[0] for r in c.execute("SELECT session_id FROM sessions WHERE user_id=? AND session_id<>?",
                                       (user_id, session["session_id"])).fetchall()]
    c.execute("DELETE FROM sessions WHERE user_id=? AND session_id<>?", (user_id, session["session_id"]))
    new_plain = core.new_token()
    new_csrf = new_csrf_token()
    rotated_at = core.now()
    c.execute("UPDATE sessions SET token_hash=?,csrf_token_hash=?,last_seen_at=?,expires_at=? WHERE session_id=? AND user_id=?",
              (core.hash_token(new_plain), csrf_token_hash(new_csrf), rotated_at, rotated_at + core.SESSION_SECONDS,
               session["session_id"], user_id))
    secure = request.url.scheme == "https"
    response.set_cookie(core.COOKIE, new_plain, max_age=core.SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=secure, path="/")
    set_csrf_cookie(response, new_csrf, secure=secure, max_age=core.SESSION_SECONDS)
    return revoked, session["session_id"]

def _online_admin_ids() -> list[int]:
    with core.db() as c:
        return [int(r[0]) for r in c.execute("SELECT id FROM users WHERE is_admin=1 AND is_active=1").fetchall()]

async def _notify_admins_of_join_request(request_id: int, username: str, display_name: str) -> None:
    await core.hub.send_to_users(_online_admin_ids(), {
        "type": "join_request", "request": {"id": request_id, "username": username, "display_name": display_name}
    })
