"""Opt-in Redis notifications and expiring worker presence for WebSockets.

Notifications contain identifiers only. The database remains authoritative for
both content and access. Redis Pub/Sub is deliberately not a durable queue.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import logging
import os
import time
import uuid

from . import redis_ephemeral
from .rate_limit import fingerprint

log = logging.getLogger("xaciona.websocket.bus")
_KINDS = {"message", "message_refresh", "members_changed", "groups_changed", "users_changed",
          "join_request", "join_requests_changed", "kick_user", "kick_session", "presence"}
_PRESENCE = """
local now = tonumber(redis.call('TIME')[1])
local old = redis.call('SMEMBERS', KEYS[2])
for _, member in ipairs(old) do redis.call('ZREM', KEYS[1], member) end
redis.call('DEL', KEYS[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
for i=1,#ARGV do
  redis.call('SADD', KEYS[2], ARGV[i])
  redis.call('ZADD', KEYS[1], now+45, ARGV[i])
end
redis.call('EXPIRE', KEYS[2], 45)
redis.call('EXPIRE', KEYS[1], 60)
return redis.call('ZRANGEBYSCORE', KEYS[1], now+1, '+inf')
"""


def enabled() -> bool:
    value = os.environ.get("XACIONA_WS_PUBSUB", "0").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off", ""}:
        return False
    raise RuntimeError("Invalid XACIONA_WS_PUBSUB setting")


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _current_user(c, uid, sid, digest):
    from . import main as core
    if not digest:
        return None
    user = c.execute(
        "SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id "
        "WHERE u.id=? AND u.is_active=1 AND s.session_id=? AND s.token_hash=? AND s.expires_at>?",
        (uid, sid, digest, core.now()),
    ).fetchone()
    return user if user and not (user["is_admin"] and not core._user_totp_ready(user)) else None


def invalid_sockets(bindings):
    from . import main as core
    with core.db() as c:
        return [ws for ws, uid, sid, digest in bindings if not _current_user(c, uid, sid, digest)]


def resolve_event(event, bindings):
    """Resolve only for current, authenticated local sockets. Runs off the loop."""
    from . import main as core
    result = []
    with core.db() as c:
        for ws, uid, sid, digest in bindings:
            user = _current_user(c, uid, sid, digest)
            if not user:
                continue
            kind = event["kind"]
            if kind == "presence_snapshot":
                result.append((ws, {"type": "presence", "online": event["online"]}, None, uid))
                continue
            if kind in {"join_request", "join_requests_changed"}:
                if not user["is_admin"]:
                    continue
                if kind == "join_request":
                    row = c.execute("SELECT id,username,display_name FROM join_requests "
                                    "WHERE id=? AND status='pending' AND data_purged=0",
                                    (event["request"],)).fetchone()
                    if row:
                        result.append((ws, {"type": kind, "request": dict(row)}, None, uid))
                    continue
            if kind == "message":
                try:
                    row, group, _ = core._message_for_member(c, event["message"], user)
                except core.HTTPException:
                    continue
                if group["id"] != event["group"]:
                    continue
                result.append((ws, None, row, uid))
            elif kind in {"message_refresh", "members_changed"}:
                gid = event["group"]
                group = c.execute("SELECT kind FROM groups WHERE id=?", (gid,)).fetchone()
                if not group or core.role_of(c, gid, uid) is None:
                    continue
                if kind == "message_refresh" and group["kind"] == "dm" and any(
                    core.is_blocked_between(c, uid, peer) for peer in core.member_ids(c, gid) if peer != uid
                ):
                    continue
                result.append((ws, {"type": kind, "group_id": gid}, None, uid))
            else:
                result.append((ws, {"type": kind}, None, uid))
    # Viewer-specific privacy, poll and reaction state must be resolved locally.
    return [(ws, payload if row is None else {"type": "message", "message": core.viewer_message_dict(row, uid)})
            for ws, payload, row, uid in result]


class WebSocketBus:
    def __init__(self):
        self.hub = None
        self.client = None
        self.tasks = []
        self.worker = uuid.uuid4().hex
        self.online = None
        self._seen = OrderedDict()
        self._presence_wake = None
        self._presence_lock = None
        self._last_warning = 0.0

    def _warn(self, operation, exc):
        now = time.monotonic()
        if now - self._last_warning >= 10:
            self._last_warning = now
            log.warning("WebSocket Redis %s failed (%s); database writes remain available",
                        operation, type(exc).__name__)

    async def start(self, hub):
        if not enabled():
            return
        from .ws_security import shared_connections_enabled
        if not shared_connections_enabled():
            raise RuntimeError("WebSocket Pub/Sub requires shared connection admission")
        self.worker = uuid.uuid4().hex
        url = os.environ.get("XACIONA_REDIS_URL", "")
        redis_ephemeral._validate_url(url)
        import redis.asyncio as redis
        prefix = os.environ.get("XACIONA_REDIS_KEY_PREFIX", "xaciona").strip()
        self.channel = f"{prefix}:ws:events:v1"
        self.presence_key = f"{prefix}:{{ws-presence}}:online"
        self.worker_key = f"{prefix}:{{ws-presence}}:worker:{self.worker}"
        options = dict(decode_responses=True, socket_connect_timeout=1, socket_timeout=2,
                       health_check_interval=15, max_connections=16)
        if url.startswith("rediss://"):
            import ssl
            options.update(ssl_cert_reqs=ssl.CERT_REQUIRED, ssl_check_hostname=True)
        self.client = redis.Redis.from_url(url, **options)
        self.hub = hub
        self._presence_wake = asyncio.Event()
        self._presence_lock = asyncio.Lock()
        self.tasks = [asyncio.create_task(self._listen()), asyncio.create_task(self._presence_loop())]

    async def stop(self):
        if not self.hub:
            return
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        try:
            await self.client.eval(_PRESENCE, 2, self.presence_key, self.worker_key)
        except Exception as exc:
            self._warn("presence cleanup", exc)
        await self.client.aclose()
        self.tasks = []
        self.client = self.hub = None
        self.online = None
        self._seen.clear()

    def request_presence(self):
        if self._presence_wake:
            self._presence_wake.set()

    async def _sync_presence(self):
        async with self._presence_lock:
            ids = self.hub.online_ids()
            members = [f"{self.worker}:{uid}" for uid in ids]
            rows = await self.client.eval(_PRESENCE, 2, self.presence_key, self.worker_key, *members)
            online = sorted({int(row.rsplit(":", 1)[1]) for row in rows})
            changed = self.online != online
            self.online = online
            return changed

    async def _presence_loop(self):
        announce = True
        while True:
            self._presence_wake.clear()
            try:
                changed = await self._sync_presence()
                if changed:
                    self.hub._request_presence()
                if changed or announce:
                    await self.publish({"kind": "presence"})
                announce = False
            except Exception as exc:
                self._warn("presence", exc)
                self.online = None
                self.hub._request_presence()
                announce = True
            try:
                await asyncio.wait_for(self._presence_wake.wait(), 10)
                announce = True  # Includes privacy changes without a socket change.
            except asyncio.TimeoutError:
                pass

    async def _listen(self):
        delay = 1
        while True:
            try:
                async with self.client.pubsub() as sub:
                    await sub.subscribe(self.channel)
                    delay = 1
                    self.request_presence()
                    while True:
                        item = await sub.get_message(ignore_subscribe_messages=True, timeout=1)
                        if item and item.get("type") == "message":
                            await self.receive(item["data"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._warn("subscription", exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 15)

    async def publish(self, event):
        if not self.client:
            return
        envelope = dict(event, v=1, origin=self.worker, id=uuid.uuid4().hex)
        try:
            await self.client.publish(self.channel, json.dumps(envelope, separators=(",", ":")))
        except Exception as exc:
            self._warn("publish", exc)

    async def notify(self, user_ids, payload):
        kind = payload.get("type")
        if kind not in _KINDS or kind in {"kick_user", "kick_session", "presence"}:
            raise ValueError("Unsupported WebSocket notification")
        event = {"kind": kind}
        if kind == "message":
            event.update(message=payload["message"]["id"], group=payload["message"]["group_id"])
        elif kind in {"message_refresh", "members_changed"}:
            event["group"] = payload["group_id"]
        elif kind == "join_request":
            event["request"] = payload["request"]["id"]
        users = None if user_ids is None else sorted(set(user_ids))
        # Bound each envelope even for very large groups. Each recipient occurs
        # in exactly one chunk, so chunking does not duplicate delivery.
        chunks = [None] if users is None else (users[i:i+500] for i in range(0, len(users), 500))
        for chunk in chunks:
            notification = dict(event, users=chunk)
            # The caller has committed. Remote workers can resolve immediately
            # while this worker independently resolves its local recipients.
            await asyncio.gather(self.deliver(notification), self.publish(notification))

    async def receive(self, raw):
        if not isinstance(raw, str) or len(raw) > 1_000_000:
            return
        try:
            event = json.loads(raw)
            if (not isinstance(event, dict) or event.get("v") != 1 or event.get("origin") == self.worker
                    or event.get("kind") not in _KINDS or not isinstance(event.get("id"), str)
                    or len(event["id"]) != 32 or event["id"] in self._seen):
                return
            users = event.get("users")
            if users is not None and (not isinstance(users, list) or len(users) > 100000
                                      or not all(_positive(uid) for uid in users)):
                return
            kind = event["kind"]
            if kind in {"message", "message_refresh", "members_changed"} and not _positive(event.get("group")):
                return
            if kind == "message" and not _positive(event.get("message")):
                return
            if kind == "join_request" and not _positive(event.get("request")):
                return
            if kind == "kick_user" and not _positive(event.get("user")):
                return
            if kind == "kick_session" and (not isinstance(event.get("session"), str)
                                           or len(event["session"]) != 64):
                return
            self._seen[event["id"]] = time.monotonic()
            while len(self._seen) > 8192 or (self._seen and next(iter(self._seen.values())) < time.monotonic()-120):
                self._seen.popitem(last=False)
            await self.deliver(event)
        except (ValueError, TypeError, KeyError):
            return
        except Exception as exc:
            self._warn("delivery", exc)

    async def deliver(self, event):
        if not self.hub:
            return
        kind = event["kind"]
        if kind == "presence":
            try:
                await self._sync_presence()
                self.hub._request_presence()
            except Exception as exc:
                self._warn("presence refresh", exc)
            return
        if kind in {"kick_user", "kick_session"}:
            bindings = [(ws, uid, sid, self.hub._auth_hashes.get(ws))
                        for ws, (uid, sid) in tuple(self.hub.socket_sessions.items())
                        if (uid == event["user"] if kind == "kick_user" else
                            fingerprint("ws_bus_session", sid) == event["session"])]
            if bindings:
                try:
                    targets = await asyncio.to_thread(invalid_sockets, bindings)
                except Exception as exc:
                    self._warn("revocation verification", exc)
                    targets = [ws for ws, *_ in bindings]  # Fail closed on uncertainty.
                await self.hub._disconnect(targets)
            return
        users = event.get("users")
        targets = set(self.hub.conns) if users is None else set(users).intersection(self.hub.conns)
        bindings = [(ws, uid, self.hub.socket_sessions[ws][1], self.hub._auth_hashes.get(ws))
                    for uid in targets for ws in tuple(self.hub.conns.get(uid, ()))
                    if ws in self.hub.socket_sessions]
        if not bindings:
            return
        try:
            resolved = await asyncio.to_thread(resolve_event, event, bindings)
        except Exception as exc:
            self._warn("authorization", exc)
            return
        for ws, payload in resolved:
            await self.hub._send(ws, payload)

    async def send_presence(self, uid, online, sockets):
        bindings = [(ws, uid, self.hub.socket_sessions[ws][1], self.hub._auth_hashes.get(ws))
                    for ws in sockets if ws in self.hub.socket_sessions]
        try:
            resolved = await asyncio.to_thread(resolve_event, {"kind": "presence_snapshot", "online": online}, bindings)
        except Exception as exc:
            self._warn("presence authorization", exc)
            return
        for ws, payload in resolved:
            await self.hub._send(ws, payload)


bus = WebSocketBus()
