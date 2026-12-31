"""Opt-in lease integration test for an isolated, disposable loopback Redis."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
import hashlib
import os
import socket
import subprocess
import sys
from uuid import uuid4

import pytest


@pytest.mark.skipif(not os.environ.get("XACIONA_WS_REDIS_TEST_PORT"),
                    reason="Requires a disposable loopback Redis instance")
def test_shared_leases_are_atomic_and_released(monkeypatch):
    import redis
    from app import redis_ephemeral as ep

    port = int(os.environ["XACIONA_WS_REDIS_TEST_PORT"])
    assert 1024 <= port <= 65535
    client = redis.Redis(host="127.0.0.1", port=port, decode_responses=True, socket_timeout=2)
    prefix = "wstest_" + uuid4().hex[:16]
    monkeypatch.setattr(ep, "_CLIENT", client)
    monkeypatch.setattr(ep, "_AVAILABLE", True)
    monkeypatch.setattr(ep, "_PREFIX", prefix)
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    user, sessions = digest("user"), [digest("session-a"), digest("session-b")]
    leases = [(sessions[i % 2], uuid4().hex) for i in range(20)]
    try:
        def acquire(item):
            session, lease = item
            return ep.websocket_lease("acquire", user, session, lease, 5, 3)

        with ThreadPoolExecutor(max_workers=10) as pool:
            admitted = list(pool.map(acquire, leases))
        assert sum(admitted) == 5
        for (session, lease), accepted in zip(leases, admitted):
            if accepted:
                assert ep.websocket_lease("renew", user, session, lease, 5, 3)
                assert ep.websocket_lease("release", user, session, lease, 5, 3)
                assert not ep.websocket_lease("renew", user, session, lease, 5, 3)
        assert ep.websocket_lease("acquire", user, sessions[0], uuid4().hex, 5, 3)
    finally:
        # Delete only this test's unique keys, never flush a Redis database.
        keys = [f"{prefix}:{{ws-connections}}:user:{user}",
                *(f"{prefix}:{{ws-connections}}:session:{s}" for s in sessions)]
        client.delete(*keys)
        client.close()


@pytest.mark.skipif(not os.environ.get("XACIONA_WS_REDIS_TEST_PORT"),
                    reason="Requires a disposable loopback Redis instance")
def test_expired_leases_and_independent_worker_processes(monkeypatch):
    import redis
    from app import redis_ephemeral as ep

    port = int(os.environ["XACIONA_WS_REDIS_TEST_PORT"])
    assert 1024 <= port <= 65535
    client = redis.Redis(host="127.0.0.1", port=port, decode_responses=True, socket_timeout=2)
    prefix = "wstest_" + uuid4().hex[:16]
    monkeypatch.setattr(ep, "_CLIENT", client)
    monkeypatch.setattr(ep, "_AVAILABLE", True)
    monkeypatch.setattr(ep, "_PREFIX", prefix)
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    user = digest("user")
    sessions = [digest("session-a"), digest("session-b")]
    keys = [f"{prefix}:{{ws-connections}}:user:{user}",
            *(f"{prefix}:{{ws-connections}}:session:{s}" for s in sessions)]
    worker = """
import hashlib, sys, uuid
import redis
from app import redis_ephemeral as ep
port, prefix, user, session = sys.argv[1:]
ep._CLIENT = redis.Redis(host="127.0.0.1", port=int(port), decode_responses=True, socket_timeout=2)
ep._AVAILABLE, ep._PREFIX = True, prefix
print(sum(ep.websocket_lease("acquire", user, session, uuid.uuid4().hex, 5, 3)
          for _ in range(10)))
ep._CLIENT.close()
"""
    processes = []
    try:
        for session in sessions:
            processes.append(subprocess.Popen([sys.executable, "-c", worker, str(port), prefix, user, session],
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        counts = []
        for process in processes:
            out, err = process.communicate(timeout=15)
            assert process.returncode == 0, err
            counts.append(int(out.strip()))
        assert sum(counts) == 5 and all(count <= 3 for count in counts)
        # Simulate an abandoned lease using Redis's own clock.
        expired = client.zrange(keys[0], 0, 0)[0]
        now = client.time()[0]
        for key in keys:
            if client.zscore(key, expired) is not None:
                client.zadd(key, {expired: now - 1})
        session = sessions[counts.index(max(counts))]
        # Select a session with room after removing the expired lease.
        assert not ep.websocket_lease("renew", user, session, expired, 5, 3)
        available = next(s for s in sessions if client.zcard(
            f"{prefix}:{{ws-connections}}:session:{s}") < 3)
        assert ep.websocket_lease("acquire", user, available, uuid4().hex, 5, 3)
        assert client.zcard(keys[0]) == 5
        assert client.zscore(keys[0], expired) is None
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
        client.delete(*keys)
        client.close()


@pytest.mark.skipif(not os.environ.get("XACIONA_WS_REDIS_TEST_PORT"),
                    reason="Requires a disposable loopback Redis instance")
def test_slow_disconnect_releases_shared_slot(monkeypatch):
    import redis
    from app import hub as hub_module, redis_ephemeral as ep

    port = int(os.environ["XACIONA_WS_REDIS_TEST_PORT"])
    assert 1024 <= port <= 65535
    client = redis.Redis(host="127.0.0.1", port=port, decode_responses=True, socket_timeout=2)
    prefix = "wstest_" + uuid4().hex[:16]
    monkeypatch.setattr(ep, "_CLIENT", client)
    monkeypatch.setattr(ep, "_AVAILABLE", True)
    monkeypatch.setattr(ep, "_PREFIX", prefix)
    monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
    monkeypatch.setattr(hub_module, "fingerprint", lambda scope, value:
                        hashlib.sha256(f"{scope}:{value}".encode()).hexdigest())
    user = hub_module.fingerprint("ws_connection_user", "1")
    session = hub_module.fingerprint("ws_connection_session", "a")
    keys = [f"{prefix}:{{ws-connections}}:user:{user}",
            f"{prefix}:{{ws-connections}}:session:{session}"]

    class SlowSocket:
        def __init__(self):
            self.closed = asyncio.Event()
            self.code = None

        async def send_text(self, text):
            await asyncio.Event().wait()

        async def close(self, code=1000, reason=None):
            self.code = code
            self.closed.set()

    async def scenario():
        hub, ws = hub_module.Hub(), SlowSocket()
        assert await hub.add(1, "a", ws)
        assert client.zcard(keys[0]) == client.zcard(keys[1]) == 1
        for _ in range(101):
            await hub._send(ws, {"type": "probe"})
        await asyncio.wait_for(ws.closed.wait(), 5)
        assert ws.code == 1013
        assert client.zcard(keys[0]) == client.zcard(keys[1]) == 0
        await hub.close_all()
    try:
        asyncio.run(scenario())
    finally:
        client.delete(*keys)
        client.close()


@pytest.mark.skipif(not os.environ.get("XACIONA_WS_REDIS_TEST_PORT"),
                    reason="Requires the Redis integration environment")
def test_unreachable_redis_denies_admission(monkeypatch):
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry
    from app import hub as hub_module, redis_ephemeral as ep

    # Reserve an unused local port without listening on it.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        client = redis.Redis(host="127.0.0.1", port=reserved.getsockname()[1],
                             socket_connect_timeout=0.2, socket_timeout=0.2,
                             retry=Retry(NoBackoff(), 0))
        monkeypatch.setattr(ep, "_CLIENT", client)
        monkeypatch.setattr(ep, "_AVAILABLE", True)
        monkeypatch.setenv("XACIONA_WS_SHARED_CONNECTIONS", "1")
        monkeypatch.setattr(hub_module, "fingerprint", lambda scope, value: "a" * 64)

        async def scenario():
            hub = hub_module.Hub()
            assert not await hub.add(1, "session", object())
            assert not hub.socket_sessions and not hub._senders
            assert not ep._AVAILABLE

        try:
            asyncio.run(scenario())
        finally:
            client.close()
