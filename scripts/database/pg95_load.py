"""Run bounded PG-9.5 application tests on a newly created private PostgreSQL 18 cluster.

No existing database or server URL can be supplied. Results exclude credentials,
payloads and driver error messages. The private cluster is stopped and removed.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

from scripts.database.pg95_disposable import ROOT, clean_environment, command, private_cluster
from scripts.database.pg95_provenance import database_provenance, finish_git_provenance, git_snapshot
from scripts.database.pg95_workload import run_workload, WorkloadFailure


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def application(env, database):
    import httpx
    port, nonce = free_port(), secrets.token_hex(32)
    child = dict(env, XACIONA_PG95_HTTP_PORT=str(port), XACIONA_PG95_NONCE=nonce,
                 XACIONA_PG95_DATABASE=database)
    proc = subprocess.Popen([sys.executable, "-m", "scripts.database.pg95_server"], cwd=ROOT,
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
                    with httpx.Client(trust_env=False, timeout=3) as client:
                        client.post(f"http://127.0.0.1:{port}/_pg95_shutdown",
                                    headers={"X-Pg95-Nonce": nonce, "Origin": f"http://127.0.0.1:{port}"})
                except httpx.HTTPError:
                    pass
            else:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def wait_identity(proc, port, nonce):
    import httpx
    deadline = time.monotonic() + 40
    with httpx.Client(trust_env=False, timeout=2) as client:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("Private application exited before readiness")
            try:
                response = client.get(f"http://127.0.0.1:{port}/_pg95_identity")
                if response.status_code == 200 and response.json().get("nonce") == nonce:
                    return
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(.25)
    raise RuntimeError("Private application readiness timed out")


def database_probe(env, identity):
    import psycopg
    opts = dict(host="127.0.0.1", port=identity["port"], dbname=identity["database"],
                user="xaciona_app", password=env["XACIONA_DB_PASSWORD"], sslmode="verify-full",
                sslrootcert=env["XACIONA_DB_SSL_ROOT_CERT"], gssencmode="disable", connect_timeout=5)
    with psycopg.connect(**opts) as first, psycopg.connect(**opts) as second:
        for conn in (first, second):
            row = conn.execute("SELECT current_database(),session_user,ssl FROM pg_stat_ssl "
                               "WHERE pid=pg_backend_pid()").fetchone()
            if row != (identity["database"], "xaciona_app", True):
                raise RuntimeError("Unexpected transaction probe target")
        gid = first.execute("SELECT id FROM xaciona.groups WHERE name='PG95 workload' FOR UPDATE").fetchone()[0]
        second.execute("SET LOCAL lock_timeout='200ms'")
        try:
            second.execute("SELECT id FROM xaciona.groups WHERE id=%s FOR UPDATE", (gid,))
        except psycopg.errors.LockNotAvailable:
            second.rollback()
        else:
            raise RuntimeError("Expected lock contention was not observed")
        first.execute("UPDATE xaciona.groups SET name='PG95 rollback probe' WHERE id=%s", (gid,))
        first.rollback()
        if second.execute("SELECT name FROM xaciona.groups WHERE id=%s", (gid,)).fetchone()[0] != "PG95 workload":
            raise RuntimeError("Rollback verification failed")
        second.rollback()
    return {"lock_timeout_observed": True, "rollback_verified": True, "tls_verified": True}


def resource_sample(pid):
    import psutil
    proc = psutil.Process(pid)
    return {"application_rss_bytes": proc.memory_info().rss,
            "application_cpu_seconds": sum(proc.cpu_times()[:2]),
            "application_threads": proc.num_threads()}


class ResourceSampler:
    """Sample the private processes and pool while traffic runs."""
    def __init__(self, app_pid, cluster, url, headers):
        self.app_pid, self.cluster, self.url, self.headers = app_pid, cluster, url, headers
        self.stop = threading.Event()
        self.samples = []
        self.failures = 0
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        import httpx
        import psutil
        with httpx.Client(trust_env=False, timeout=5, headers=self.headers) as client:
            while not self.stop.is_set():
                try:
                    response = client.get(self.url + "/_pg95_metrics")
                    response.raise_for_status()
                    metrics = response.json()
                    # Windows virtualenv launchers can have a different PID from the server.
                    self.app_pid = metrics["process_id"]
                    postmaster = int((self.cluster / "postmaster.pid").read_text().splitlines()[0])
                    pg = psutil.Process(postmaster)
                    processes = [pg, *pg.children(recursive=True)]
                    pg_rss = 0
                    pg_cpu = 0.0
                    for proc in processes:
                        try:
                            pg_rss += proc.memory_info().rss
                            pg_cpu += sum(proc.cpu_times()[:2])
                        except psutil.NoSuchProcess:
                            pass
                    self.samples.append({**resource_sample(self.app_pid),
                        "postgres_rss_sum_bytes": pg_rss,
                        "postgres_cpu_seconds_sum": pg_cpu,
                        "elapsed_seconds": time.monotonic() - self.started,
                        "pool_waiting": metrics["pool"].get("derived", {}).get("waiting_requests"),
                        "database_connections": (metrics["database"] or {}).get("connections")})
                except Exception:
                    self.failures += 1
                self.stop.wait(1)

    def __enter__(self):
        self.started = time.monotonic()
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=10)
        if self.thread.is_alive():
            raise RuntimeError("Resource sampler did not stop")

    def report(self):
        keys = ("application_rss_bytes", "application_cpu_seconds", "application_threads",
                "postgres_rss_sum_bytes", "postgres_cpu_seconds_sum", "pool_waiting", "database_connections")
        growth = {key: self.samples[-1][key] - self.samples[0][key]
                  for key in ("application_rss_bytes", "postgres_rss_sum_bytes")
                  if self.samples}
        return {"samples": len(self.samples), "failed_samples": self.failures,
                "rss_growth_bytes": growth,
                "time_series": self.samples,
                "first_sample": self.samples[0] if self.samples else None,
                "last_sample": self.samples[-1] if self.samples else None,
                "maxima": {key: max((s[key] for s in self.samples if s[key] is not None), default=None)
                           for key in keys},
                "postgres_rss_note": "Sum of process RSS may double-count shared pages.",
                "postgres_cpu_note": "Sum of live process CPU seconds; exited processes can reduce the total."}


def run(pg_bin, openssl, workers, seconds):
    import httpx
    report = {"phase": "PG-9.5", "status": "failed", "workers": workers,
              "requested_seconds": seconds, "production_acceptance": False}
    stage = "provision"
    git_start = None
    try:
        stage = "git_provenance"
        git_start = git_snapshot()
        stage = "provision"
        with private_cluster(pg_bin, openssl, workers) as (env, identity):
            stage = "database_provenance"
            report["provenance"] = database_provenance(identity)
            stage = "application_start"
            with application(env, identity["database"]) as (proc, port, nonce):
                url = f"http://127.0.0.1:{port}"
                headers = {"X-Pg95-Nonce": nonce, "Origin": url}
                with httpx.Client(trust_env=False, timeout=20, headers=headers) as client:
                    def check(path, method="GET"):
                        response = client.request(method, url + path)
                        if response.status_code != 200:
                            raise RuntimeError(f"Private probe HTTP {response.status_code}")
                        return response.json()
                    stage = "pool_saturation"
                    report["pool_saturation"] = check("/_pg95_saturation", "POST")
                    if (not report["pool_saturation"]["recovered"]
                            or report["pool_saturation"]["extra_checkout"] != "DatabaseConnectionError"):
                        raise RuntimeError("Pool saturation did not recover as expected")
                    stage = "transactions"
                    report["transactions"] = database_probe(env, identity)
                    stage = "workload"
                    initial = check("/_pg95_metrics")
                    before = resource_sample(initial["process_id"])
                    report["database_before"] = initial["database"]
                    with ResourceSampler(initial["process_id"], identity["cluster"], url, headers) as sampler:
                        report["workload"] = asyncio.run(run_workload(
                            port, workers, seconds, env["XACIONA_PG95_PASSWORD"], nonce))
                    report["resource_samples"] = sampler.report()
                    if not sampler.samples:
                        raise RuntimeError("Resource telemetry unavailable")
                    after = resource_sample(initial["process_id"])
                    report["resources"] = {"before": before, "after": after}
                    final = check("/_pg95_metrics")
                    report["database_after"] = final["database"]
                    report["pool"] = final["pool"]
                    report["temporary_upload_files"] = final["temporary_upload_files"]
                    if report["temporary_upload_files"]:
                        raise RuntimeError("Partial upload cleanup left temporary files")
                    report["audit"] = check("/_pg95_audit")
                    if report["audit"].get("status") != "verified":
                        raise RuntimeError("Audit verification failed")
                    stage = "database_restart"
                    suffix = ".exe" if os.name == "nt" else ""
                    ctl = str(pg_bin / ("pg_ctl" + suffix))
                    cluster = identity["cluster"]
                    command([ctl, "-D", str(cluster), "-m", "fast", "-w", "stop"], clean_environment())
                    command([ctl, "-D", str(cluster), "-l", str(identity["root"] / "postgres.log"),
                             "-w", "start", "-o", f"-p {identity['port']}"], clean_environment())
                    wait_identity(proc, port, nonce)
                    report["database_reconnection"] = True
                    report["audit_after_reconnection"] = check("/_pg95_audit")["status"]
                    if report["audit_after_reconnection"] != "verified":
                        raise RuntimeError("Audit verification after reconnection failed")
            stage = "application_restart"
            with application(env, identity["database"]) as (_, port, nonce):
                with httpx.Client(trust_env=False, timeout=10) as client:
                    response = client.get(f"http://127.0.0.1:{port}/_pg95_audit",
                                          headers={"X-Pg95-Nonce": nonce})
                    if response.status_code != 200 or response.json().get("status") != "verified":
                        raise RuntimeError("Audit verification after application restart failed")
                report["application_restart"] = True
            report["status"] = report["workload"]["status"]
    except Exception as exc:
        report.update(failed_stage=stage, error_type=type(exc).__name__)
        if isinstance(exc, WorkloadFailure):
            report["detail"] = str(exc)
        elif isinstance(exc, RuntimeError) and str(exc) in {
                "initdb failed (exit 1)", "Private application exited before readiness",
                "Private application readiness timed out", "Pool saturation did not recover as expected"}:
            report["detail"] = str(exc)
    finally:
        if git_start is not None:
            report.setdefault("provenance", {}).update(finish_git_provenance(git_start))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--openssl", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--output", type=Path, required=True, help="New sanitized JSON report under artifacts")
    parser.add_argument("--run", action="store_true", required=True)
    args = parser.parse_args()
    if not 2 <= args.workers <= 16 or not 1 <= args.seconds <= 3600:
        parser.error("workers must be 2–16 and seconds 1–3600")
    output = args.output.resolve()
    if not output.is_relative_to((ROOT / "artifacts").resolve()) or output.exists():
        parser.error("output must be a new file under artifacts")
    output.parent.mkdir(parents=True, exist_ok=True)
    report = run(args.pg_bin.resolve(), args.openssl.resolve(), args.workers, args.seconds)
    report["timestamp_utc"] = datetime.now(timezone.utc).isoformat()
    with output.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"PG-9.5 private run: {report['status']}")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
