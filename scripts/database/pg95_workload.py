"""Bounded HTTP and WebSocket workload for the private PG-9.5 server."""
from __future__ import annotations

import asyncio
from collections import defaultdict, deque
import json
import math
import time


class Measurements:
    def __init__(self):
        self.samples = defaultdict(lambda: deque(maxlen=20000))
        self.counts = defaultdict(int)
        self.errors = defaultdict(int)

    def record(self, name, elapsed, failed=False):
        self.counts[name] += 1
        self.samples[name].append(elapsed * 1000)
        if failed:
            self.errors[name] += 1

    def report(self):
        result = {}
        for name, count in self.counts.items():
            values = sorted(self.samples[name])
            def pct(q):
                return round(values[max(0, math.ceil(q * len(values)) - 1)], 3)
            result[name] = {"count": count, "errors": self.errors.get(name, 0), "samples": len(values),
                            "p50_ms": pct(.5), "p95_ms": pct(.95), "p99_ms": pct(.99)}
        return result


class WorkloadFailure(RuntimeError):
    """Contains an operation name and status only."""


async def run_workload(port: int, workers: int, seconds: float, password: str, nonce: str) -> dict:
    import httpx
    from websockets.legacy.client import connect

    if not 2 <= workers <= 16 or not 1 <= seconds <= 3600:
        raise ValueError("Workers must be 2–16 and duration 1–3600 seconds")
    base = f"http://127.0.0.1:{port}"
    metrics = Measurements()
    clients, sockets, readers = [], [], []
    pending = {}
    next_send = {}
    reader_errors = []
    closing = set()
    pong = asyncio.Event()
    started = time.monotonic()

    async def request(client, name, method, path, **kwargs):
        before = time.monotonic()
        try:
            response = await client.request(method, path, **kwargs)
            if response.status_code >= 400:
                raise WorkloadFailure(f"{name}: HTTP {response.status_code}")
        except Exception:
            metrics.record(name, time.monotonic() - before, True)
            raise
        metrics.record(name, time.monotonic() - before)
        return response

    async def read_socket(index, ws):
        try:
            async for raw in ws:
                event = json.loads(raw)
                if event.get("type") == "pong":
                    pong.set()
                if event.get("type") == "message":
                    body = event.get("message", {}).get("body")
                    item = pending.get(body)
                    if item:
                        item[0].add(index)
                        if item[1] <= item[0]:
                            item[2].set()
        except Exception:
            pass  # The finally block records every unexpected socket termination.
        finally:
            if index not in closing:
                reader_errors.append("unexpected_disconnect")

    async def open_socket(index):
        cookie = "; ".join(f"{k}={v}" for k, v in clients[index].cookies.items())
        ws = await connect(f"ws://127.0.0.1:{port}/ws", origin=base,
                           extra_headers={"Cookie": cookie}, open_timeout=10, close_timeout=3,
                           max_size=2**20)
        return ws, asyncio.create_task(read_socket(index, ws))

    async def send(index, group, body, recipients, operation):
        # Model legitimate senders within the WebSocket session refill rate.
        # The dedicated security tests exercise deliberate flooding separately.
        await asyncio.sleep(max(0, next_send.get(index, 0) - time.monotonic()))
        next_send[index] = time.monotonic() + 1.5
        event = asyncio.Event()
        pending[body] = (set(), set(recipients), event)
        before = time.monotonic()
        try:
            await sockets[index].send(json.dumps({"type": "send", "group_id": group, "body": body}))
            await asyncio.wait_for(event.wait(), timeout=15)
        except Exception:
            metrics.record(operation, time.monotonic() - before, True)
            raise
        finally:
            pending.pop(body, None)
        metrics.record(operation, time.monotonic() - before)

    try:
        for i in range(workers):
            client = httpx.AsyncClient(base_url=base, trust_env=False, timeout=20,
                                       headers={"Origin": base})
            clients.append(client)
            await request(client, "login", "POST", "/api/login",
                          json={"username": f"pg95_user_{i}", "password": password})
            csrf = client.cookies.get("oc_csrf")
            if not csrf:
                raise WorkloadFailure("login: missing CSRF cookie")
            client.headers["X-Xaciona-CSRF"] = csrf
        groups = (await request(clients[0], "groups", "GET", "/api/groups")).json()
        if isinstance(groups, dict):
            groups = groups.get("groups", [])
        group = next((g["id"] for g in groups if g.get("name") == "PG95 workload"), None)
        if group is None:
            raise WorkloadFailure("seed group missing")
        await request(clients[0], "sessions", "GET", "/api/me/sessions")
        grant = (await request(clients[0], "security_verify", "POST", "/api/me/security/verify",
                               json={"password": password, "action_scope": "account.sessions.revoke_others"})).json()["grant"]
        await request(clients[0], "revoke_others", "POST", "/api/me/sessions/revoke-others",
                      headers={"X-Xaciona-Step-Up": grant})
        await request(clients[0], "group_favorite", "POST", f"/api/groups/{group}/favorite")
        for i in range(workers):
            ws, reader = await open_socket(i)
            sockets.append(ws)
            readers.append(reader)
        dm = (await request(clients[0], "direct_open", "POST", "/api/dm",
                            json={"user_id": (await request(clients[1], "account", "GET", "/api/me")).json()["id"]})).json()["id"]
        await send(0, dm, "pg95-direct", (0, 1), "direct_delivery")
        closing.add(0)
        await sockets[0].close()
        await readers[0]
        closing.remove(0)
        sockets[0], readers[0] = await open_socket(0)
        before = time.monotonic()
        pong.clear()
        await sockets[0].send('{"type":"ping"}')
        await asyncio.wait_for(pong.wait(), timeout=10)
        metrics.record("reconnect", time.monotonic() - before)
        poll = (await request(clients[0], "poll_create", "POST", f"/api/groups/{group}/polls",
                              json={"question": "PG95 poll", "options": ["A", "B", "C"]})).json()["poll_id"]
        options = (await request(clients[1], "poll_results", "GET", f"/api/polls/{poll}/votes")).json()["options"]
        await asyncio.gather(*(request(clients[i], "poll_vote", "POST", f"/api/polls/{poll}/vote",
                              json={"option_ids": [options[i % len(options)]["id"]]})
                              for i in range(workers)))
        payload = b"PG95 synthetic file payload"
        upload = (await request(clients[0], "upload_start", "POST", "/api/uploads",
                                json={"group_id": group, "name": "pg95.txt", "size": len(payload)})).json()["id"]
        await request(clients[0], "upload_chunk", "PUT", f"/api/uploads/{upload}?offset=0", content=payload)
        message = (await request(clients[0], "upload_complete", "POST",
                                 f"/api/uploads/{upload}/complete")).json()
        downloaded = await request(clients[1], "download", "GET", f"/api/files/{upload}")
        if downloaded.content != payload:
            raise WorkloadFailure("download: content mismatch")
        partial = (await request(clients[0], "partial_start", "POST", "/api/uploads",
                                 json={"group_id": group, "name": "partial.txt", "size": 20})).json()["id"]
        await request(clients[0], "partial_chunk", "PUT", f"/api/uploads/{partial}?offset=0", content=b"partial")
        await request(clients[0], "partial_cancel", "DELETE", f"/api/uploads/{partial}")
        before = time.monotonic()
        response = await clients[0].get(f"/api/uploads/{partial}")
        metrics.record("partial_absent", time.monotonic() - before, response.status_code != 404)
        if response.status_code != 404:
            raise WorkloadFailure("partial cleanup: upload still present")

        deadline = time.monotonic() + seconds
        async def worker(index):
            iteration = 0
            while time.monotonic() < deadline:
                await request(clients[index], "history", "GET", f"/api/groups/{group}/messages?limit=20")
                await request(clients[index], "security_status", "GET", "/api/me/security/status")
                await send(index, group, f"pg95-{index}-{iteration}", range(workers), "group_fanout")
                iteration += 1
                await asyncio.sleep(.15)
        load_start = time.monotonic()
        outcomes = await asyncio.gather(*(worker(i) for i in range(workers)), return_exceptions=True)
        elapsed = time.monotonic() - load_start
        failures = [type(item).__name__ for item in outcomes if isinstance(item, BaseException)]
        closing.update(range(workers))
        for ws in sockets:
            await ws.close()
        await asyncio.gather(*readers, return_exceptions=True)
        sockets.clear()
        readers.clear()
        for client in clients:
            await request(client, "logout", "POST", "/api/logout")
        operations = metrics.report()
        total = sum(metrics.counts.values())
        errors = sum(metrics.errors.values())
        load_count = sum(metrics.counts[name] for name in ("history", "security_status", "group_fanout"))
        return {"status": "passed" if not failures and not reader_errors and not metrics.errors else "failed",
                "load_seconds": round(elapsed, 3), "total_seconds": round(time.monotonic() - started, 3),
                "load_operations_per_second": round(load_count / elapsed, 3),
                "total_operations": total, "error_rate": round(errors / total, 6) if total else None,
                "successful_operations": total - errors, "failed_operations": errors,
                "operations": operations, "worker_failures": failures,
                "socket_errors": len(reader_errors), "file_verified": True}
    finally:
        closing.update(range(workers))
        await asyncio.gather(*(ws.close() for ws in sockets), return_exceptions=True)
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)
