"""Persistent and connection-local WebSocket quota regression tests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
import time
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

from app.db import db
from app.rate_limit import consume_request_budgets, fingerprint
from app.ws_security import TokenBucket
from tests.helpers import TestClient, app, _next, PW


def test_message_bursts_refill_and_atomic_denial(admin):
    user, first, second = (uuid4().hex for _ in range(3))
    start = 1_800_000_000

    def consume(session, timestamp=start):
        return consume_request_budgets(
            (("websocket_send_user", user), ("websocket_send_session", session)),
            timestamp=timestamp,
        )

    assert [consume(first) for _ in range(6)] == [0] * 6
    assert consume(first) == 2
    assert consume(first, start + 1) == 1
    assert [consume(second) for _ in range(4)] == [0] * 4
    assert consume(second) == 1
    # Denial by the user bucket leaves the second session's two tokens intact.
    with db() as conn:
        row = conn.execute(
            "SELECT tokens FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
            ("websocket_send_session", fingerprint("websocket_send_session", second)),
        ).fetchone()
        assert row["tokens"] == 2
        assert not conn.execute(
            "SELECT 1 FROM rate_limit_buckets WHERE key_hash IN (?,?)", (user, second)
        ).fetchone()
        assert conn.execute(
            "SELECT 1 FROM security_events WHERE scope=? AND event_type=?",
            ("websocket_send_user", "request_throttled"),
        ).fetchone()
    assert consume(second, start + 1) == 0
    assert consume(first, start + 2) == 0


def test_concurrent_message_budgets_share_user_and_session(admin):
    user, first, second = (uuid4().hex for _ in range(3))

    def consume(index):
        session = first if index % 2 else second
        return session, consume_request_budgets(
            (("websocket_send_user", user), ("websocket_send_session", session)),
            timestamp=1_800_000_000,
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(consume, range(30)))
    assert sum(retry == 0 for _, retry in results) == 10
    assert all(sum(s == session and retry == 0 for s, retry in results) <= 6
               for session in (first, second))
    assert all(retry >= 0 for _, retry in results)


@pytest.mark.parametrize("capacity,period", [(20, 10), (2, 12)])
def test_connection_budgets_use_monotonic_refill(capacity, period):
    clock = [0.0]
    bucket = TokenBucket(capacity, period, clock=lambda: clock[0])
    assert all(bucket.consume() for _ in range(capacity))
    assert not bucket.consume()
    clock[0] = period / capacity
    assert bucket.consume()
    assert not bucket.consume()


@pytest.mark.parametrize("frame", ["{", '{"type":"unknown"}'])
def test_invalid_frames_are_limited_before_session_lookup(admin, monkeypatch, frame):
    from app.routes import websocket
    from app import main
    monkeypatch.setattr(websocket, "TokenBucket", lambda capacity, period: TokenBucket(3, 60))
    original = main.auth_context_from_token
    calls = []

    def counted(token):
        calls.append(1)
        return original(token)

    monkeypatch.setattr(main, "auth_context_from_token", counted)
    cookies = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookies) as ws:
            for _ in range(4):
                ws.send_text(frame)
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    ws.receive_json()
            assert closed.value.code == 1013
    # Two admission checks and three frames. The fourth never reaches auth.
    assert len(calls) == 5


def test_quota_failure_closes_without_storing_or_broadcasting(admin, monkeypatch):
    from app.routes import websocket
    group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    calls = []

    def unavailable(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(websocket, "consume_request_budgets", unavailable)
    monkeypatch.setattr(websocket, "_process_send", lambda *args: calls.append(args))
    cookies = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookies) as ws:
            ws.send_json({"type": "send", "group_id": group["id"], "body": "not stored"})
            with pytest.raises(WebSocketDisconnect) as closed:
                _next(ws, "message")
            assert closed.value.code == 1013
    assert not calls


def test_invalid_send_and_heartbeat_do_not_consume_persistent_budgets(admin, monkeypatch):
    from app.routes import websocket
    calls = []
    monkeypatch.setattr(websocket, "consume_request_budgets", lambda *args: calls.append(args))
    cookies = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookies) as ws:
            for payload in ({"type": "send", "group_id": [], "body": "x"},
                            {"type": "send", "group_id": 1, "body": {}},
                            {"type": "send", "group_id": 1, "body": " "},
                            {"type": "ping"}):
                ws.send_json(payload)
            _next(ws, "pong")
    assert not calls


def test_two_authenticated_sessions_share_user_quota(admin, monkeypatch):
    from contextlib import ExitStack
    import json
    import socket
    from types import SimpleNamespace
    import uvicorn
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from app.ws_security import WS_MAX_MESSAGE_BYTES
    from app import rate_limit

    # Keep refill deterministic even when a slow CI runner takes several
    # seconds to deliver the ten messages.
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: 1_800_000_000))

    username = "wsquota_" + uuid4().hex[:12]
    assert admin.post("/api/admin/users", json={"username": username, "password": PW}).status_code == 200
    first, second = TestClient(app), TestClient(app)
    try:
        for client in (first, second):
            assert client.post("/api/login", json={"username": username, "password": PW}).status_code == 200
        group = next(g for g in first.get("/api/groups").json() if g["name"] == "General")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, lifespan="off", ws="websockets",
                ws_max_size=WS_MAX_MESSAGE_BYTES, log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(.05)
                assert server.started
                with ExitStack() as stack:
                    def open_socket(client):
                        cookies = "; ".join(f"{name}={client.cookies.get(name)}"
                                            for name in ("oc_session", "oc_csrf"))
                        return stack.enter_context(connect(f"ws://127.0.0.1:{port}/ws",
                            origin=f"http://127.0.0.1:{port}", additional_headers={"Cookie": cookies},
                            open_timeout=10))

                    a, b = open_socket(first), open_socket(second)
                    for i in range(10):
                        sender = a if i % 2 else b
                        body = f"{username}-{i}"
                        sender.send(json.dumps({"type": "send", "group_id": group["id"], "body": body}))
                        while True:
                            event = json.loads(sender.recv(timeout=10))
                            if event.get("type") == "message" and event["message"]["body"] == body:
                                break
                    a.send(json.dumps({"type": "send", "group_id": group["id"], "body": username + "-denied"}))
                    with pytest.raises(ConnectionClosed) as closed:
                        while True:
                            a.recv(timeout=10)
                    assert closed.value.rcvd.code == 1013
            finally:
                server.should_exit = True
                thread.join(15)
                assert not thread.is_alive()
    finally:
        first.close()
        second.close()
    with db() as conn:
        assert not conn.execute("SELECT 1 FROM messages WHERE body=?", (username + "-denied",)).fetchone()


def test_slow_quota_lookup_does_not_block_other_socket(admin, monkeypatch):
    from app.routes import websocket
    entered, release = threading.Event(), threading.Event()
    original = websocket.consume_request_budgets

    def delayed(budgets, **kwargs):
        entered.set()
        if not release.wait(15):
            raise RuntimeError("Test quota lookup timed out")
        return original(budgets, **kwargs)

    monkeypatch.setattr(websocket, "consume_request_budgets", delayed)
    group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    cookies = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookies) as sender, \
             client.websocket_connect("/ws", headers=cookies) as other:
            try:
                sender.send_json({"type": "send", "group_id": group["id"], "body": "async quota probe"})
                assert entered.wait(10)
                other.send_json({"type": "ping"})
                _next(other, "pong")
            finally:
                release.set()
            _next(sender, "message")


def test_websocket_transaction_cost_and_latency(admin, monkeypatch):
    from types import SimpleNamespace
    from app import rate_limit
    from app.db import get_database_backend
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(time=lambda: 1_800_000_000))
    backend_type = type(get_database_backend())
    transaction = backend_type.transaction
    transactions = []
    lock = threading.Lock()

    @contextmanager
    def counted(self):
        with lock:
            transactions.append(1)
        with transaction(self) as conn:
            yield conn

    monkeypatch.setattr(backend_type, "transaction", counted)
    group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    cookies = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    costs, latencies, ping_costs = [], [], []
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=cookies) as ws:
            ws.send_json({"type": "ping"})
            _next(ws, "pong")
            before, ping_started = len(transactions), time.perf_counter()
            ws.send_json({"type": "ping"})
            _next(ws, "pong")
            ping_ms = (time.perf_counter() - ping_started) * 1000
            ping_costs.append(len(transactions) - before)
            for i in range(6):
                before, started = len(transactions), time.perf_counter()
                ws.send_json({"type": "send", "group_id": group["id"], "body": f"cost-probe-{i}"})
                _next(ws, "message")
                costs.append(len(transactions) - before)
                latencies.append((time.perf_counter() - started) * 1000)
            before = len(transactions)
            ws.send_json({"type": "send", "group_id": group["id"], "body": "cost-probe-denied"})
            with pytest.raises(WebSocketDisconnect):
                while True:
                    ws.receive_json()
            rejected_cost = len(transactions) - before
    # Pings still revalidate the session, but never use the persistent limiter.
    assert costs == [2] * 6  # session, combined quota and message transaction
    assert rejected_cost == 2  # session and combined quota
    assert ping_costs == [1]
    print(f"SQLite WS accepted transactions={costs}, rejected={rejected_cost}, "
          f"ping={ping_costs[0]}, ping_ms={ping_ms:.1f}, mean_ms={sum(latencies)/len(latencies):.1f}, "
          f"messages_per_second={1000*len(latencies)/sum(latencies):.1f}")


def test_message_failure_rolls_back_quota(admin, monkeypatch):
    from app.routes import websocket
    token = admin.cookies.get("oc_session")
    context = websocket.core.auth_context_from_token(token)
    user, session = context["user"], context["session"]["session_id"]
    group = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")

    def fail_store(*args, **kwargs):
        raise RuntimeError("Synthetic storage failure")

    monkeypatch.setattr(websocket.core, "store_message", fail_store)
    with pytest.raises(RuntimeError, match="Synthetic storage failure"):
        websocket._send_with_quota({"group_id": group["id"], "body": "rollback probe"}, user, session, token)
    with db() as conn:
        for scope, key in (("websocket_send_user", str(user["id"])), ("websocket_send_session", session)):
            assert not conn.execute("SELECT 1 FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                                    (scope, fingerprint(scope, key))).fetchone()
