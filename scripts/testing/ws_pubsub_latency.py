"""Compare local delivery and opt-in cross-worker delivery on disposable services.

Requires PostgreSQL 18, OpenSSL, redis-py and a Redis server executable. No
existing database or Redis URL is accepted. Output contains aggregate timings.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.parse import quote
from uuid import uuid4

from scripts.database.pg95_disposable import private_cluster
from scripts.database.pg95_load import application, free_port
from scripts.testing.ws_validation import connect, percentiles, seed_sessions


async def measure(sender_port, receiver_port, group, sessions):
    clients = []
    try:
        for pair in sessions[:10]:
            clients.append(await connect(sender_port, pair[0]))
        observer = await connect(receiver_port, sessions[0][1])
        clients.append(observer)
        await asyncio.sleep(2)
        times = []
        for i in range(120):
            body = "latency-" + secrets.token_hex(12)
            start = time.monotonic()
            await clients[i % 10].ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
            await observer.wait_body(body, 15)
            times.append((time.monotonic() - start) * 1000)
            await asyncio.sleep(.25)
        return percentiles(times)
    finally:
        await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)


def run(pg_bin, openssl, redis_server):
    import redis

    port = free_port()
    proc = subprocess.Popen([str(redis_server), "--bind", "127.0.0.1", "--port", str(port),
                             "--save", "", "--appendonly", "no", "--protected-mode", "yes"],
                            cwd=redis_server.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    admin = redis.Redis(host="127.0.0.1", port=port, socket_timeout=1)
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("Disposable Redis exited")
            try:
                if admin.ping():
                    break
            except redis.RedisError:
                time.sleep(.1)
        else:
            raise RuntimeError("Disposable Redis did not start")
        suffix = uuid4().hex
        user, password, prefix = "ws_" + suffix, secrets.token_urlsafe(32), "ws_" + suffix[:16]
        admin.execute_command("ACL", "SETUSER", user, "on", ">" + password, "~" + prefix + ":*",
                              "&" + prefix + ":*", "+@all")
        try:
            with private_cluster(pg_bin, openssl, 4) as (env, identity):
                env.update(XACIONA_REDIS_ENABLED="1", XACIONA_WS_SHARED_CONNECTIONS="1",
                           XACIONA_REDIS_URL=f"redis://{quote(user)}:{quote(password)}@127.0.0.1:{port}",
                           XACIONA_REDIS_KEY_PREFIX=prefix)
                if os.environ.get("PYTHONPATH"):
                    env["PYTHONPATH"] = os.environ["PYTHONPATH"]
                group, sessions = seed_sessions(identity, 10)
                report = {"scope": "11 clients, private PostgreSQL and Redis; off same-worker vs on cross-worker; "
                                   "120 sends per run", "runs": []}
                for n in range(3):
                    result = {}
                    for mode in (("off", "on") if n % 2 == 0 else ("on", "off")):
                        print(f"Pub/Sub benchmark {n + 1} {mode}", file=sys.stderr, flush=True)
                        config = dict(env, XACIONA_WS_PUBSUB=str(int(mode == "on")))
                        with application(config, identity["database"]) as (_, a, _), \
                                application(config, identity["database"]) as (_, b, _):
                            result[mode] = asyncio.run(measure(a, b if mode == "on" else a, group, sessions))
                        time.sleep(3)
                    result["p95_overhead_percent"] = round(
                        (result["on"]["p95_ms"] / result["off"]["p95_ms"] - 1) * 100, 2)
                    report["runs"].append(result)
                return report
        finally:
            admin.execute_command("ACL", "DELUSER", user)
    finally:
        admin.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--openssl", required=True, type=Path)
    parser.add_argument("--redis-server", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run(args.pg_bin.resolve(), args.openssl.resolve(), args.redis_server.resolve())
    except Exception as exc:
        print(f"Benchmark failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
