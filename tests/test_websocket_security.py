"""WebSocket resource controls, exercised with isolated test accounts and sockets."""
import asyncio
import json
from contextlib import ExitStack
import socket
import threading
import time
from uuid import uuid4

import pytest
import uvicorn
from starlette.websockets import WebSocketDisconnect

from app.hub import Hub
from app.rate_limit import consume_request_budgets, fingerprint
from app.db import db
from app.ws_security import TokenBucket, WS_MAX_MESSAGE_BYTES, validate_worker_configuration
from tests.helpers import TestClient, app, _next


class Socket:
    def __init__(self, slow=False):
        self.sent = []
        self.closed = None
        self.gate = asyncio.Event()
        if not slow:
            self.gate.set()

    async def send_text(self, payload):
        await self.gate.wait()
        self.sent.append(json.loads(payload))

    async def close(self, code=1000, reason=None):
        self.closed = code


def test_token_buckets_refill_and_reject_bursts():
    now = [0.0]
    bucket = TokenBucket(2, 10, clock=lambda: now[0])
    assert bucket.consume() and bucket.consume() and not bucket.consume()
    now[0] = 5
    assert bucket.consume() and not bucket.consume()
    now[0] = 3
    assert not bucket.consume()


def test_concurrent_admission_and_cleanup(monkeypatch):
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)

    async def scenario():
        hub = Hub()
        sockets = [Socket() for _ in range(12)]
        admitted = await asyncio.gather(*(hub.add(1, "a" if i < 6 else "b", ws)
                                          for i, ws in enumerate(sockets)))
        assert sum(admitted) == 5
        assert len(hub.session_conns["a"]) == 3
        assert len(hub.session_conns["b"]) == 2
        first = next(iter(hub.session_conns["a"]))
        await hub.remove(1, "a", first)
        replacement = Socket()
        assert await hub.add(1, "a", replacement)
        await hub.kick_session("a")
        assert "a" not in hub.session_conns
        assert len(hub.conns[1]) == 2
        await hub.close_all()
        assert not hub.socket_sessions and not hub._senders and not hub._queues

    asyncio.run(scenario())


def test_slow_consumer_is_disconnected_without_blocking_others(monkeypatch):
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)

    async def scenario():
        hub = Hub()
        slow, fast = Socket(slow=True), Socket()
        await hub.add(1, "a", slow)
        await hub.add(2, "b", fast)
        await asyncio.sleep(0)
        for i in range(110):
            await hub.send_to_users([1], {"type": "message", "index": i})
        await hub.send_to_users([2], {"type": "marker"})
        await asyncio.sleep(0.05)
        assert slow.closed == 1013
        assert slow not in hub.socket_sessions
        assert {"type": "marker"} in fast.sent
        await hub.close_all()

    asyncio.run(scenario())


def test_shared_mode_fails_closed_on_redis_outage(monkeypatch):
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    with pytest.raises(RuntimeError, match="available Redis"):
        validate_worker_configuration(False)
    validate_worker_configuration(True)
    monkeypatch.setattr("app.redis_ephemeral.websocket_lease", lambda *args: False)

    async def scenario():
        hub = Hub()
        assert not await hub.add(1, "a", Socket())
        assert not hub.socket_sessions

    asyncio.run(scenario())


def test_shared_mode_required_for_multiple_workers(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.delenv("XACIONA_WS_SHARED_CONNECTIONS", raising=False)
    with pytest.raises(RuntimeError, match="Multiple workers"):
        validate_worker_configuration(True)


def test_persistent_budgets_are_atomic_across_sessions(admin, monkeypatch):
    from types import SimpleNamespace
    import app.rate_limit as rate_limit
    # Keep the token refill boundary fixed while checking atomic consumption.
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: 1_800_000_000))
    user, session_a, session_b = (uuid4().hex for _ in range(3))
    def consume(session):
        return consume_request_budgets((("websocket_send_user", user),
                                        ("websocket_send_session", session)))
    assert [consume(session_a) for _ in range(6)] == [0] * 6
    assert consume(session_a) > 0
    assert [consume(session_b) for _ in range(4)] == [0] * 4
    assert consume(session_b) > 0
    key = fingerprint("websocket_send_session", session_b)
    with db() as conn:
        row = conn.execute("SELECT tokens FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                           ("websocket_send_session", key)).fetchone()
    assert row["tokens"] >= 2  # A user denial did not consume the session bucket.


def test_authenticated_flood_is_not_stored(admin, monkeypatch):
    from types import SimpleNamespace
    from app import rate_limit
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: 1_800_000_000))
    group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookie) as ws:
            for i in range(6):
                ws.send_json({"type": "send", "group_id": group["id"], "body": f"ws-security-{i}"})
                _next(ws, "message")
            ws.send_json({"type": "send", "group_id": group["id"], "body": "ws-security-rejected"})
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1013
    with db() as conn:
        assert not conn.execute("SELECT 1 FROM messages WHERE body=?", ("ws-security-rejected",)).fetchone()


def test_heartbeat_flood_is_throttled(admin):
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookie) as ws:
            for _ in range(2):
                ws.send_json({"type": "ping"})
                _next(ws, "pong")
            for _ in range(3):
                ws.send_json({"type": "ping"})
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1013


def test_session_connection_limit_releases_slot(admin):
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client, ExitStack() as stack:
        sockets = [stack.enter_context(client.websocket_connect("/ws", headers=cookie)) for _ in range(3)]
        # A rejected admission closes before the upgrade completes.
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws", headers=cookie):
                pass
        assert exc.value.code == 1008
        sockets[0].close()
        # The server's disconnect cleanup can finish after the client close.
        deadline = time.monotonic() + 5
        while True:
            from app.main import hub
            if sum(map(len, hub.session_conns.values())) < 3:
                break
            assert time.monotonic() < deadline
            time.sleep(0.01)
        with client.websocket_connect("/ws", headers=cookie) as replacement:
            replacement.send_json({"type": "ping"})
            _next(replacement, "pong")


def test_unknown_events_cannot_bypass_frame_budget(admin, monkeypatch):
    from app.routes import websocket
    monkeypatch.setattr(websocket, "TokenBucket", lambda capacity, period: TokenBucket(3, 60))
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookie) as ws:
            for _ in range(4):
                ws.send_json({"type": "unknown"})
            with pytest.raises(WebSocketDisconnect) as exc:
                while True:
                    ws.receive_json()
            assert exc.value.code == 1013


@pytest.mark.parametrize("payload", ["x" * (WS_MAX_MESSAGE_BYTES + 1),
    "é" * (WS_MAX_MESSAGE_BYTES // 2 + 1),
    json.dumps({"type": "send", "body": "oversized-app-probe",
                "padding": "x" * WS_MAX_MESSAGE_BYTES})])
def test_application_rejects_oversized_before_processing(admin, monkeypatch, payload):
    from app.routes import websocket
    monkeypatch.setattr(websocket, "_process_send", lambda *args: pytest.fail("oversized send processed"))
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookie) as ws:
            ws.send_text(payload)
            with pytest.raises(WebSocketDisconnect) as exc:
                while True:
                    ws.receive_json()
            assert exc.value.code == 1009


def test_slow_disconnect_can_recover_persisted_history(admin):
    from app.main import hub
    group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookie) as receiver:
            async def disconnect_receiver():
                ws = next(iter(hub.socket_sessions))
                await hub.disconnect(ws, code=1013, reason="Connection overloaded")
            client.portal.call(disconnect_receiver)
            with pytest.raises(WebSocketDisconnect) as exc:
                while True:
                    receiver.receive_json()
            assert exc.value.code == 1013
        with client.websocket_connect("/ws", headers=cookie) as sender:
            sender.send_json({"type": "send", "group_id": group["id"], "body": "history-recovery-probe"})
            message = _next(sender, "message")["message"]
        with client.websocket_connect("/ws", headers=cookie) as receiver:
            receiver.send_json({"type": "ping"})
            _next(receiver, "pong")
            history = admin.get(f"/api/groups/{group['id']}/messages?limit=50").json()
            assert any(m["id"] == message["id"] and m["body"] == "history-recovery-probe"
                       for m in history["messages"])


def test_real_transport_rejects_oversized_message(admin):
    from websockets.sync.client import connect
    from websockets.exceptions import ConnectionClosed
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", ws="websockets",
        ws_max_size=WS_MAX_MESSAGE_BYTES, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started
        cookies = "; ".join(f"{name}={admin.cookies.get(name)}" for name in ("oc_session", "oc_csrf"))
        def connection():
            return connect(f"ws://127.0.0.1:{port}/ws", origin=f"http://127.0.0.1:{port}",
                           additional_headers={"Cookie": cookies}, open_timeout=10)

        # Exactly 32 KiB, including the JSON envelope and multibyte text.
        prefix, suffix = '{"type":"unknown","padding":"', '"}'
        remaining = WS_MAX_MESSAGE_BYTES - len((prefix + suffix).encode())
        boundary = prefix + "é" * (remaining // 2) + "x" * (remaining % 2) + suffix
        assert len(boundary.encode()) == WS_MAX_MESSAGE_BYTES
        with connection() as ws:
            ws.send(boundary)
            ws.send('{"type":"ping"}')
            while json.loads(ws.recv(timeout=10)).get("type") != "pong":
                pass

        group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
        oversized_send = json.dumps({"type": "send", "group_id": group["id"],
                                     "body": "oversized-transport-probe",
                                     "padding": "é" * WS_MAX_MESSAGE_BYTES}, ensure_ascii=False)
        for payload in ("x" * (WS_MAX_MESSAGE_BYTES + 1), boundary + "é", oversized_send):
            with connection() as ws:
                ws.send(payload)
                with pytest.raises(ConnectionClosed) as exc:
                    while True:
                        ws.recv(timeout=10)
                assert exc.value.rcvd.code == 1009
        with db() as conn:
            assert not conn.execute("SELECT 1 FROM messages WHERE body=?",
                                    ("oversized-transport-probe",)).fetchone()
    finally:
        server.should_exit = True
        thread.join(15)
        listener.close()
        assert not thread.is_alive()
