"""Keeps track of connected browsers and pushes live events to them."""
import asyncio
from fastapi import WebSocket


class Hub:
    def __init__(self) -> None:
        self.conns: dict[int, set[WebSocket]] = {}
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
        return sorted(self.conns)

    async def add(self, user_id: int, ws: WebSocket) -> None:
        first = user_id not in self.conns
        self.conns.setdefault(user_id, set()).add(ws)
        if first:
            await self.broadcast_presence()
        else:
            await self._send(ws, {"type": "presence", "online": self._visible_online(user_id)})

    async def remove(self, user_id: int, ws: WebSocket) -> None:
        sockets = self.conns.get(user_id)
        if not sockets:
            return
        sockets.discard(ws)
        if not sockets:
            del self.conns[user_id]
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

    async def kick(self, user_id: int) -> None:
        for ws in list(self.conns.get(user_id, ())):
            try:
                await ws.close(code=1008)
            except Exception:
                pass
