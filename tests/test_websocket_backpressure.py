"""Connection lifecycle and bounded delivery tests using isolated sockets."""
import asyncio
import json
import threading

import pytest

from app.hub import Hub
from app.ws_security import WS_OUTBOUND_QUEUE_SIZE


class Socket:
    def __init__(self, blocked=False, fails=False):
        self.gate = asyncio.Event()
        if not blocked:
            self.gate.set()
        self.started = asyncio.Event()
        self.sent = []
        self.closed = []
        self.fails = fails

    async def send_text(self, text):
        self.started.set()
        await self.gate.wait()
        if self.fails:
            raise OSError("synthetic send failure")
        self.sent.append(json.loads(text))

    async def close(self, code=1000, reason=None):
        self.closed.append(code)


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(poll(), 3)


def test_fifo_queue_and_byte_budget(monkeypatch):
    import app.hub as module
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)
    monkeypatch.setattr(module, "WS_OUTBOUND_QUEUE_BYTES", 256)

    async def scenario():
        hub = Hub()
        slow, fast = Socket(blocked=True), Socket()
        await hub.add(1, "a", slow)
        await hub.add(2, "b", fast)
        await asyncio.wait_for(slow.started.wait(), 3)
        assert hub._queues[slow].maxsize == WS_OUTBOUND_QUEUE_SIZE == 100
        for i in range(5):
            await hub.send_to_users([2], {"i": i})
        await until(lambda: len(fast.sent) >= 5)
        assert [x["i"] for x in fast.sent if "i" in x] == list(range(5))
        # UTF-8 bytes and the in-flight send both count against the budget.
        await hub.send_to_users([1], {"text": "é" * 120})
        await until(lambda: bool(slow.closed))
        assert slow.closed == [1013]
        assert slow not in hub._queues and slow not in hub._senders
        assert slow not in hub._queued_bytes and slow not in hub.socket_sessions
        await hub.send_to_users([2], {"healthy": True})
        await until(lambda: {"healthy": True} in fast.sent)
        await hub.close_all()
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["timeout", "exception", "full"])
def test_slow_sender_cleanup_isolated(failure, monkeypatch):
    import app.hub as module
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)
    monkeypatch.setattr(module, "WS_SEND_TIMEOUT", 0.1 if failure == "timeout" else 5)

    async def scenario():
        hub = Hub()
        slow = Socket(blocked=failure != "exception", fails=failure == "exception")
        fast = Socket()
        await hub.add(1, "a", slow)
        await hub.add(2, "b", fast)
        if failure == "full":
            await asyncio.wait_for(slow.started.wait(), 3)
            for i in range(101):
                await hub.send_to_users([1], {"i": i})
        await hub.send_to_users([2], {"healthy": True})
        await until(lambda: bool(slow.closed) and {"healthy": True} in fast.sent)
        assert slow.closed == [1013]
        assert slow not in hub._queues and slow not in hub._senders
        assert slow not in hub._renewals and slow not in hub._leases
        await hub.remove(1, "a", slow)
        await hub.close_all()
        assert not hub._senders and not hub._cleanup_tasks
    asyncio.run(scenario())


def test_cancelled_admission_releases_reservation(monkeypatch):
    import app.hub as module
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    started, resume = threading.Event(), threading.Event()
    operations = []

    def lease(operation, *args):
        operations.append(operation)
        if operation == "acquire":
            started.set()
            assert resume.wait(5)
        return True

    monkeypatch.setattr(module.redis_ephemeral, "websocket_lease", lease)
    monkeypatch.setattr(module, "fingerprint", lambda scope, value: "a" * 64)

    async def scenario():
        hub, ws = Hub(), Socket()
        task = asyncio.create_task(hub.add(1, "session", ws))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert operations == ["acquire", "release"]
        assert not hub.socket_sessions and not hub._senders
    try:
        asyncio.run(scenario())
    finally:
        resume.set()


def test_cancelled_removal_finishes_lease_release(monkeypatch):
    import app.hub as module
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    started, resume = threading.Event(), threading.Event()
    released = threading.Event()

    def lease(operation, *args):
        if operation == "release":
            started.set()
            assert resume.wait(5)
            released.set()
        return True

    monkeypatch.setattr(module.redis_ephemeral, "websocket_lease", lease)
    monkeypatch.setattr(module, "fingerprint", lambda scope, value: "a" * 64)

    async def scenario():
        hub, ws = Hub(), Socket()
        assert await hub.add(1, "session", ws)
        task = asyncio.create_task(hub.remove(1, "session", ws))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        resume.set()
        await until(released.is_set)
        await hub.close_all()
        assert not hub._cleanup_tasks and not hub.socket_sessions
    try:
        asyncio.run(scenario())
    finally:
        resume.set()


def test_failed_lease_renewal_disconnects_and_releases(monkeypatch):
    import app.hub as module
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    monkeypatch.setattr(module, "WS_LEASE_RENEW_SECONDS", 0.01)
    monkeypatch.setattr(module, "fingerprint", lambda scope, value: "a" * 64)
    operations = []

    def lease(operation, *args):
        operations.append(operation)
        return operation != "renew"

    monkeypatch.setattr(module.redis_ephemeral, "websocket_lease", lease)

    async def scenario():
        hub, ws = Hub(), Socket()
        assert await hub.add(1, "session", ws)
        await until(lambda: bool(ws.closed))
        assert ws.closed == [1013]
        assert operations == ["acquire", "renew", "release"]
        assert not hub.socket_sessions and not hub._renewals and not hub._leases
        await hub.close_all()
    asyncio.run(scenario())


def test_handshake_failure_releases_reservation(monkeypatch):
    import app.hub as module
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    monkeypatch.setattr(module, "fingerprint", lambda scope, value: "a" * 64)
    operations = []

    def lease(operation, *args):
        operations.append(operation)
        return True

    monkeypatch.setattr(module.redis_ephemeral, "websocket_lease", lease)

    class FailedHandshake(Socket):
        async def accept(self):
            assert operations == ["acquire"]
            raise OSError("synthetic handshake failure")

    async def scenario():
        hub = Hub()
        with pytest.raises(OSError):
            await hub.add(1, "session", FailedHandshake(), accept=True)
        assert operations == ["acquire", "release"]
        assert not hub.socket_sessions and not hub._senders and not hub._leases
        await hub.close_all()
    asyncio.run(scenario())


def test_denied_admission_never_accepts_handshake(monkeypatch):
    import app.hub as module
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    monkeypatch.setattr(module, "fingerprint", lambda scope, value: "a" * 64)
    monkeypatch.setattr(module.redis_ephemeral, "websocket_lease", lambda *args: False)

    class RejectedHandshake(Socket):
        async def accept(self):
            pytest.fail("Denied connection was accepted")

    async def scenario():
        hub = Hub()
        assert not await hub.add(1, "session", RejectedHandshake(), accept=True)
        assert not hub.socket_sessions
    asyncio.run(scenario())
