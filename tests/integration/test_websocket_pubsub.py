"""Two real application processes, a private PostgreSQL cluster and disposable Redis.

Set XACIONA_WS_PG_BIN, XACIONA_WS_OPENSSL and XACIONA_WS_REDIS_TEST_PORT.
The Redis port must be a disposable loopback instance with an administrative
default user. The test creates and removes its own ACL user and key prefix.
"""
import contextlib
import json
import os
from pathlib import Path
import secrets
import time
from urllib.parse import quote
from uuid import uuid4

import pytest

PG = os.environ.get("XACIONA_WS_PG_BIN")
OPENSSL = os.environ.get("XACIONA_WS_OPENSSL")
PORT = os.environ.get("XACIONA_WS_REDIS_TEST_PORT")
pytestmark = pytest.mark.skipif(not (PG and OPENSSL and PORT), reason="Requires disposable PostgreSQL and Redis")


def eventually(check, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.1)
    raise AssertionError("Condition was not reached before deadline")


def wait_message(ws, body, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        event = json.loads(ws.recv(timeout=max(.1, deadline-time.monotonic())))
        if event.get("type") == "message" and event["message"]["body"] == body:
            return event["message"]
    raise AssertionError("Message was not received")


def assert_no_message(ws, body, duration=1):
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        try:
            event = json.loads(ws.recv(timeout=max(.01, deadline-time.monotonic())))
        except TimeoutError:
            return
        assert not (event.get("type") == "message" and event["message"]["body"] == body)


def mutation_headers(cookie, port):
    csrf = next(part.split("=", 1)[1] for part in cookie.split("; ") if part.startswith("oc_csrf="))
    return {"Cookie": cookie, "X-Xaciona-CSRF": csrf, "Origin": f"http://127.0.0.1:{port}"}


def test_two_workers_recover_and_authorize_notifications():
    import httpx
    import psycopg
    import redis
    from scripts.database.pg95_disposable import private_cluster
    from scripts.database.pg95_load import application
    from scripts.testing.ws_validation import seed_sessions
    from tests.integration.test_websocket_failure_recovery import RedisProxy, open_socket, wait_event

    port = int(PORT)
    assert 1024 <= port <= 65535
    admin = redis.Redis(host="127.0.0.1", port=port, decode_responses=True, socket_timeout=2)
    suffix = uuid4().hex
    username, password, prefix = "ws_" + suffix, secrets.token_urlsafe(32), "ws_" + suffix[:16]
    admin.execute_command("ACL", "SETUSER", username, "on", ">" + password, "~" + prefix + ":*",
                          "&" + prefix + ":*", "+@all")
    url = f"redis://{quote(username)}:{quote(password)}@127.0.0.1:{port}"
    try:
        with RedisProxy(url) as proxy, private_cluster(Path(PG), Path(OPENSSL), 2) as (env, identity):
            gid, sessions = seed_sessions(identity, 2)
            with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
                uid_a, uid = [r[0] for r in conn.execute("SELECT id FROM xaciona.users ORDER BY id LIMIT 2")]
                conn.execute("UPDATE xaciona.members SET role='admin' WHERE group_id=%s AND user_id=%s", (gid, uid_a))
                conn.execute("UPDATE xaciona.user_settings SET show_activity=1,activity_visibility='everyone' "
                             "WHERE user_id IN (%s,%s)", (uid_a, uid))
            env.update(XACIONA_REDIS_ENABLED="1", XACIONA_REDIS_URL=proxy.url,
                       XACIONA_REDIS_KEY_PREFIX=prefix, XACIONA_WS_SHARED_CONNECTIONS="1", XACIONA_WS_PUBSUB="1")
            if os.environ.get("PYTHONPATH"):
                env["PYTHONPATH"] = os.environ["PYTHONPATH"]
            with application(env, identity["database"]) as (worker_a, a, _), application(env, identity["database"]) as (_, b, _):
                channel = prefix + ":ws:events:v1"
                eventually(lambda: admin.pubsub_numsub(channel)[0][1] == 2)
                with contextlib.closing(admin.pubsub()) as capture:
                    capture.subscribe(channel)
                    eventually(lambda: capture.get_message(timeout=.1) is not None)
                    with open_socket(a, sessions[0][0]) as sender, open_socket(b, sessions[1][0]) as receiver:
                        sender.send('{"type":"ping"}')
                        wait_event(sender, "pong")
                        eventually(lambda: admin.zcard(prefix + ":{ws-presence}:online") >= 2)
                        deadline, snapshots = time.monotonic() + 12, []
                        while time.monotonic() < deadline:
                            try:
                                event = json.loads(receiver.recv(timeout=max(.1, deadline-time.monotonic())))
                            except TimeoutError:
                                break
                            if event.get("type") == "presence":
                                snapshots.append(event["online"])
                                if uid_a in event["online"]:
                                    break
                        assert any(uid_a in snapshot for snapshot in snapshots), (uid_a, snapshots)
                        receiver.send('{"type":"ping"}')
                        wait_event(receiver, "pong")
                        body = "cross-worker-" + suffix
                        sender.send(json.dumps({"type": "send", "group_id": gid, "body": body}))
                        message = wait_message(receiver, body)
                        wait_message(sender, body)
                        envelope = None
                        deadline = time.monotonic() + 10
                        while time.monotonic() < deadline:
                            item = capture.get_message(ignore_subscribe_messages=True, timeout=.2)
                            if item:
                                data = json.loads(item["data"])
                                if data.get("kind") == "message" and data.get("message") == message["id"]:
                                    envelope = item["data"]
                                    break
                        assert envelope is not None
                        assert body not in envelope and "body" not in json.loads(envelope)
                        admin.publish(channel, envelope)
                        admin.publish(channel, envelope)
                        assert_no_message(receiver, body)
                        assert_no_message(sender, body)

                        # Saving remains available while Redis is unreachable.
                        proxy.cut()
                        missed = "outage-" + suffix
                        sender.send(json.dumps({"type": "send", "group_id": gid, "body": missed}))
                        wait_message(sender, missed)
                        proxy.enabled.set()
                        eventually(lambda: admin.pubsub_numsub(channel)[0][1] >= 3, 30)
                        response = httpx.get(f"http://127.0.0.1:{b}/api/groups/{gid}/messages", trust_env=False,
                                             headers={"Cookie": sessions[1][0]}, timeout=10)
                        response.raise_for_status()
                        assert any(m["body"] == missed for m in response.json()["messages"])
                        after = "recovered-" + suffix
                        sender.send(json.dumps({"type": "send", "group_id": gid, "body": after}))
                        recovered_message = wait_message(receiver, after)
                        wait_message(sender, after)

                        deleted = httpx.delete(f"http://127.0.0.1:{a}/api/messages/{message['id']}",
                                               headers=mutation_headers(sessions[0][0], a), trust_env=False, timeout=10)
                        deleted.raise_for_status()
                        assert wait_event(receiver, "message_refresh")["group_id"] == gid

                        # A stale notification must not disclose a message after removal.
                        removed = httpx.delete(f"http://127.0.0.1:{a}/api/groups/{gid}/members/{uid}",
                                               headers=mutation_headers(sessions[0][0], a), trust_env=False, timeout=10)
                        removed.raise_for_status()
                        wait_event(receiver, "groups_changed")
                        stale = json.loads(envelope)
                        stale.update(id=uuid4().hex, users=[uid], message=recovered_message["id"])
                        admin.publish(channel, json.dumps(stale))
                        assert_no_message(receiver, after)

                        # Revoked sessions cannot receive even non-content notifications.
                        logout = httpx.post(f"http://127.0.0.1:{a}/api/logout", headers=mutation_headers(sessions[1][0], a),
                                            trust_env=False, timeout=10)
                        logout.raise_for_status()
                        from websockets.exceptions import ConnectionClosed
                        with pytest.raises(ConnectionClosed) as closed:
                            while True:
                                receiver.recv(timeout=10)
                        assert closed.value.rcvd.code == 1008
                        # Keep the sender connected until its worker crashes.
                        with open_socket(b, sessions[1][1]) as observer:
                            deadline = time.monotonic() + 15
                            while uid_a not in wait_event(observer, "presence", timeout=max(.1, deadline-time.monotonic()))["online"]:
                                pass
                            worker_a.kill()
                            worker_a.wait(timeout=10)
                            presence_key = prefix + ":{ws-presence}:online"
                            eventually(lambda: not any(item.endswith(f":{uid_a}") for item in admin.zrange(presence_key, 0, -1)), 65)
                            deadline = time.monotonic() + 15
                            while True:
                                event = wait_event(observer, "presence", timeout=max(.1, deadline-time.monotonic()))
                                if uid_a not in event["online"]:
                                    break
    finally:
        keys = list(admin.scan_iter(match=prefix + ":*"))
        if keys:
            admin.delete(*keys)
        admin.execute_command("ACL", "DELUSER", username)
        admin.close()
