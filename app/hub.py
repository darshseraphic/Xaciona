"""Bounded WebSocket connection registry and asynchronous delivery."""
from __future__ import annotations

import asyncio
import secrets
from fastapi import WebSocket

from . import redis_ephemeral
from .rate_limit import fingerprint
from .ws_security import (WS_USER_CONNECTIONS, WS_SESSION_CONNECTIONS,
                          WS_OUTBOUND_QUEUE_SIZE, WS_SEND_TIMEOUT, shared_connections_enabled)


class Hub:
    def __init__(self) -> None:
        self.conns: dict[int, set[WebSocket]] = {}
        self.session_conns: dict[str, set[WebSocket]] = {}
        self.socket_sessions: dict[WebSocket, tuple[int, str]] = {}
        self.presence_filter = None
        self._admission = asyncio.Lock()
        self._queues: dict[WebSocket, asyncio.Queue] = {}
        self._loops: dict[WebSocket, asyncio.AbstractEventLoop] = {}
        self._senders: dict[WebSocket, asyncio.Task] = {}
        self._renewals: dict[WebSocket, asyncio.Task] = {}
        self._leases: dict[WebSocket, tuple[str, str, str]] = {}
        self._closing: set[WebSocket] = set()
        self._close_tasks: set[asyncio.Task] = set()
        self._shutting_down = False

    def _visible_online(self, viewer_id: int) -> list[int]:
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

    async def add(self, user_id: int, session_id: str, ws: WebSocket) -> bool:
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
                if not await self._lease("acquire", lease):
                    return False
            first = not self.conns.get(user_id)
            self.conns.setdefault(user_id, set()).add(ws)
            self.session_conns.setdefault(session_id, set()).add(ws)
            self.socket_sessions[ws] = (user_id, session_id)
            self._loops[ws] = asyncio.get_running_loop()
            self._queues[ws] = asyncio.Queue(maxsize=WS_OUTBOUND_QUEUE_SIZE)
            self._senders[ws] = asyncio.create_task(self._sender(ws))
            if lease:
                self._leases[ws] = lease
                self._renewals[ws] = asyncio.create_task(self._renew(ws, lease))
        if first:
            await self.broadcast_presence()
        else:
            await self._send(ws, {"type": "presence", "online": self._visible_online(user_id)})
        return True

    async def _renew(self, ws, lease):
        try:
            while True:
                await asyncio.sleep(20)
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
                payload = await queue.get()
                await asyncio.wait_for(ws.send_json(payload), WS_SEND_TIMEOUT)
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
        binding = self.socket_sessions.get(ws)
        if binding:
            await self.remove(*binding, ws)
            try:
                await asyncio.wait_for(ws.close(code=1013, reason="Connection overloaded"), WS_SEND_TIMEOUT)
            except Exception:
                pass

    async def remove(self, user_id: int, session_id: str, ws: WebSocket) -> None:
        if self.socket_sessions.get(ws) != (user_id, session_id):
            return
        self.socket_sessions.pop(ws, None)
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
        self._loops.pop(ws, None)
        self._closing.discard(ws)
        tasks = [self._senders.pop(ws, None), self._renewals.pop(ws, None)]
        for task in tasks:
            if task and task is not asyncio.current_task():
                task.cancel()
        await asyncio.gather(*(t for t in tasks if t and t is not asyncio.current_task()), return_exceptions=True)
        lease = self._leases.pop(ws, None)
        if lease:
            await self._lease("release", lease)
        if sockets is not None and not sockets and not self._shutting_down:
            await self.broadcast_presence()

    async def broadcast_presence(self) -> None:
        for user_id in list(self.conns):
            await self.send_to_users([user_id], {"type": "presence", "online": self._visible_online(user_id)})

    async def _send(self, ws: WebSocket, payload: dict) -> None:
        loop = self._loops.get(ws)
        if loop and loop is not asyncio.get_running_loop():
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._enqueue, ws, payload)
            return
        self._enqueue(ws, payload)

    def _enqueue(self, ws, payload):
        queue = self._queues.get(ws)
        if queue is None or ws in self._closing:
            return
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            self._schedule_close(ws)

    async def send_to_users(self, user_ids, payload: dict) -> None:
        targets = [ws for uid in set(user_ids) for ws in tuple(self.conns.get(uid, ()))]
        for ws in targets:
            await self._send(ws, payload)

    async def send_to_all(self, payload: dict) -> None:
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
        binding = self.socket_sessions.get(ws)
        if binding:
            await self.remove(*binding, ws)
            try:
                async with asyncio.timeout(WS_SEND_TIMEOUT):
                    await ws.close(code=1008)
            except Exception:
                pass

    async def kick_session(self, session_id: str) -> None:
        await self._disconnect(list(self.session_conns.get(session_id, ())))

    async def kick_user(self, user_id: int) -> None:
        await self._disconnect(list(self.conns.get(user_id, ())))

    async def kick(self, user_id: int) -> None:
        await self.kick_user(user_id)

    async def close_all(self) -> None:
        self._shutting_down = True
        targets = list(self.socket_sessions.items())
        for ws, binding in targets:
            await self._on_owner_loop(ws, self._shutdown_one(ws, binding))
        if self._close_tasks:
            await asyncio.gather(*tuple(self._close_tasks), return_exceptions=True)
        self._shutting_down = False

    async def _shutdown_one(self, ws, binding):
        await self.remove(*binding, ws)
        try:
            await asyncio.wait_for(ws.close(code=1001, reason="Server shutting down"), WS_SEND_TIMEOUT)
        except Exception:
            pass
