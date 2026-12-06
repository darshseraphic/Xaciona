from __future__ import annotations

from . import main as core

def auth_context_from_token(token: str | None, *, touch: bool = True) -> dict | None:
    """Resolve a cookie token to its current database session and owning user.

    The database session row is authoritative for HTTP and WebSocket access.
    Only the token hash is read/stored; the raw cookie token is never returned.
    """
    if not token:
        return None
    token_digest = core.hash_token(token)
    timestamp = core.now()
    with core.db() as c:
        session_row = c.execute(
            "SELECT session_id,token_hash,user_id,created_at,expires_at,last_seen_at,user_agent,ip_address,csrf_token_hash "
            "FROM sessions WHERE token_hash=? AND expires_at>?",
            (token_digest, timestamp),
        ).fetchone()
        if not session_row:
            return None
        user_row = c.execute("SELECT * FROM users WHERE id=?", (session_row["user_id"],)).fetchone()
        if not user_row:
            return None
        if not user_row["is_active"] and user_row["deactivated_until"] and user_row["deactivated_until"] <= timestamp:
            c.execute("UPDATE users SET is_active=1,deactivated_until=NULL WHERE id=?", (user_row["id"],))
            user_row = c.execute("SELECT * FROM users WHERE id=?", (user_row["id"],)).fetchone()
        if not user_row or not user_row["is_active"]:
            return None
        last_seen = int(session_row["last_seen_at"] or 0)
        if touch and timestamp - last_seen >= core.SESSION_ACTIVITY_TOUCH_SECONDS:
            c.execute("UPDATE sessions SET last_seen_at=? WHERE token_hash=? AND expires_at>?",
                      (timestamp, token_digest, timestamp))
            last_seen = timestamp
        session = {
            "session_id": session_row["session_id"],
            "token_hash": session_row["token_hash"],
            "user_id": session_row["user_id"],
            "created_at": session_row["created_at"],
            "expires_at": session_row["expires_at"],
            "last_seen_at": last_seen,
            "user_agent": session_row["user_agent"] or "",
            "ip_address": session_row["ip_address"] or "",
            "csrf_token_hash": session_row["csrf_token_hash"],
        }
        user = dict(user_row)
    return {"user": user, "session": session}

def user_from_token(token: str | None) -> dict | None:
    """Backward-compatible helper for existing internal call sites."""
    context = auth_context_from_token(token)
    return context["user"] if context else None

def current_session_context(request: core.Request) -> dict:
    context = auth_context_from_token(request.cookies.get(core.COOKIE))
    if not context:
        raise core.HTTPException(401, "Sign in to continue")
    return context

def current_user(context: dict = core.Depends(current_session_context)) -> dict:
    return context["user"]

def _session_device_label(user_agent: str | None) -> str:
    """Create a display-only browser/OS label from an untrusted user-agent string."""
    value = (user_agent or "")[:500]
    browser = "Unknown browser"
    if "Edg/" in value:
        browser = "Microsoft Edge"
    elif "OPR/" in value:
        browser = "Opera"
    elif "Firefox/" in value:
        browser = "Firefox"
    elif "Chrome/" in value and "Chromium/" not in value:
        browser = "Chrome"
    elif "Safari/" in value:
        browser = "Safari"
    operating_system = "Unknown device"
    if "Windows" in value:
        operating_system = "Windows"
    elif "Mac OS X" in value or "Macintosh" in value:
        operating_system = "macOS"
    elif "Android" in value:
        operating_system = "Android"
    elif "iPhone" in value or "iPad" in value:
        operating_system = "iOS"
    elif "Linux" in value:
        operating_system = "Linux"
    if browser == "Unknown browser" and operating_system == "Unknown device":
        return "Unknown device"
    if browser == "Unknown browser":
        return operating_system
    if operating_system == "Unknown device":
        return browser
    return f"{browser} on {operating_system}"

@core.lru_cache(maxsize=1)
def _trusted_proxy_networks():
    networks = []
    for item in core.TRUSTED_PROXY_CIDRS.split(","):
        value = item.strip()
        if not value:
            continue
        try:
            networks.append(core.ipaddress.ip_network(value, strict=False))
        except ValueError:
            core.logger.error("Ignoring invalid XACIONA_TRUSTED_PROXY_CIDRS entry: %s", value[:80])
    return tuple(networks)

def _request_ip(request: core.Request) -> str:
    """Resolve the client address, trusting forwarding headers only from configured proxies."""
    peer_text = (request.client.host if request.client else "")[:64]
    try:
        peer = core.ipaddress.ip_address(peer_text)
    except ValueError:
        return peer_text or "unknown"
    trusted = _trusted_proxy_networks()
    if not trusted or not any(peer in network for network in trusted):
        return str(peer)
    forwarded = request.headers.get("x-forwarded-for", "")
    if not forwarded:
        return str(peer)
    try:
        chain = [core.ipaddress.ip_address(part.strip()) for part in forwarded.split(",")]
    except ValueError:
        return str(peer)
    current = peer
    # Walk from the app-facing proxy toward the client, stopping at the first
    # untrusted hop. An arbitrary client cannot set this header unless its
    # immediate network peer is explicitly trusted above.
    for candidate in reversed(chain):
        if not any(current in network for network in trusted):
            break
        current = candidate
    return str(current)

def _safe_user_agent(request: core.Request) -> str:
    value = request.headers.get("user-agent", "")
    return "".join(ch for ch in value if ch >= " " and ch != "\x7f")[:500]

def admin_user(request: core.Request, user: dict = core.Depends(current_user)) -> dict:
    if not user["is_admin"]:
        raise core.HTTPException(403, "Only admins can do this")
    if not core._user_totp_ready(user):
        raise core.HTTPException(403, "Administrator two-factor authentication is required", headers={"X-Xaciona-Admin-2FA": "required"})
    # Charge only authenticated administrators for state-changing admin actions.
    # This prevents an unauthenticated/non-admin client on a shared office IP
    # from exhausting the real administrator's mutation budget.
    path = request.url.path
    method = request.method.upper()
    is_sensitive_write = method in {"POST", "PATCH", "DELETE"} and (
        path in {"/api/admin/users", "/api/admin/server/settings"}
        or path.startswith("/api/admin/accounts/")
        or path.startswith("/api/admin/users/")
        or path.startswith("/api/admin/join-requests/")
        or path.startswith("/api/admin/groups")
        or path.startswith("/api/admin/file-approvals/")
    )
    if is_sensitive_write:
        core._request_budget_or_429(
            "admin_sensitive_source", f"{user['id']}|{_request_ip(request)}", 30, 900,
            _request_ip(request),
        )
    return user
