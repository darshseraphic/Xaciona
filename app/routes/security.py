from __future__ import annotations

import hmac

from fastapi import APIRouter

from .. import main as core
from ..request_security import csrf_token_hash, new_csrf_token, set_csrf_cookie

router = APIRouter()


@router.get("/api/me/security/csrf")
def bootstrap_csrf_token(
    request: core.Request,
    response: core.Response,
    context: dict = core.Depends(core.current_session_context),
):
    """Validate an existing CSRF cookie or initialize a migrated legacy session once."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"

    session = context["session"]
    user_id = int(context["user"]["id"])
    cookie_value = request.cookies.get(core.CSRF_COOKIE)
    stored_hash = session.get("csrf_token_hash")

    if stored_hash:
        if cookie_value and hmac.compare_digest(csrf_token_hash(cookie_value), stored_hash):
            return {"ok": True, "csrf_ready": True}
        raise core.HTTPException(
            409,
            "This session's security token is missing or no longer matches. Sign in again to restore a secure session.",
            headers={"X-Xaciona-CSRF": "reauthenticate"},
        )

    # Existing pre-Layer-5 sessions are preserved. The first authenticated
    # bootstrap initializes their CSRF verifier without replacing a verifier
    # another tab may have just created.
    token = new_csrf_token()
    digest = csrf_token_hash(token)
    with core.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT csrf_token_hash FROM sessions WHERE token_hash=? AND session_id=? AND user_id=? AND expires_at>?",
            (session["token_hash"], session["session_id"], user_id, core.now()),
        ).fetchone()
        if not row:
            raise core.HTTPException(401, "Your session has expired. Sign in again.")
        if row["csrf_token_hash"] is not None:
            if cookie_value and hmac.compare_digest(csrf_token_hash(cookie_value), row["csrf_token_hash"]):
                return {"ok": True, "csrf_ready": True}
            raise core.HTTPException(
                409,
                "Another tab initialized this session's security token. Refresh and try again.",
                headers={"X-Xaciona-CSRF": "retry"},
            )
        updated = conn.execute(
            "UPDATE sessions SET csrf_token_hash=? WHERE token_hash=? AND session_id=? AND user_id=? AND csrf_token_hash IS NULL",
            (digest, session["token_hash"], session["session_id"], user_id),
        )
        if updated.rowcount != 1:
            raise core.HTTPException(409, "Security token initialization raced with another request. Refresh and try again.")

    secure = request.url.scheme == "https"
    set_csrf_cookie(response, token, secure=secure, max_age=core.SESSION_SECONDS)
    return {"ok": True, "csrf_ready": True}
