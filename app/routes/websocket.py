from __future__ import annotations

from fastapi import APIRouter
from .. import main as core
from ..request_security import same_origin_request, host_allowed, valid_csrf_pair
from ..maintenance import maintenance_active

router = APIRouter()

@router.websocket("/ws")
async def socket(ws: core.WebSocket):
    if maintenance_active():
        await ws.close(code=1013, reason="Maintenance")
        return
    if not host_allowed(ws.scope, core.configured_allowed_hosts()) or not same_origin_request(ws.scope, require_origin_header=True):
        await ws.close(code=1008, reason="WebSocket origin is not allowed")
        return
    token = ws.cookies.get(core.COOKIE)
    auth_context = core.auth_context_from_token(token)
    if not auth_context:
        await ws.close(code=1008)
        return
    user = auth_context["user"]
    if not valid_csrf_pair(ws.cookies.get(core.CSRF_COOKIE), ws.cookies.get(core.CSRF_COOKIE),
                           auth_context["session"].get("csrf_token_hash")):
        await ws.close(code=1008, reason="WebSocket session security token is invalid")
        return
    if user.get("is_admin") and not core._user_totp_ready(user):
        await ws.close(code=1008, reason="Administrator two-factor authentication is required")
        return
    session_id = auth_context["session"]["session_id"]
    await ws.accept()
    await core.hub.add(user["id"], session_id, ws)
    try:
        # Close the registration/revocation race: a session may have been
        # revoked after the first validation but before the socket was added.
        verified = core.auth_context_from_token(token)
        if not verified or verified["session"]["session_id"] != session_id:
            await ws.close(code=1008, reason="This session is no longer valid")
            return
        while True:
            try:
                raw = await core.asyncio.wait_for(ws.receive_text(), timeout=core.WS_SESSION_REVALIDATE_SECONDS)
            except core.asyncio.TimeoutError:
                if maintenance_active():
                    await ws.close(code=1013, reason="Maintenance")
                    return
                # This server-side timeout runs even when mobile browsers suspend
                # their JavaScript timers and stop sending heartbeat pings.
                refreshed = core.auth_context_from_token(token)
                if (not refreshed or refreshed["session"]["session_id"] != session_id
                        or (refreshed["user"].get("is_admin") and not core._user_totp_ready(refreshed["user"]))):
                    await ws.close(code=1008, reason="This session is no longer authorized")
                    return
                continue
            except core.WebSocketDisconnect:
                break

            if maintenance_active():
                await ws.close(code=1013, reason="Maintenance")
                return
            # Revalidate every inbound event, including pings and unknown event
            # types. A revoked or expired cookie must not keep a live socket.
            refreshed = core.auth_context_from_token(token)
            if (not refreshed or refreshed["session"]["session_id"] != session_id
                    or (refreshed["user"].get("is_admin") and not core._user_totp_ready(refreshed["user"]))):
                await ws.close(code=1008, reason="This session is no longer authorized")
                return
            fresh = refreshed["user"]

            try:
                msg = core.json.loads(raw)
                kind = msg.get("type")
            except (ValueError, AttributeError):
                continue
            if kind == "ping":
                await ws.send_json({"type": "pong"})
                continue
            if kind != "send":
                continue
            gid = msg.get("group_id")
            body = str(msg.get("body", "")).strip()
            reply_to_id = msg.get("reply_to_id")
            if not isinstance(reply_to_id, int):
                reply_to_id = None
            error = None
            ids: list[int] = []
            stored = None
            with core.db() as c:
                # Recheck the exact session immediately before the state-changing
                # operation, not merely the user account or socket registration.
                valid = c.execute(
                    "SELECT 1 FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
                    (session_id, core.hash_token(token), fresh["id"], core.now()),
                ).fetchone()
                active_user = c.execute("SELECT is_active FROM users WHERE id=?", (fresh["id"],)).fetchone()
                if not valid or not active_user or not active_user["is_active"]:
                    await ws.close(code=1008)
                    return
                g = c.execute("SELECT * FROM groups WHERE id = ?", (gid,)).fetchone() if isinstance(gid, int) else None
                role = core.role_of(c, gid, fresh["id"]) if g else None
                if not g or role is None:
                    error = "You're not a member of this group"
                elif g["kind"] == "dm" and any(core.is_blocked_between(c, fresh["id"], member_id)
                                                for member_id in core.member_ids(c, gid) if member_id != fresh["id"]):
                    error = "This direct conversation is unavailable"
                elif not core.can_post(g, role, fresh):
                    error = ("Only admins can post in this announcement channel"
                             if g["kind"] == "announcement" else "You have read-only access here")
                elif not body:
                    continue
                elif len(body) > core.MAX_MESSAGE_CHARS:
                    error = f"Messages are limited to {core.MAX_MESSAGE_CHARS} characters"
                elif reply_to_id and not c.execute("SELECT 1 FROM messages WHERE id=? AND group_id=?", (reply_to_id, gid)).fetchone():
                    error = "The message you're replying to is no longer available"
                else:
                    stored = core.store_message(c, gid, fresh["id"], body, reply_to_id=reply_to_id)
                    ids = core.member_ids(c, gid)
            if error:
                await ws.send_json({"type": "error", "group_id": gid, "message": error})
            else:
                stored["bio"] = ""
                await core.hub.send_to_users(ids, {"type": "message", "message": stored})
    except core.WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await core.hub.remove(user["id"], session_id, ws)
