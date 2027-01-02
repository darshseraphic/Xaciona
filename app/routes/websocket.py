from __future__ import annotations

from contextlib import nullcontext

from fastapi import APIRouter
from .. import main as core
from ..request_security import same_origin_request, host_allowed, valid_csrf_pair
from ..maintenance import maintenance_active
from ..rate_limit import consume_request_budgets
from ..ws_security import TokenBucket, WS_MAX_MESSAGE_BYTES

router = APIRouter()

def _process_send(msg, fresh, session_id, token, connection=None):
    gid = msg.get("group_id")
    body = str(msg.get("body", "")).strip()
    reply_to_id = msg.get("reply_to_id")
    if not isinstance(reply_to_id, int):
        reply_to_id = None
    error = None
    ids: list[int] = []
    stored = None
    with (core.db() if connection is None else nullcontext(connection)) as c:
        # Recheck the exact session immediately before the state-changing
        # operation, not merely the user account or socket registration.
        valid = c.execute(
            "SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.session_id=? AND s.token_hash=? AND s.user_id=? AND s.expires_at>? AND u.is_active=1",
            (session_id, core.hash_token(token), fresh["id"], core.now()),
        ).fetchone()
        if not valid:
            return None, [], None, False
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
            return None, [], None, True
        elif len(body) > core.MAX_MESSAGE_CHARS:
            error = f"Messages are limited to {core.MAX_MESSAGE_CHARS} characters"
        elif reply_to_id and not c.execute("SELECT 1 FROM messages WHERE id=? AND group_id=?", (reply_to_id, gid)).fetchone():
            error = "The message you're replying to is no longer available"
        else:
            stored = core.store_message(c, gid, fresh["id"], body, reply_to_id=reply_to_id)
            ids = core.member_ids(c, gid)
    return error, ids, stored, True


class _QuotaUnavailable(Exception):
    pass


def _send_with_quota(msg, fresh, session_id, token):
    # Keep quota enforcement and message storage in one transaction. A denied
    # request exits normally so the quota audit event is committed.
    with core.db() as c:
        try:
            retry = consume_request_budgets((
                ("websocket_send_user", str(fresh["id"])),
                ("websocket_send_session", session_id),
            ), connection=c)
        except Exception as exc:
            raise _QuotaUnavailable from exc
        if retry:
            return retry, None
        return 0, _process_send(msg, fresh, session_id, token, c)


@router.websocket("/ws")
async def socket(ws: core.WebSocket):
    if maintenance_active():
        await ws.close(code=1013, reason="Maintenance")
        return
    if not host_allowed(ws.scope, core.configured_allowed_hosts()) or not same_origin_request(ws.scope, require_origin_header=True):
        await ws.close(code=1008, reason="WebSocket origin is not allowed")
        return
    token = ws.cookies.get(core.COOKIE)
    auth_context = await core.asyncio.to_thread(core.auth_context_from_token, token)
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
    try:
        from ..ws_bus import bus
        options = {"token_hash": auth_context["session"]["token_hash"]} if bus.hub is core.hub else {}
        if not await core.hub.add(user["id"], session_id, ws, accept=True, **options):
            await ws.close(code=1008, reason="Connection limit reached")
            return
        if bus.hub is core.hub:
            await core.hub._send(ws, {"type": "sync_enabled"})
        # Capacity and refill period give 2 frames/second and 10 pings/minute.
        frames = TokenBucket(20, 10)
        heartbeats = TokenBucket(2, 12)
        heartbeat_violations = 0
        # Close the registration/revocation race: a session may have been
        # revoked after the first validation but before the socket was added.
        verified = await core.asyncio.to_thread(core.auth_context_from_token, token)
        if not verified or verified["session"]["session_id"] != session_id:
            await core.hub.disconnect(ws, code=1008, reason="This session is no longer valid")
            return
        while True:
            try:
                event = await core.asyncio.wait_for(ws.receive(), timeout=core.WS_SESSION_REVALIDATE_SECONDS)
            except core.asyncio.TimeoutError:
                if maintenance_active():
                    await core.hub.disconnect(ws, code=1013, reason="Maintenance")
                    return
                # This server-side timeout runs even when mobile browsers suspend
                # their JavaScript timers and stop sending heartbeat pings.
                refreshed = await core.asyncio.to_thread(core.auth_context_from_token, token)
                if (not refreshed or refreshed["session"]["session_id"] != session_id
                        or (refreshed["user"].get("is_admin") and not core._user_totp_ready(refreshed["user"]))):
                    await core.hub.disconnect(ws, code=1008, reason="This session is no longer authorized")
                    return
                continue
            except core.WebSocketDisconnect:
                break

            if event["type"] == "websocket.disconnect":
                break
            raw = event.get("text")
            if raw is None:
                await core.hub.disconnect(ws, code=1003, reason="Text messages required")
                return
            if maintenance_active():
                await core.hub.disconnect(ws, code=1013, reason="Maintenance")
                return
            if len(raw.encode("utf-8")) > WS_MAX_MESSAGE_BYTES:
                await core.hub.disconnect(ws, code=1009, reason="Message too large")
                return
            # Count every frame, including malformed and unknown events, before
            # session lookup or JSON processing can consume database resources.
            if not frames.consume():
                await core.hub.disconnect(ws, code=1013, reason="Incoming event rate exceeded")
                return
            try:
                msg = core.json.loads(raw)
                kind = msg.get("type")
            except (ValueError, AttributeError):
                kind = None
            if kind == "ping" and not heartbeats.consume():
                heartbeat_violations += 1
                if heartbeat_violations >= 3:
                    await core.hub.disconnect(ws, code=1013, reason="Heartbeat rate exceeded")
                    return
                continue
            # Revalidate every inbound event, including pings and unknown event
            # types. A revoked or expired cookie must not keep a live socket.
            refreshed = await core.asyncio.to_thread(core.auth_context_from_token, token)
            if (not refreshed or refreshed["session"]["session_id"] != session_id
                    or (refreshed["user"].get("is_admin") and not core._user_totp_ready(refreshed["user"]))):
                await core.hub.disconnect(ws, code=1008, reason="This session is no longer authorized")
                return
            fresh = refreshed["user"]

            if kind == "ping":
                heartbeat_violations = 0
                await core.hub._send(ws, {"type": "pong"})
                continue
            if kind != "send":
                continue
            gid = msg.get("group_id")
            body = msg.get("body")
            if type(gid) is not int or gid < 1 or not isinstance(body, str) or not body.strip():
                continue
            if len(body.strip()) > core.MAX_MESSAGE_CHARS:
                await core.hub._send(ws, {"type": "error", "group_id": gid,
                                           "message": f"Messages are limited to {core.MAX_MESSAGE_CHARS} characters"})
                continue
            try:
                retry, result = await core.asyncio.to_thread(_send_with_quota, msg, fresh, session_id, token)
            except _QuotaUnavailable as exc:
                core.logger.warning("WebSocket message quota unavailable (%s)", type(exc.__cause__).__name__)
                await core.hub.disconnect(ws, code=1013, reason="Message quota unavailable")
                return
            if retry:
                await core.hub.disconnect(ws, code=1013, reason=f"Message rate exceeded; retry in {retry}s")
                return
            error, ids, stored, authorized = result
            if not authorized:
                await core.hub.disconnect(ws, code=1008)
                return
            if stored is None and not error:
                continue
            if error:
                await core.hub._send(ws, {"type": "error", "group_id": gid, "message": error})
            else:
                stored["bio"] = ""
                await core.hub.send_to_users(ids, {"type": "message", "message": stored})
    except core.WebSocketDisconnect:
        pass
    except Exception as exc:
        core.logger.warning("WebSocket handler failed (%s)", type(exc).__name__)
    finally:
        await core.hub.remove(user["id"], session_id, ws)
