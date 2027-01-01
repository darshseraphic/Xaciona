"""Opt-in WebSocket test using a newly provisioned private PostgreSQL 18 cluster.

Set XACIONA_WS_PG_BIN and XACIONA_WS_OPENSSL to local executable paths.
No existing database connection is accepted.
"""
import json
import os
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import time

import pytest


@pytest.mark.skipif(not (os.environ.get("XACIONA_WS_PG_BIN") and os.environ.get("XACIONA_WS_OPENSSL")),
                    reason="Requires explicit disposable PostgreSQL 18 binaries and OpenSSL")
def test_postgresql_concurrent_group_messages_do_not_deadlock():
    import asyncio
    import psycopg
    from scripts.database.pg95_disposable import private_cluster
    from scripts.database.pg95_load import application
    from scripts.testing.ws_validation import connect, seed_sessions

    with private_cluster(Path(os.environ["XACIONA_WS_PG_BIN"]),
                         Path(os.environ["XACIONA_WS_OPENSSL"]), 5) as (env, identity):
        group, sessions = seed_sessions(identity, 5)
        with application(env, identity["database"]) as (_, port, _):
            async def exercise():
                clients = await asyncio.gather(*(connect(port, pair[0]) for pair in sessions))
                try:
                    for round_number in range(3):
                        async def send(index, client):
                            body = f"concurrent-group-{round_number}-{index}"
                            await client.ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
                            await client.wait_body(body, timeout=15)
                        await asyncio.gather(*(send(i, client) for i, client in enumerate(clients)))
                finally:
                    await asyncio.gather(*(client.close() for client in clients))
            asyncio.run(exercise())
            with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
                assert conn.execute("SELECT count(*) FROM xaciona.messages WHERE body LIKE 'concurrent-group-%'").fetchone()[0] == 15


@pytest.mark.skipif(not (os.environ.get("XACIONA_WS_PG_BIN") and os.environ.get("XACIONA_WS_OPENSSL")),
                    reason="Requires explicit disposable PostgreSQL 18 binaries and OpenSSL")
def test_postgresql_websocket_flood_and_fanout():
    import httpx
    from websockets.sync.client import connect
    from websockets.exceptions import ConnectionClosed
    from scripts.database.pg95_disposable import private_cluster
    from scripts.database.pg95_load import application

    with private_cluster(Path(os.environ["XACIONA_WS_PG_BIN"]),
                         Path(os.environ["XACIONA_WS_OPENSSL"]), 2) as (env, identity):
        with application(env, identity["database"]) as (_, port, nonce):
            base = f"http://127.0.0.1:{port}"
            import psutil

            def sample_resources():
                response = httpx.get(base + "/_pg95_metrics", trust_env=False, timeout=5,
                                     headers={"X-Pg95-Nonce": nonce})
                response.raise_for_status()
                metrics = response.json()
                app_process = psutil.Process(metrics["process_id"])
                postmaster = psutil.Process(int((identity["cluster"] / "postmaster.pid")
                                                .read_text().splitlines()[0]))
                pg_processes = [postmaster, *postmaster.children(recursive=True)]
                pg_rss, pg_cpu = 0, 0.0
                for process in pg_processes:
                    try:
                        pg_rss += process.memory_info().rss
                        pg_cpu += sum(process.cpu_times()[:2])
                    except psutil.NoSuchProcess:
                        pass
                return {
                    "app_rss": app_process.memory_info().rss,
                    "app_cpu": sum(app_process.cpu_times()[:2]),
                    "pg_rss_sum": pg_rss,
                    "pg_cpu_sum": pg_cpu,
                    "connections": metrics["database"]["connections"],
                    "commits": metrics["database"]["commits"],
                    "rollbacks": metrics["database"]["rollbacks"],
                    "pool_waiting": metrics["pool"]["derived"].get("waiting_requests"),
                }

            before = sample_resources()
            with ExitStack() as stack:
                def login(username):
                    client = stack.enter_context(httpx.Client(base_url=base, trust_env=False,
                                                               headers={"Origin": base}))
                    response = client.post("/api/login", json={"username": username,
                                                              "password": env["XACIONA_PG95_PASSWORD"]})
                    assert response.status_code == 200
                    cookies = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
                    return client, stack.enter_context(connect(f"ws://127.0.0.1:{port}/ws", origin=base,
                                                               additional_headers={"Cookie": cookies}, open_timeout=10))

                client, ws = login("pg95_user_0")
                _, receiver = login("pg95_user_1")
                groups = client.get("/api/groups").json()
                if isinstance(groups, dict):
                    groups = groups["groups"]
                group = next(g["id"] for g in groups if g["name"] == "PG95 workload")
                latencies = []
                def receive_message(socket, body):
                    while True:
                        event = json.loads(socket.recv(timeout=10))
                        if event.get("type") == "message" and event["message"]["body"] == body:
                            return

                for i in range(6):
                    body = f"private-ws-probe-{i}"
                    started = time.monotonic()
                    ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
                    receive_message(ws, body)
                    receive_message(receiver, body)
                    latencies.append((time.monotonic() - started) * 1000)
                ws.send(json.dumps({"type": "send", "group_id": group, "body": "rejected-ws-probe"}))
                with pytest.raises(ConnectionClosed) as closed:
                    while True:
                        ws.recv(timeout=10)
                assert closed.value.rcvd.code == 1013
                import psycopg
                with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
                    assert conn.execute("SELECT count(*) FROM xaciona.messages WHERE body=%s",
                                        ("rejected-ws-probe",)).fetchone()[0] == 0
                after = sample_resources()
                print(f"Private PostgreSQL WebSocket sends={len(latencies)}, "
                      f"median_ms={sorted(latencies)[len(latencies)//2]:.1f}, "
                      f"max_ms={max(latencies):.1f}")
                print("Private PostgreSQL resource samples:", json.dumps({"before": before, "after": after},
                                                                         sort_keys=True))


@pytest.mark.skipif(not (os.environ.get("XACIONA_WS_PG_BIN") and os.environ.get("XACIONA_WS_OPENSSL")),
                    reason="Requires explicit disposable PostgreSQL 18 binaries and OpenSSL")
def test_postgresql_concurrent_message_budgets():
    from scripts.database.pg95_disposable import private_cluster

    # A separate process loads the private cluster's configuration before
    # importing the application database module.
    probe = """
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
from uuid import uuid4
from app.rate_limit import consume_request_budgets, fingerprint
from app.db import db

user, first, second = (uuid4().hex for _ in range(3))
def consume(i):
    session = first if i % 2 else second
    return session, consume_request_budgets(
        (("websocket_send_user", user), ("websocket_send_session", session)),
        timestamp=1800000000)
with ThreadPoolExecutor(max_workers=12) as pool:
    results = list(pool.map(consume, range(30)))
assert sum(retry == 0 for _, retry in results) == 10
assert all(sum(s == session and retry == 0 for s, retry in results) <= 6
           for session in (first, second))
available = min((first, second), key=lambda session: sum(
    s == session and retry == 0 for s, retry in results))
assert consume_request_budgets(
    (("websocket_send_user", user), ("websocket_send_session", available)),
    timestamp=1800000002) == 0
worker = '''
from app.rate_limit import consume_request_budgets
import sys
user, session = sys.argv[1:]
print(sum(consume_request_budgets(
    (("websocket_send_user", user), ("websocket_send_session", session)),
    timestamp=1800000000) == 0 for _ in range(10)))
'''
shared = uuid4().hex
processes = [subprocess.Popen([sys.executable, "-c", worker, shared, uuid4().hex],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
counts = []
for process in processes:
    out, err = process.communicate(timeout=30)
    assert process.returncode == 0, err
    counts.append(int(out.strip()))
assert sum(counts) == 10 and max(counts) <= 6
with db() as conn:
    assert conn.execute("SELECT 1 FROM security_events WHERE scope=?",
                        ("websocket_send_user",)).fetchone()
    assert not conn.execute("SELECT 1 FROM rate_limit_buckets WHERE key_hash=?",
                            (user,)).fetchone()
"""
    with private_cluster(Path(os.environ["XACIONA_WS_PG_BIN"]),
                         Path(os.environ["XACIONA_WS_OPENSSL"]), 2) as (env, _):
        result = subprocess.run([sys.executable, "-c", probe], env=env,
                                capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stderr
