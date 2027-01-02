"""Compare quiet WebSocket latency using only a disposable PostgreSQL cluster.

The baseline directory must contain the same pg95 server harness as this checkout.
No credentials are accepted or written to the report.
"""
import argparse
import asyncio
import contextlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time

from scripts.database.pg95_disposable import private_cluster
from scripts.database.pg95_load import application, free_port, wait_identity
from scripts.testing.ws_validation import connect, percentiles, seed_sessions


@contextlib.contextmanager
def baseline_application(root, env, database):
    import httpx
    port, nonce = free_port(), secrets.token_hex(32)
    child = dict(env, XACIONA_PG95_HTTP_PORT=str(port), XACIONA_PG95_NONCE=nonce,
                 XACIONA_PG95_DATABASE=database)
    proc = subprocess.Popen([sys.executable, "-m", "scripts.database.pg95_server"], cwd=root,
                            env=child, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ready = False
    try:
        wait_identity(proc, port, nonce)
        ready = True
        yield proc, port, nonce
    finally:
        if proc.poll() is None:
            if ready:
                try:
                    httpx.post(f"http://127.0.0.1:{port}/_pg95_shutdown", trust_env=False,
                               timeout=3, headers={"X-Pg95-Nonce": nonce,
                               "Origin": f"http://127.0.0.1:{port}"})
                except httpx.HTTPError:
                    pass
            else:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


async def measure(port, group, sessions, slot):
    clients, values = [], []
    try:
        for pair in sessions[:10]:
            clients.append(await connect(port, pair[slot]))
        await asyncio.sleep(2)
        for i in range(120):
            client = clients[i % len(clients)]
            body = "comparison-" + secrets.token_hex(12)
            start = time.monotonic()
            await client.ws.send(json.dumps({"type": "send", "group_id": group, "body": body}))
            await client.wait_body(body, timeout=15)
            values.append((time.monotonic() - start) * 1000)
            await asyncio.sleep(.25)
        return percentiles(values)
    finally:
        await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", required=True, type=Path)
    parser.add_argument("--baseline-label", required=True)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--openssl", required=True, type=Path)
    args = parser.parse_args()
    baseline = args.baseline_root.resolve()
    if not (baseline / "scripts/database/pg95_server.py").is_file():
        parser.error("Baseline must contain the PostgreSQL workload server")
    report = {"scope": "single worker, Redis disabled, private PostgreSQL, 10 clients",
              "baseline": args.baseline_label, "runs": []}
    try:
        with private_cluster(args.pg_bin.resolve(), args.openssl.resolve(), 4) as (env, identity):
            env.update(XACIONA_REDIS_ENABLED="0", XACIONA_WS_SHARED_CONNECTIONS="0")
            group, sessions = seed_sessions(identity, 10)
            for pair in range(3):
                result = {}
                order = ("baseline", "current") if pair % 2 == 0 else ("current", "baseline")
                for label in order:
                    print(f"Run {pair + 1} {label}", file=sys.stderr, flush=True)
                    server = (baseline_application(baseline, env, identity["database"])
                              if label == "baseline" else application(env, identity["database"]))
                    with server as (_, port, _):
                        result[label] = asyncio.run(measure(port, group, sessions, int(label == "current")))
                    time.sleep(3)
                result["p95_overhead_percent"] = round(
                    (result["current"]["p95_ms"] / result["baseline"]["p95_ms"] - 1) * 100, 2)
                report["runs"].append(result)
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error_type=type(exc).__name__)
    print(json.dumps(report, indent=2))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    sys.exit(main())
