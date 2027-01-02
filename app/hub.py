"""Bounded WebSocket connection registry and asynchronous delivery."""
from __future__ import annotations

import asyncio
import json
import secrets
from fastapi import WebSocket

from . import redis_ephemeral
from .rate_limit import fingerprint
from .ws_security import (WS_USER_CONNECTIONS, WS_SESSION_CONNECTIONS,
                          WS_OUTBOUND_QUEUE_SIZE, WS_OUTBOUND_QUEUE_BYTES, WS_SEND_TIMEOUT,
                          shared_connections_enabled)
from .ws_bus import bus

WS_LEASE_RENEW_SECONDS = 20

class Hub:
    def __init__(self) -> None:
        self.conns: dict[int, set[WebSocket]] = {}
        self.session_conns: dict[str, set[WebSocket]] = {}
        self.socket_sessions: dict[WebSocket, tuple[int, str]] = {}
        self._auth_hashes = {}
        self.presence_filter = None
        self._admission = asyncio.Lock()
        self._queues: dict[WebSocket, asyncio.Queue] = {}
        self._queued_bytes: dict[WebSocket, int] = {}
        self._loops: dict[WebSocket, asyncio.AbstractEventLoop] = {}
        self._senders: dict[WebSocket, asyncio.Task] = {}
        self._renewals: dict[WebSocket, asyncio.Task] = {}
        self._leases: dict[WebSocket, tuple[str, str, str]] = {}
        self._closing: set[WebSocket] = set()
        self._close_tasks: set[asyncio.Task] = set()
        self._cleanup_tasks: set[asyncio.Task] = set()
        self._presence_task: asyncio.Task | None = None
        self._presence_dirty = False
        self._shutting_down = False

    def _visible_online(self, viewer_id: int, online=None) -> list[int]:
        if online is None:
            online = self.online_ids()
        if self.presence_filter:
            try:
                return self.presence_filter(viewer_id, online)
            except Exception:
                return []
        return online

    def online_ids(self) -> list[int]:
        return sorted(uid for uid, sockets in self.conns.items() if sockets)

    async def _lease(self, operation, lease):
        return await asyncio.to_thread(redis_ephemeral.websocket_lease, operation, *lease,
                                       WS_USER_CONNECTIONS, WS_SESSION_CONNECTIONS)

    async def _acquire_lease(self, lease):
        # Cancelling to_thread cannot stop a Redis command already in flight.
        # Observe its result and release any reservation before propagating.
        task = asyncio.create_task(self._lease("acquire", lease))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if await task:
                await self._release_reservation(lease)
            raise

    async def _release_reservation(self, lease):
        cleanup = asyncio.create_task(self._lease("release", lease))
        self._cleanup_tasks.add(cleanup)
        cleanup.add_done_callback(self._cleanup_tasks.discard)
        await asyncio.shield(cleanup)

    async def add(self, user_id: int, session_id: str, ws: WebSocket, *, accept=False, token_hash=None) -> bool:
        # Check and register under one lock, including the optional shared lease.
        async with self._admission:
            if (self._shutting_down or ws in self.socket_sessions or
                    len(self.conns.get(user_id, ())) >= WS_USER_CONNECTIONS or
                    len(self.session_conns.get(session_id, ())) >= WS_SESSION_CONNECTIONS):
                return False
            lease = None
            if shared_connections_enabled():
                lease = (fingerprint("ws_connection_user", str(user_id)),
                         fingerprint("ws_connection_session", session_id), secrets.token_hex(16))
                if not await self._acquire_lease(lease):
                    return False
            if accept:
                try:
                    await ws.accept()
                except BaseException:
                    if lease:
                        await self._release_reservation(lease)
                    raise
            first = not self.conns.get(user_id)
            self.conns.setdefault(user_id, set()).add(ws)
            self.session_conns.setdefault(session_id, set()).add(ws)
            self.socket_sessions[ws] = (user_id, session_id)
            if token_hash:
                self._auth_hashes[ws] = token_hash
            self._loops[ws] = asyncio.get_running_loop()
            self._queues[ws] = asyncio.Queue(maxsize=WS_OUTBOUND_QUEUE_SIZE)
            self._queued_bytes[ws] = 0
            self._senders[ws] = asyncio.create_task(self._sender(ws))
            if lease:
                self._leases[ws] = lease
                self._renewals[ws] = asyncio.create_task(self._renew(ws, lease))
        try:
            if bus.hub is self:
                try:
                    await bus._sync_presence()
                except Exception as exc:
                    bus._warn("initial presence", exc)
                bus.request_presence()
            if first or bus.hub is self:
                self._request_presence()
            else:
                online = bus.online if bus.hub is self and bus.online is not None else self.online_ids()
                visible = await asyncio.to_thread(self._visible_online, user_id, online)
                await self._send(ws, {"type": "presence", "online": visible})
        except BaseException:
            await self.remove(user_id, session_id, ws)
            raise
        return True

    async def _renew(self, ws, lease):
        try:
            while True:
                await asyncio.sleep(WS_LEASE_RENEW_SECONDS)
                if not await self._lease("renew", lease):
                    self._schedule_close(ws)
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            self._schedule_close(ws)

    async def _sender(self, ws):
        try:
            queue = self._queues[ws]
            while True:
                payload, size = await queue.get()
                try:
                    await asyncio.wait_for(ws.send_text(payload), WS_SEND_TIMEOUT)
                finally:
                    if ws in self._queued_bytes:
                        self._queued_bytes[ws] -= size
        except asyncio.CancelledError:
            raise
        except Exception:
            self._schedule_close(ws)

    def _schedule_close(self, ws):
        if ws not in self.socket_sessions or ws in self._closing:
            return
        self._closing.add(ws)
        task = asyncio.create_task(self._close_slow(ws))
        self._close_tasks.add(task)
        task.add_done_callback(self._close_tasks.discard)

    async def _close_slow(self, ws):
        await self.disconnect(ws, code=1013, reason="Connection overloaded")

    async def disconnect(self, ws, *, code=1000, reason=None):
        """Stop the sender before issuing a close, and release the lease."""
        binding = self.socket_sessions.get(ws)
        if binding:
            self._closing.add(ws)
            await self.remove(*binding, ws)
            try:
                async with asyncio.timeout(WS_SEND_TIMEOUT):
                    if code == 1008 and reason is None:
                        # Revocation must not expose a user-facing reason.
                        await ws.close(code=1008)
                    else:
                        await ws.close(code, reason)
            except Exception:
                pass

    async def remove(self, user_id: int, session_id: str, ws: WebSocket) -> None:
        if self.socket_sessions.get(ws) != (user_id, session_id):
            return
        self.socket_sessions.pop(ws, None)
        self._auth_hashes.pop(ws, None)
        sockets = self.conns.get(user_id)
        if sockets is not None:
            sockets.discard(ws)
            if not sockets:
                self.conns.pop(user_id, None)
        session_sockets = self.session_conns.get(session_id)
        if session_sockets is not None:
            session_sockets.discard(ws)
            if not session_sockets:
                self.session_conns.pop(session_id, None)
        self._queues.pop(ws, None)
        self._queued_bytes.pop(ws, None)
        self._loops.pop(ws, None)
        self._closing.discard(ws)
        if bus.hub is self:
            bus.request_presence()
        tasks = [self._senders.pop(ws, None), self._renewals.pop(ws, None)]
        lease = self._leases.pop(ws, None)
        for task in tasks:
            if task and task is not asyncio.current_task():
                task.cancel()
        current = asyncio.current_task()

        async def finish():
            try:
                await asyncio.gather(*(t for t in tasks if t and t is not current), return_exceptions=True)
            finally:
                if lease:
                    await self._lease("release", lease)
            if sockets is not None and not sockets and not self._shutting_down:
                self._request_presence()

        cleanup = asyncio.create_task(finish())
        self._cleanup_tasks.add(cleanup)
        cleanup.add_done_callback(self._cleanup_tasks.discard)
        await asyncio.shield(cleanup)

    def _request_presence(self) -> asyncio.Task:
        # Visibility checks use the database. Coalesce concurrent changes and
        # keep those checks off the event loop so lease renewal and senders run.
        self._presence_dirty = True
        task = self._presence_task
        if task is None or task.done():
            task = self._presence_task = asyncio.create_task(self._broadcast_presence())
            task.add_done_callback(self._presence_finished)
        return task

    def _presence_finished(self, task):
        if self._presence_task is task:
            self._presence_task = None
        if not task.cancelled():
            task.exception()  # Retrieve failures even when no caller awaits it.

    async def broadcast_presence(self) -> None:
        if bus.hub is self:
            bus.request_presence()
        await asyncio.shield(self._request_presence())

    async def _broadcast_presence(self) -> None:
        while self._presence_dirty and not self._shutting_down:
            self._presence_dirty = False
            online = bus.online if bus.hub is self and bus.online is not None else self.online_ids()
            # A socket added while a visibility query is running receives its
            # own initial presence. Do not deliver an older broadcast to it.
            targets = {uid: tuple(sockets) for uid, sockets in self.conns.items()}
            for user_id in targets:
                visible = await asyncio.to_thread(self._visible_online, user_id, online)
                if self._presence_dirty or self._shutting_down:
                    break
                if bus.hub is self:
                    await bus.send_presence(user_id, visible, targets[user_id])
                    continue
                text, size = self._encode({"type": "presence", "online": visible})
                for ws in targets[user_id]:
                    await self._send_encoded(ws, text, size)

    async def _send(self, ws: WebSocket, payload: dict) -> None:
        await self._send_encoded(ws, *self._encode(payload))

    @staticmethod
    def _encode(payload):
        # Serialize once per broadcast; account for UTF-8 wire bytes, including
        # the in-flight message until its send completes.
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return text, len(text.encode("utf-8"))

    async def _send_encoded(self, ws, text, size):
        loop = self._loops.get(ws)
        if loop and loop is not asyncio.get_running_loop():
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._enqueue, ws, text, size)
            return
        self._enqueue(ws, text, size)

    def _enqueue(self, ws, text, size):
        queue = self._queues.get(ws)
        if queue is None or ws in self._closing:
            return
        if self._queued_bytes[ws] + size > WS_OUTBOUND_QUEUE_BYTES:
            self._schedule_close(ws)
            return
        try:
            queue.put_nowait((text, size))
            self._queued_bytes[ws] += size
        except asyncio.QueueFull:
            self._schedule_close(ws)

    async def send_to_users(self, user_ids, payload: dict) -> None:
        if bus.hub is self:
            await bus.notify(user_ids, payload)
            return
        targets = [ws for uid in set(user_ids) for ws in tuple(self.conns.get(uid, ()))]
        if not targets:
            return
        text, size = self._encode(payload)
        for ws in targets:
            await self._send_encoded(ws, text, size)

    async def send_to_all(self, payload: dict) -> None:
        if bus.hub is self:
            await bus.notify(None, payload)
            return
        await self.send_to_users(list(self.conns), payload)

    async def _disconnect(self, targets: list[WebSocket]) -> None:
        for ws in targets:
            await self._on_owner_loop(ws, self._disconnect_one(ws))

    async def _on_owner_loop(self, ws, coroutine):
        loop = self._loops.get(ws)
        if loop and loop is not asyncio.get_running_loop() and not loop.is_closed():
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coroutine, loop))
        return await coroutine

    async def _disconnect_one(self, ws):
        await self.disconnect(ws, code=1008)

    async def kick_session(self, session_id: str) -> None:
        await self._disconnect(list(self.session_conns.get(session_id, ())))
        if bus.hub is self:
            await bus.publish({"kind": "kick_session", "session": fingerprint("ws_bus_session", session_id)})

    async def kick_user(self, user_id: int) -> None:
        await self._disconnect(list(self.conns.get(user_id, ())))
        if bus.hub is self:
            await bus.publish({"kind": "kick_user", "user": user_id})

    async def kick(self, user_id: int) -> None:
        await self.kick_user(user_id)

    async def close_all(self) -> None:
        async with self._admission:
            self._shutting_down = True
            targets = list(self.socket_sessions.items())
        for ws, binding in targets:
            await self._on_owner_loop(ws, self._shutdown_one(ws, binding))
        if self._close_tasks:
            await asyncio.gather(*tuple(self._close_tasks), return_exceptions=True)
        if self._cleanup_tasks:
            await asyncio.gather(*tuple(self._cleanup_tasks), return_exceptions=True)
        if self._presence_task:
            self._presence_task.cancel()
            await asyncio.gather(self._presence_task, return_exceptions=True)
            self._presence_task = None
        self._presence_dirty = False
        self._shutting_down = False

    async def _shutdown_one(self, ws, binding):
        await self.disconnect(ws, code=1001, reason="Server shutting down")
