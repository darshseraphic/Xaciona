"""Live failure tests for explicitly provisioned, disposable PostgreSQL and Redis.

The PostgreSQL target is always created by private_cluster. The Redis URL must
refer to a dedicated disposable loopback instance, never a shared service.
"""
import contextlib
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import threading
import time
from urllib.parse import urlsplit

import pytest

PG_BIN = os.environ.get("XACIONA_WS_PG_BIN")
OPENSSL = os.environ.get("XACIONA_WS_OPENSSL")
REDIS_URL = os.environ.get("XACIONA_WS_VALIDATION_REDIS_URL")
pytestmark = pytest.mark.skipif(not (PG_BIN and OPENSSL and REDIS_URL),
                               reason="Requires disposable PostgreSQL 18 and loopback Redis")


class RedisProxy:
    """A local TCP fault injector; it never changes the Redis server."""
    def __init__(self, url):
        parsed = urlsplit(url)
        if parsed.scheme != "redis" or parsed.hostname != "127.0.0.1" or not parsed.port:
            raise ValueError("Disposable loopback Redis required")
        self.enabled = threading.Event()
        self.enabled.set()
        self.lock = threading.Lock()
        self.connections = set()
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                if not owner.enabled.is_set():
                    return
                try:
                    with socket.create_connection(("127.0.0.1", parsed.port), timeout=2) as upstream:
                        upstream.settimeout(None)
                        with owner.lock:
                            owner.connections.update((self.request, upstream))
                        try:
                            while owner.enabled.is_set():
                                readable, _, _ = select.select([self.request, upstream], [], [], .2)
                                for source in readable:
                                    data = source.recv(65536)
                                    if not data:
                                        return
                                    (upstream if source is self.request else self.request).sendall(data)
                        finally:
                            with owner.lock:
                                owner.connections.difference_update((self.request, upstream))
                except OSError:
                    return

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.url = parsed._replace(netloc=(parsed.netloc.rsplit("@", 1)[0] + "@"
                                if "@" in parsed.netloc else "") +
                                f"127.0.0.1:{self.server.server_address[1]}").geturl()

    def cut(self):
        self.enabled.clear()
        with self.lock:
            for sock in self.connections:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.cut()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def open_socket(port, cookie):
    from websockets.sync.client import connect
    return connect(f"ws://127.0.0.1:{port}/ws", origin=f"http://127.0.0.1:{port}",
                   additional_headers={"Cookie": cookie}, open_timeout=15, proxy=None)


def wait_event(ws, kind, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        event = json.loads(ws.recv(timeout=max(.1, deadline - time.monotonic())))
        if event.get("type") == kind:
            return event
    raise TimeoutError("Expected WebSocket event was not received")


def test_live_redis_loss_renewal_and_recovery():
    from websockets.exceptions import ConnectionClosed, InvalidStatus
    from scripts.database.pg95_disposable import private_cluster
    from scripts.database.pg95_load import application
    from scripts.testing.ws_validation import seed_sessions

    with RedisProxy(REDIS_URL) as proxy, private_cluster(Path(PG_BIN), Path(OPENSSL), 2) as (env, identity):
        _, sessions = seed_sessions(identity, 2)
        env.update(XACIONA_REDIS_ENABLED="1", XACIONA_REDIS_URL=proxy.url,
                   XACIONA_REDIS_KEY_PREFIX="xaciona", XACIONA_WS_SHARED_CONNECTIONS="1")
        if os.environ.get("PYTHONPATH"):
            env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        with application(env, identity["database"]) as (_, port, _):
            with open_socket(port, sessions[0][0]) as ws:
                ws.send('{"type":"ping"}')
                wait_event(ws, "pong")
                proxy.cut()
                with pytest.raises(ConnectionClosed) as exc:
                    wait_event(ws, "pong", timeout=35)
                assert exc.value.rcvd and exc.value.rcvd.code == 1013
            with pytest.raises(InvalidStatus):
                open_socket(port, sessions[1][0])
            proxy.enabled.set()
            # The documented Redis client policy requires an application restart.
            with pytest.raises(InvalidStatus):
                open_socket(port, sessions[1][0])
        with application(env, identity["database"]) as (_, port, _):
            with open_socket(port, sessions[1][0]) as ws:
                ws.send('{"type":"ping"}')
                wait_event(ws, "pong")


def test_live_postgresql_loss_does_not_store_and_recovers():
    import psycopg
    from websockets.exceptions import ConnectionClosed
    from scripts.database.pg95_disposable import clean_environment, command, private_cluster
    from scripts.database.pg95_load import application
    from scripts.testing.ws_validation import seed_sessions

    with private_cluster(Path(PG_BIN), Path(OPENSSL), 2) as (env, identity):
        group, sessions = seed_sessions(identity, 2)
        ctl = str(Path(PG_BIN) / ("pg_ctl.exe" if os.name == "nt" else "pg_ctl"))
        cluster = identity["cluster"]
        assert cluster.name == "cluster" and cluster.parent.name.startswith("pg95-private-")
        marker = "unavailable-" + os.urandom(8).hex()
        with application(env, identity["database"]) as (_, port, _):
            with open_socket(port, sessions[0][0]) as ws:
                ws.send('{"type":"ping"}')
                wait_event(ws, "pong")
                command([ctl, "-D", str(cluster), "-m", "fast", "-w", "stop"], clean_environment())
                try:
                    with contextlib.suppress(ConnectionClosed):
                        ws.send(json.dumps({"type": "send", "group_id": group, "body": marker}))
                        with pytest.raises(ConnectionClosed):
                            wait_event(ws, "message", timeout=20)
                finally:
                    command([ctl, "-D", str(cluster), "-l", str(identity["root"] / "postgres.log"),
                             "-w", "start", "-o", f"-p {identity['port']}"], clean_environment())
            with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
                assert conn.execute("SELECT count(*) FROM xaciona.messages WHERE body=%s", (marker,)).fetchone()[0] == 0
            deadline = time.monotonic() + 45
            while True:
                try:
                    with open_socket(port, sessions[1][0]) as ws:
                        ws.send('{"type":"ping"}')
                        wait_event(ws, "pong", timeout=10)
                    break
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(1)


def test_worker_death_expires_only_its_shared_leases():
    import hashlib
    import hmac
    from http.cookies import SimpleCookie
    import httpx
    import psutil
    import psycopg
    import redis
    from websockets.exceptions import InvalidStatus
    from scripts.database.pg95_disposable import private_cluster
    from scripts.database.pg95_load import application
    from scripts.testing.ws_validation import seed_sessions

    with private_cluster(Path(PG_BIN), Path(OPENSSL), 2) as (env, identity):
        _, sessions = seed_sessions(identity, 2)
        env.update(XACIONA_REDIS_ENABLED="1", XACIONA_REDIS_URL=REDIS_URL,
                   XACIONA_REDIS_KEY_PREFIX="xaciona", XACIONA_WS_SHARED_CONNECTIONS="1")
        if os.environ.get("PYTHONPATH"):
            env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        cookie = SimpleCookie()
        cookie.load(sessions[0][0])
        token_hash = hashlib.sha256(cookie["oc_session"].value.encode()).hexdigest()
        with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
            uid = conn.execute("SELECT user_id FROM xaciona.sessions WHERE token_hash=%s",
                               (token_hash,)).fetchone()[0]
            session_ids = [row[0] for row in conn.execute(
                "SELECT session_id FROM xaciona.sessions WHERE user_id=%s", (uid,))]
        key = (identity["root"] / "app-data" / "rate_limit.key").read_bytes()
        digest = hmac.new(key, f"ws_connection_user\0{uid}".encode(), hashlib.sha256).hexdigest()
        redis_key = f"xaciona:{{ws-connections}}:user:{digest}"
        session_keys = [f"xaciona:{{ws-connections}}:session:" + hmac.new(
            key, f"ws_connection_session\0{sid}".encode(), hashlib.sha256).hexdigest()
            for sid in session_ids]
        client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            with application(env, identity["database"]) as (worker, port1, nonce), \
                    application(env, identity["database"]) as (_, port2, _), contextlib.ExitStack() as stack:
                for _ in range(3):
                    stack.enter_context(open_socket(port1, sessions[0][0]))
                with pytest.raises(InvalidStatus):
                    open_socket(port2, sessions[0][0])
                for _ in range(2):
                    stack.enter_context(open_socket(port2, sessions[0][1]))
                with pytest.raises(InvalidStatus):
                    open_socket(port2, sessions[0][1])
                assert client.zcard(redis_key) == 5
                metrics = httpx.get(f"http://127.0.0.1:{port1}/_pg95_metrics", trust_env=False,
                                    headers={"X-Pg95-Nonce": nonce}).json()
                pid = metrics["process_id"]
                owned = {worker.pid, *(p.pid for p in psutil.Process(worker.pid).children(recursive=True))}
                assert pid in owned
                psutil.Process(pid).kill()
                deadline = time.monotonic() + 70
                # Surviving worker renews its two leases while the dead worker's
                # three leases expire on Redis's own clock.
                while True:
                    now = client.time()[0]
                    if client.zcount(redis_key, f"({now}", "+inf") == 2:
                        break
                    assert time.monotonic() < deadline
                    time.sleep(1)
                for _ in range(3):
                    stack.enter_context(open_socket(port2, sessions[0][0]))
                assert client.zcard(redis_key) == 5
        finally:
            client.delete(redis_key, *session_keys)
            client.close()


def test_nonreading_transport_does_not_block_healthy_socket():
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from http.cookies import SimpleCookie
    import httpx
    import psycopg
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from scripts.database.pg95_disposable import private_cluster
    from scripts.database.pg95_load import application
    from scripts.testing.ws_validation import seed_sessions

    with private_cluster(Path(PG_BIN), Path(OPENSSL), 2) as (env, identity):
        _, sessions = seed_sessions(identity, 2)
        cookie = SimpleCookie()
        cookie.load(sessions[0][0])
        digest = hashlib.sha256(cookie["oc_session"].value.encode()).hexdigest()
        with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
            uid = conn.execute("SELECT user_id FROM xaciona.sessions WHERE token_hash=%s",
                               (digest,)).fetchone()[0]
        env["XACIONA_WS_VALIDATION_METRICS"] = "1"
        with application(env, identity["database"]) as (_, port, nonce):
            base = f"http://127.0.0.1:{port}"
            with connect(f"ws://127.0.0.1:{port}/ws", origin=base, proxy=None,
                         additional_headers={"Cookie": sessions[0][0]}, max_queue=1,
                         compression=None, close_timeout=5) as slow, open_socket(port, sessions[1][0]) as fast:
                slow.send('{"type":"ping"}')
                wait_event(slow, "pong")
                with ThreadPoolExecutor(max_workers=1) as executor:
                    probe = executor.submit(httpx.post, base + "/_pg95_ws_backpressure",
                                            params={"user_id": uid},
                                            headers={"X-Pg95-Nonce": nonce, "Origin": base},
                                            trust_env=False, timeout=30)
                    fast.send('{"type":"ping"}')
                    wait_event(fast, "pong", timeout=15)
                    result = probe.result(timeout=35)
                    result.raise_for_status()
                    assert result.json()["disconnected"]
                deadline = time.monotonic() + 20
                with pytest.raises(ConnectionClosed) as closed:
                    while True:
                        slow.recv(timeout=max(.1, deadline - time.monotonic()))
                        assert time.monotonic() < deadline
                assert closed.value.rcvd and closed.value.rcvd.code == 1013
                fast.send('{"type":"ping"}')
                wait_event(fast, "pong")
