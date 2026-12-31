"""Opt-in lease integration test for an isolated, disposable loopback Redis."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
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
