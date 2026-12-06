"""Track live browser connections by both account and authenticated session."""
from __future__ import annotations

import asyncio
from fastapi import WebSocket


class Hub:
    def __init__(self) -> None:
        # User index is used for broadcasts and online presence.
        self.conns: dict[int, set[WebSocket]] = {}
        # Session index allows one browser/device session to be revoked without
        # disconnecting the user's other devices.
        self.session_conns: dict[str, set[WebSocket]] = {}
        self.socket_sessions: dict[WebSocket, tuple[int, str]] = {}
        self.presence_filter = None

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

    async def add(self, user_id: int, session_id: str, ws: WebSocket) -> None:
        first = user_id not in self.conns or not self.conns.get(user_id)
        self.conns.setdefault(user_id, set()).add(ws)
        self.session_conns.setdefault(session_id, set()).add(ws)
        self.socket_sessions[ws] = (user_id, session_id)
        if first:
            await self.broadcast_presence()
        else:
            await self._send(ws, {"type": "presence", "online": self._visible_online(user_id)})

    async def remove(self, user_id: int, session_id: str, ws: WebSocket) -> None:
        sockets = self.conns.get(user_id)
        if sockets:
            sockets.discard(ws)
            if not sockets:
                self.conns.pop(user_id, None)
        session_sockets = self.session_conns.get(session_id)
        if session_sockets:
            session_sockets.discard(ws)
            if not session_sockets:
                self.session_conns.pop(session_id, None)
        self.socket_sessions.pop(ws, None)
        # A user remains online while any other valid session/tab is connected.
        if sockets is not None and not sockets:
            await self.broadcast_presence()

    async def broadcast_presence(self) -> None:
        # Presence is recipient-specific because every account controls its own visibility.
        for user_id in list(self.conns):
            await self.send_to_users([user_id], {"type": "presence", "online": self._visible_online(user_id)})

    async def _send(self, ws: WebSocket, payload: dict) -> None:
        try:
            await ws.send_json(payload)
        except Exception:
            pass  # a dead socket is cleaned up by its own receive loop

    async def send_to_users(self, user_ids, payload: dict) -> None:
        targets = [ws for uid in set(user_ids) for ws in list(self.conns.get(uid, ()))]
        await asyncio.gather(*(self._send(ws, payload) for ws in targets))

    async def send_to_all(self, payload: dict) -> None:
        await self.send_to_users(list(self.conns), payload)

    async def _disconnect(self, targets: list[WebSocket]) -> None:
        for ws in targets:
            binding = self.socket_sessions.get(ws)
            if binding:
                await self.remove(binding[0], binding[1], ws)
            try:
                await ws.close(code=1008)
            except Exception:
                pass

    async def kick_session(self, session_id: str) -> None:
        await self._disconnect(list(self.session_conns.get(session_id, ())))

    async def kick_user(self, user_id: int) -> None:
        await self._disconnect(list(self.conns.get(user_id, ())))

    # Backwards-compatible alias for existing administrator account actions.
    async def kick(self, user_id: int) -> None:
        await self.kick_user(user_id)
    async def close_all(self) -> None:
        """Close every remaining WebSocket during application shutdown."""
        targets = list(self.socket_sessions)
        self.conns.clear()
        self.session_conns.clear()
        self.socket_sessions.clear()
        await asyncio.gather(
            *(ws.close(code=1001, reason="Server shutting down") for ws in targets),
            return_exceptions=True,
        )

