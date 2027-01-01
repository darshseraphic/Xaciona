"""Isolated WebSocket validation using the existing PG-9.5 disposable cluster.

Requires PostgreSQL 18 and an explicitly supplied disposable Redis URL in
XACIONA_WS_VALIDATION_REDIS_URL. No existing PostgreSQL target is accepted.
Only aggregate measurements are written to stdout.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import statistics
import sys
import threading
import time
from urllib.parse import urlsplit

from scripts.database.pg95_disposable import private_cluster
from scripts.database.pg95_load import application


def seed_sessions(identity, count=50):
    import psycopg

    sessions = []
    stamp = int(time.time())
    with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
        if conn.execute("SELECT current_database()").fetchone()[0] != identity["database"]:
            raise RuntimeError("Unexpected disposable database")
        group = conn.execute("SELECT id FROM xaciona.groups WHERE name='PG95 workload'").fetchone()[0]
        users = [r[0] for r in conn.execute("SELECT id FROM xaciona.users ORDER BY id")]
        for i in range(len(users), count):
            uid = conn.execute(
                "INSERT INTO xaciona.users(username,display_name,password_hash,created_at) "
                "SELECT %s,%s,password_hash,%s FROM xaciona.users ORDER BY id LIMIT 1 RETURNING id",
                (f"ws_validation_{i}", f"ws_validation_{i}", stamp)).fetchone()[0]
            conn.execute("INSERT INTO xaciona.user_settings(user_id) VALUES (%s)", (uid,))
            conn.execute("INSERT INTO xaciona.members(group_id,user_id,role) VALUES (%s,%s,'member')", (group, uid))
            users.append(uid)
        for uid in users:
            pair = []
            for _ in range(2):
                token, csrf, sid = (secrets.token_urlsafe(32) for _ in range(3))
                digest = lambda s: hashlib.sha256(s.encode()).hexdigest()
                conn.execute(
                    "INSERT INTO xaciona.sessions(token_hash,user_id,created_at,expires_at,session_id,"
                    "last_seen_at,user_agent,ip_address,csrf_token_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (digest(token), uid, stamp, stamp + 86400, sid, stamp, "validation", "127.0.0.1", digest(csrf)))
                pair.append(f"oc_session={token}; oc_csrf={csrf}")
            sessions.append(pair)
    return group, sessions


def percentiles(values):
    if not values:
        return {}
    ordered = sorted(values)
    def pct(p):
        return round(ordered[min(len(ordered) - 1, max(0, int((len(ordered) - 1) * p + .5)))], 2)
    return {"count": len(values), "mean_ms": round(statistics.mean(values), 2),
            "p50_ms": pct(.5), "p95_ms": pct(.95), "p99_ms": pct(.99), "max_ms": round(max(values), 2)}


def lease_counts(identity, redis_url):
    import psycopg
    import redis

    key = (identity["root"] / "app-data" / "rate_limit.key").read_bytes()
    def digest(scope, value):
        return hmac.new(key, f"{scope}\0{value}".encode(), hashlib.sha256).hexdigest()
    with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
        users = [row[0] for row in conn.execute("SELECT id FROM xaciona.users")]
        sessions = [row[0] for row in conn.execute("SELECT session_id FROM xaciona.sessions")]
    keys = [f"xaciona:{{ws-connections}}:user:{digest('ws_connection_user', uid)}" for uid in users]
    keys += [f"xaciona:{{ws-connections}}:session:{digest('ws_connection_session', sid)}" for sid in sessions]
    client = redis.Redis.from_url(redis_url)
    try:
        now = client.time()[0]
        pipe = client.pipeline(transaction=False)
        for name in keys:
            pipe.zcount(name, f"({now}", "+inf")
        counts = pipe.execute()
        return {"active_user_leases": sum(counts[:len(users)]),
                "active_session_leases": sum(counts[len(users):])}
    finally:
        client.close()


class Sampler:
    """Independent process/DB sampling; SQL and credentials are never reported."""
    def __init__(self, identity, pid, base, nonce):
        self.identity, self.pid, self.base, self.nonce = identity, pid, base, nonce
        self.samples = []
        self.sample_times = []
        self.errors = 0
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        import psycopg
        import psutil
        import httpx
        try:
            with psycopg.connect(dbname=self.identity["database"], **self.identity["admin"]) as conn:
                while not self.stop_event.is_set():
                    try:
                        row = conn.execute(
                            "SELECT count(*),count(*) FILTER (WHERE state='active'),"
                            "count(*) FILTER (WHERE state='idle'),count(*) FILTER (WHERE wait_event_type='Lock') "
                            "FROM pg_stat_activity WHERE datname=current_database()").fetchone()
                        conn.commit()
                        app = psutil.Process(self.pid)
                        pg = psutil.Process(int((self.identity["cluster"] / "postmaster.pid").read_text().splitlines()[0]))
                        procs = [pg, *pg.children(recursive=True)]
                        cpu = sum(sum(p.cpu_times()[:2]) for p in procs if p.is_running())
                        response = httpx.get(self.base + "/_pg95_metrics", trust_env=False, timeout=5,
                                             headers={"X-Pg95-Nonce": self.nonce})
                        response.raise_for_status()
                        waiting = response.json()["pool"]["derived"].get("waiting_requests") or 0
                        self.samples.append({"app_rss_bytes": app.memory_info().rss,
                            "app_cpu_seconds": sum(app.cpu_times()[:2]), "pg_cpu_seconds_sum": cpu,
                            "db_connections": row[0], "db_active": row[1], "db_idle": row[2],
                            "db_lock_waiters": row[3], "pool_waiting": waiting})
                        self.sample_times.append(time.monotonic())
                    except Exception:
                        conn.rollback()
                        self.errors += 1
                    self.stop_event.wait(1)
        except Exception:
            self.errors += 1

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop_event.set()
        self.thread.join(timeout=10)

    def report(self):
        cpu = {}
        for field in ("app_cpu_seconds", "pg_cpu_seconds_sum"):
            rates = [max(0, self.samples[i][field] - self.samples[i-1][field]) /
                     (self.sample_times[i] - self.sample_times[i-1]) * 100
                     for i in range(1, len(self.samples))]
            cpu[field] = {"peak_percent_of_one_core": round(max(rates, default=0), 2)}
        return {"samples": len(self.samples), "errors": self.errors,
                "cpu": cpu,
                "maxima": {k: max(s[k] for s in self.samples) for k in self.samples[0]} if self.samples else {},
                "first": self.samples[0] if self.samples else {},
                "last": self.samples[-1] if self.samples else {}}


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.messages = asyncio.Queue(maxsize=2048)
        self.pongs = asyncio.Queue(maxsize=1)
        self.close_code = None
        self.read_error = None
        self.reader = asyncio.create_task(self.read())

    async def read(self):
        try:
            async for raw in self.ws:
                event = json.loads(raw)
                if event.get("type") == "message":
                    self.messages.put_nowait(event["message"]["body"])
                elif event.get("type") == "pong" and not self.pongs.full():
                    self.pongs.put_nowait(True)
        except Exception as exc:
            self.read_error = type(exc).__name__
        finally:
            self.close_code = self.ws.close_code

    async def close(self):
        await self.ws.close()
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)

    async def wait_body(self, body, timeout=30):
        async with asyncio.timeout(timeout):
            while True:
                pending = asyncio.create_task(self.messages.get())
                try:
                    done, _ = await asyncio.wait((pending, self.reader),
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if pending in done:
                        if pending.result() == body:
                            return
                    else:
                        raise ConnectionError(f"Socket closed with code {self.close_code}")
                finally:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)


async def connect(port, cookie):
    from websockets.asyncio.client import connect as ws_connect
    base = f"http://127.0.0.1:{port}"
    ws = await ws_connect(f"ws://127.0.0.1:{port}/ws", origin=base,
                          additional_headers={"Cookie": cookie}, proxy=None,
                          open_timeout=60, close_timeout=3, max_queue=128)
    client = Client(ws)
    try:
        await ws.send('{"type":"ping"}')
        await asyncio.wait_for(client.pongs.get(), 60)
    except BaseException:
        await client.close()
        raise
    return client


async def load(port, group, sessions, max_connections=250, metrics=None, verify_denied=None,
               permitted_only=False, settle=None):
    clients = {}
    stages = []
    results = {"stages": stages}
    try:
        for target in (10, 25, 50, 100, 250):
            if target > max_connections:
                break
            start = time.monotonic()
            accepted = rejected = 0
            # Five sockets per user, with three in the first session and two in the second.
            # Limit concurrent handshakes to avoid measuring an artificial connect storm.
            sem = asyncio.Semaphore(4)
            async def open_one(i):
                nonlocal accepted, rejected
                async with sem:
                    try:
                        client = await connect(port, sessions[i // 5][0 if i % 5 < 3 else 1])
                        clients[i] = client
                        accepted += 1
                    except Exception:
                        rejected += 1
            await asyncio.gather(*(open_one(i) for i in range(len(clients), target)))
            stages.append({"target": target, "accepted": accepted, "rejected": rejected,
                           "open": len(clients), "seconds": round(time.monotonic() - start, 2),
                           "closed": sum(c.close_code is not None for c in clients.values()),
                           "close_codes": dict(Counter(str(c.close_code) for c in clients.values()
                                                       if c.close_code is not None)),
                           "reader_errors": dict(Counter(c.read_error for c in clients.values()
                                                        if c.read_error))})
            print(f"Connection stage {target} completed", file=sys.stderr, flush=True)
            if rejected:
                break
        if len(clients) < 10 or any(stage["rejected"] for stage in stages):
            return results
        if permitted_only and settle:
            # Compare steady-state messaging after connection/presence work
            # has drained in both implementations.
            await settle()
        # Use a separate sender session to keep normal workload inside the configured quotas.
        # Each message is timed through the actual persisted broadcast to its sender.
        offset = 0
        for label, requested in (("quiet", 1), ("moderate", 4), ("heavy", 10)):
            concurrency = min(requested, len(clients) // 5 - offset)
            if concurrency <= 0:
                continue
            latency, errors = [], []
            async def send(i, slot):
                body = "ws-validation-" + secrets.token_hex(8)
                client = clients[(offset + i) * 5 + slot]
                start = time.monotonic()
                try:
                    await client.ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
                    await client.wait_body(body)
                    latency.append((time.monotonic() - start) * 1000)
                except Exception as exc:
                    errors.append(type(exc).__name__)
            before = await metrics() if metrics else {}
            start = time.monotonic()
            # The comparison uses both sessions per user for six sends,
            # keeping each session below its burst and the user below ten.
            for iteration in range(6 if permitted_only else 3):
                slot = 0 if iteration < 3 else 3
                await asyncio.gather(*(send(i, slot) for i in range(concurrency)))
            elapsed = time.monotonic() - start
            after = await metrics() if metrics else {}
            transactions = (after.get("transactions", {}).get("committed", 0) -
                            before.get("transactions", {}).get("committed", 0))
            query_count = after.get("queries", {}).get("count", 0) - before.get("queries", {}).get("count", 0)
            query_ms = (after.get("queries", {}).get("duration_ms_total", 0) -
                        before.get("queries", {}).get("duration_ms_total", 0))
            results[label] = {"latency": percentiles(latency), "errors": errors,
                              "seconds": round(elapsed, 3),
                              "accepted_per_second": round(len(latency) / elapsed, 2),
                              "observed_committed_transactions": transactions,
                              "transactions_per_accepted": round(transactions / len(latency), 2) if latency else None,
                              "observed_queries": query_count,
                              "mean_query_ms": round(query_ms / query_count, 2) if query_count else None}
            offset += concurrency
        if permitted_only:
            return results
        # The second session has not been used for sends by the workload above.
        flood = clients[3]
        accepted = 0
        flood_start = time.monotonic()
        for _ in range(6):
            body = "ws-allowed-" + secrets.token_hex(8)
            await flood.ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
            await flood.wait_body(body)
            accepted += 1
        denied = "ws-denied-" + secrets.token_hex(8)
        await flood.ws.send(json.dumps({"type": "send", "group_id": group, "body": denied}))
        await asyncio.wait_for(flood.ws.wait_closed(), 15)
        await asyncio.sleep(.2)
        observed = any(denied in c.messages._queue for c in clients.values())
        elapsed = time.monotonic() - flood_start
        results["flood"] = {"accepted": accepted, "close_code": flood.ws.close_code,
                            "attempted": 7, "seconds": round(elapsed, 3),
                            "attempted_per_second": round(7 / elapsed, 2),
                            "rejected_per_second": round(1 / elapsed, 2),
                            "denied_broadcast_observed": observed,
                            "denied_database_rows": await asyncio.to_thread(verify_denied, denied)
                            if verify_denied else None}
        return results
    finally:
        await asyncio.gather(*(c.close() for c in clients.values()), return_exceptions=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--openssl", type=Path, required=True)
    parser.add_argument("--max-connections", type=int, choices=(10, 25, 50, 100, 250), default=250)
    parser.add_argument("--permitted-only", action="store_true",
                        help="Measure permitted traffic only, for isolated baseline comparisons")
    args = parser.parse_args()
    redis_url = os.environ.get("XACIONA_WS_VALIDATION_REDIS_URL", "")
    parsed = urlsplit(redis_url)
    if parsed.scheme != "redis" or parsed.hostname != "127.0.0.1" or not parsed.port:
        raise SystemExit("A disposable loopback Redis URL is required")
    report = {"scope": "disposable PostgreSQL 18 and loopback Redis", "status": "failed"}
    stage = "provision"
    try:
        with private_cluster(args.pg_bin, args.openssl, 32) as (env, identity):
            stage = "seed"
            group, sessions = seed_sessions(identity)
            env.update(XACIONA_REDIS_ENABLED="1", XACIONA_REDIS_URL=redis_url,
                       XACIONA_REDIS_KEY_PREFIX="xaciona", XACIONA_WS_SHARED_CONNECTIONS="1",
                       XACIONA_WS_VALIDATION_METRICS="1")
            if os.environ.get("PYTHONPATH"):
                env["PYTHONPATH"] = os.environ["PYTHONPATH"]
            stage = "application"
            with application(env, identity["database"]) as (_, port, nonce):
                import httpx
                base = f"http://127.0.0.1:{port}"
                metrics = httpx.get(base + "/_pg95_metrics", trust_env=False,
                                    headers={"X-Pg95-Nonce": nonce}).json()
                stage = "load"
                async def get_metrics():
                    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                        response = await client.get(base + "/_pg95_metrics", headers={"X-Pg95-Nonce": nonce})
                        response.raise_for_status()
                        return response.json()["pool"]["application_metrics"]
                async def settle():
                    deadline = time.monotonic() + 60
                    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                        while True:
                            response = await client.get(base + "/_pg95_ws_metrics",
                                                        headers={"X-Pg95-Nonce": nonce})
                            response.raise_for_status()
                            state = response.json()
                            if not any(state.get(k, 0) for k in ("presence_tasks", "queues_pending")):
                                return
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Presence did not settle")
                            await asyncio.sleep(.1)
                def verify_denied(body):
                    import psycopg
                    with psycopg.connect(dbname=identity["database"], **identity["admin"]) as conn:
                        return conn.execute("SELECT count(*) FROM xaciona.messages WHERE body=%s",
                                            (body,)).fetchone()[0]
                with Sampler(identity, metrics["process_id"], base, nonce) as sampler:
                    report["workload"] = asyncio.run(load(port, group, sessions, args.max_connections,
                                                         get_metrics, verify_denied, args.permitted_only, settle))
                    deadline = time.monotonic() + 60
                    while True:
                        response = httpx.get(base + "/_pg95_ws_metrics", trust_env=False, timeout=30,
                                             headers={"X-Pg95-Nonce": nonce})
                        response.raise_for_status()
                        ws_metrics = response.json()
                        if not any(ws_metrics[k] for k in ("connections", "queues", "senders",
                                                           "renewals", "cleanup_tasks", "presence_tasks")):
                            break
                        if time.monotonic() >= deadline:
                            break
                        time.sleep(1)
                    report["websocket_metrics_after_cleanup"] = ws_metrics
                    report["redis_after_cleanup"] = lease_counts(identity, redis_url)
                    async def reconnect():
                        client = await asyncio.wait_for(connect(port, sessions[0][0]), 15)
                        await client.close()
                    try:
                        asyncio.run(reconnect())
                        report["reconnect_after_cleanup"] = True
                    except Exception:
                        report["reconnect_after_cleanup"] = False
                    time.sleep(5.1)  # Observe idle resources after connection cleanup.
                report["resources"] = sampler.report()
                workload = report["workload"]
                stages = workload["stages"]
                clean = not any(ws_metrics[k] for k in ("connections", "queues", "senders",
                                                         "renewals", "cleanup_tasks", "presence_tasks"))
                valid = (stages and stages[-1]["target"] == args.max_connections
                         and all(not s["rejected"] and not s["closed"] and not s["reader_errors"] for s in stages)
                         and all(not workload[k]["errors"] for k in ("quiet", "moderate", "heavy") if k in workload)
                         and clean and not ws_metrics.get("handler_failures")
                         and not ws_metrics.get("deadlock_statements")
                         and not sampler.errors and report["reconnect_after_cleanup"]
                         and not any(report["redis_after_cleanup"].values()))
                if not args.permitted_only:
                    flood = workload.get("flood", {})
                    valid = (valid and flood.get("accepted") == 6 and flood.get("close_code") == 1013
                             and flood.get("denied_database_rows") == 0
                             and not flood.get("denied_broadcast_observed", True))
                report["status"] = "passed" if valid else "failed"
    except Exception as exc:
        report["failed_stage"] = stage
        report["error_type"] = type(exc).__name__
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
