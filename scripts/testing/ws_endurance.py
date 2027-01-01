"""Measure quiet WebSocket latency and an isolated connection-churn soak.

Only a newly provisioned PostgreSQL cluster is used. The caller must supply a
disposable loopback Redis instance through XACIONA_WS_VALIDATION_REDIS_URL.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import urlsplit

from scripts.database.pg95_disposable import private_cluster
from scripts.database.pg95_load import application
from scripts.testing.ws_validation import Sampler, connect, percentiles, seed_sessions


async def exercise(port, group, sessions, seconds, nonce):
    import httpx

    clients = []
    latencies = []
    sent = cycles = 0
    base = f"http://127.0.0.1:{port}"
    async with httpx.AsyncClient(trust_env=False, timeout=10) as http:
        async def state():
            response = await http.get(base + "/_pg95_ws_metrics", headers={"X-Pg95-Nonce": nonce})
            response.raise_for_status()
            return response.json()

        try:
            for pair in sessions[:10]:
                clients.append(await connect(port, pair[0]))
            started = time.monotonic()
            next_send = started
            next_cycle = started + 60
            while time.monotonic() - started < seconds:
                now = time.monotonic()
                if now >= next_cycle:
                    index = cycles % len(clients)
                    await clients[index].close()
                    clients[index] = await connect(port, sessions[index][0])
                    cycles += 1
                    next_cycle = time.monotonic() + 60
                client = clients[sent % len(clients)]
                body = "endurance-" + secrets.token_hex(12)
                start = time.monotonic()
                await client.ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
                await client.wait_body(body, timeout=15)
                latencies.append((time.monotonic() - start) * 1000)
                sent += 1
                next_send += 0.2 if seconds < 1800 else 2
                await asyncio.sleep(max(0, next_send - time.monotonic()))
            return {"latency": percentiles(latencies), "sent": sent, "reconnect_cycles": cycles,
                    "elapsed_seconds": round(time.monotonic() - started, 2), "active": await state()}
        finally:
            await asyncio.gather(*(client.close() for client in clients), return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--openssl", type=Path, required=True)
    parser.add_argument("--soak-seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.soak_seconds < 1:
        parser.error("soak duration must be positive")
    url = os.environ.get("XACIONA_WS_VALIDATION_REDIS_URL", "")
    parsed = urlsplit(url)
    if parsed.scheme != "redis" or parsed.hostname != "127.0.0.1" or not parsed.port:
        parser.error("a disposable loopback Redis URL is required")
    report = {"scope": "private PostgreSQL and loopback Redis", "status": "failed",
              "soak_seconds_requested": args.soak_seconds, "quiet_runs": []}
    stage = "provision"
    try:
        with private_cluster(args.pg_bin, args.openssl, 4) as (env, identity):
            group, sessions = seed_sessions(identity, 10)
            env.update(XACIONA_REDIS_ENABLED="1", XACIONA_REDIS_URL=url,
                       XACIONA_REDIS_KEY_PREFIX="xaciona", XACIONA_WS_SHARED_CONNECTIONS="1",
                       XACIONA_WS_VALIDATION_METRICS="1")
            import httpx
            for index in range(4):
                stage = "quiet" if index < 3 else "soak"
                print(f"Starting {stage} run {index + 1}", file=sys.stderr, flush=True)
                with application(env, identity["database"]) as (proc, port, nonce):
                    base = f"http://127.0.0.1:{port}"
                    with Sampler(identity, proc.pid, base, nonce) as sampler:
                        result = asyncio.run(exercise(port, group, sessions,
                                                      24 if index < 3 else args.soak_seconds, nonce))
                        time.sleep(5)
                    result["resources"] = sampler.report()
                    with httpx.Client(trust_env=False, timeout=10) as client:
                        response = client.get(base + "/_pg95_ws_metrics", headers={"X-Pg95-Nonce": nonce})
                        response.raise_for_status()
                        result["after_cleanup"] = response.json()
                    if index < 3:
                        report["quiet_runs"].append(result)
                    else:
                        report["soak"] = result
                    state = result["after_cleanup"]
                    if (sampler.errors or state.get("handler_failures") or
                            any(state.get(k, 0) for k in ("connections", "queues", "senders", "renewals", "cleanup_tasks"))):
                        raise RuntimeError("Resource cleanup or sampling failed")
            report["status"] = "passed"
    except Exception as exc:
        report.update(failed_stage=stage, error_type=type(exc).__name__)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
