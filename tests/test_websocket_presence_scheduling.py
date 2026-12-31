"""Presence database work must leave the WebSocket event loop available."""
import asyncio
import json
import threading

from app.hub import Hub


class Socket:
    def __init__(self):
        self.messages = []

    async def send_text(self, payload):
        self.messages.append(json.loads(payload))

    async def close(self, code=1000, reason=None):
        pass


def test_presence_checks_do_not_block_loop_and_keep_latest_membership(monkeypatch):
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)
    started, release = threading.Event(), threading.Event()
    filter_threads = []

    async def scenario():
        hub = Hub()
        first, second = Socket(), Socket()
        assert await hub.add(1, "first", first)

        def visibility(viewer, online):
            filter_threads.append(threading.get_ident())
            started.set()
            assert release.wait(5)
            return [uid for uid in online if uid == viewer]

        hub.presence_filter = visibility
        pending = asyncio.create_task(hub.broadcast_presence())
        assert await asyncio.to_thread(started.wait, 5)
        # A second broadcast while the filter is blocked must not block the
        # event loop, and the eventual result must use the latest membership.
        another = asyncio.create_task(hub.broadcast_presence())
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(pending, another)
        assert filter_threads and all(t != threading.get_ident() for t in filter_threads)
        assert await hub.add(2, "second", second)
        await asyncio.sleep(0)
        assert all(2 not in message["online"] for message in first.messages
                   if message["type"] == "presence")
        await hub.close_all()
        assert hub._presence_task is None

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_new_socket_does_not_receive_a_stale_presence_broadcast(monkeypatch):
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)
    started, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    calls = 0

    def visibility(viewer, online):
        nonlocal calls
        with lock:
            calls += 1
            first = calls == 1
        if first:
            started.set()
            assert release.wait(5)
        return online

    async def scenario():
        hub = Hub()
        first, second = Socket(), Socket()
        assert await hub.add(1, "session", first)
        hub.presence_filter = visibility
        broadcast = hub._presence_task
        assert broadcast is not None
        assert await asyncio.to_thread(started.wait, 5)
        assert await hub.add(1, "session", second)
        release.set()
        await broadcast
        await asyncio.sleep(0)
        assert len(second.messages) == 1
        await hub.close_all()

    try:
        asyncio.run(scenario())
    finally:
        release.set()
