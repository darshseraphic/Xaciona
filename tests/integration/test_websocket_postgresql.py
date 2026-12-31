"""Opt-in WebSocket test using a newly provisioned private PostgreSQL 18 cluster.

Set XACIONA_WS_PG_BIN and XACIONA_WS_OPENSSL to local executable paths.
No existing database connection is accepted.
"""
import json
import os
from contextlib import ExitStack
from pathlib import Path
import time

import pytest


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
        with application(env, identity["database"]) as (_, port, _):
            base = f"http://127.0.0.1:{port}"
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
                print(f"Private PostgreSQL WebSocket sends={len(latencies)}, "
                      f"median_ms={sorted(latencies)[len(latencies)//2]:.1f}, "
                      f"max_ms={max(latencies):.1f}")
