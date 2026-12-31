"""Private loopback application entry point for the PG-9.5 runner."""
import os
import asyncio
import logging
import concurrent.futures
import threading
import time


def main():
    import uvicorn
    from app.main import app
    from app.ws_security import WS_MAX_MESSAGE_BYTES
    from app.db import db, get_database_backend
    from app.config import TMP_DIR
    from fastapi import Header, HTTPException
    import hmac

    expected = os.environ["XACIONA_PG95_DATABASE"]
    nonce = os.environ["XACIONA_PG95_NONCE"]
    if (os.environ.get("XACIONA_DB_USER") != "xaciona_app"
            or os.environ.get("XACIONA_DB_NAME") != expected
            or not expected.startswith("xaciona_pg95_load_") or not expected.endswith("_test")):
        raise RuntimeError("Invalid private application target")

    def identity():
        with db() as conn:
            row = conn.execute("SELECT current_database(),session_user,ssl FROM pg_catalog.pg_stat_ssl "
                               "WHERE pid=pg_backend_pid()").fetchone()
        if not row or tuple(row) != (expected, "xaciona_app", True):
            raise RuntimeError("Unexpected database identity or transport")
        return {"nonce": nonce}

    def authorize(value):
        if not value or not hmac.compare_digest(value, nonce):
            raise HTTPException(status_code=404)

    def metrics(x_pg95_nonce: str | None = Header(default=None)):
        authorize(x_pg95_nonce)
        backend = get_database_backend()
        with db() as conn:
            row = conn.execute("SELECT numbackends,xact_commit,xact_rollback,deadlocks,blks_read,blks_hit "
                               "FROM pg_catalog.pg_stat_database WHERE datname=current_database()").fetchone()
        names = ("connections", "commits", "rollbacks", "deadlocks", "blocks_read", "blocks_hit")
        return {"process_id": os.getpid(), "pool": backend.pool_diagnostics(), "database": dict(zip(names, row)) if row else None,
                "temporary_upload_files": sum(1 for p in TMP_DIR.iterdir() if p.is_file())}

    def audit(x_pg95_nonce: str | None = Header(default=None)):
        authorize(x_pg95_nonce)
        from app.audit import verify_chain
        with db() as conn:
            result = verify_chain(conn)
        return {"status": result.get("status")}

    def saturation(x_pg95_nonce: str | None = Header(default=None)):
        authorize(x_pg95_nonce)
        backend = get_database_backend()
        release = threading.Event()
        ready = threading.Barrier(5, timeout=8)

        def hold():
            conn = backend.connect()
            try:
                ready.wait()
                release.wait(5)
            finally:
                conn.close()

        def extra():
            try:
                conn = backend.connect()
            except Exception as exc:
                return type(exc).__name__
            else:
                conn.close()
                return "unexpected_checkout"

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
            holders = [executor.submit(hold) for _ in range(4)]
            try:
                ready.wait()
                pending = executor.submit(extra)
                time.sleep(0.2)
                waiting = backend.pool_diagnostics().get("derived", {}).get("waiting_requests")
                outcome = pending.result(timeout=4)
            finally:
                release.set()
            for future in holders:
                future.result(timeout=5)
        return {"waiting_observed": waiting, "extra_checkout": outcome,
                "recovered": backend.health_check()}

    def shutdown(x_pg95_nonce: str | None = Header(default=None)):
        authorize(x_pg95_nonce)
        threading.Timer(.2, lambda: setattr(server, "should_exit", True)).start()
        return {"stopping": True}

    app.add_api_route("/_pg95_identity", identity, methods=["GET"], include_in_schema=False)
    app.add_api_route("/_pg95_metrics", metrics, methods=["GET"], include_in_schema=False)
    app.add_api_route("/_pg95_audit", audit, methods=["GET"], include_in_schema=False)
    app.add_api_route("/_pg95_saturation", saturation, methods=["POST"], include_in_schema=False)
    app.add_api_route("/_pg95_shutdown", shutdown, methods=["POST"], include_in_schema=False)
    server_type = uvicorn.Server
    if os.environ.get("XACIONA_WS_VALIDATION_METRICS") == "1":
        from app.main import hub
        failures = {}
        deadlock_statements = {}
        from app.database.backends.postgresql_connection import PostgreSQLConnection
        original_execute = PostgreSQLConnection.execute

        def observed_execute(self, sql, *args, **kwargs):
            try:
                return original_execute(self, sql, *args, **kwargs)
            except Exception as exc:
                if type(exc).__name__ == "DeadlockDetected":
                    # Report only known table names, never SQL parameters or text.
                    lowered = sql.lower()
                    table = next((name for name in ("conversation_user_state", "messages",
                                 "user_settings", "rate_limit_buckets", "groups")
                                  if name in lowered), "other")
                    key = sql.lstrip().split(None, 1)[0].upper() + ":" + table
                    deadlock_statements[key] = deadlock_statements.get(key, 0) + 1
                raise

        PostgreSQLConnection.execute = observed_execute

        class FailureCounter(logging.Handler):
            def emit(self, record):
                if record.msg == "WebSocket handler failed (%s)" and record.args:
                    name = str(record.args[0])
                    failures[name] = failures.get(name, 0) + 1

        counter = FailureCounter()
        logging.getLogger("xaciona.security").addHandler(counter)
        peaks = {"connections": 0, "queues": 0, "queue_depth": 0, "queued_bytes": 0,
                 "senders": 0, "renewals": 0, "cleanup_tasks": 0, "event_loop_lag_ms": 0.0}

        async def observe():
            loop = asyncio.get_running_loop()
            while True:
                expected = loop.time() + .05
                await asyncio.sleep(.05)
                peaks["event_loop_lag_ms"] = max(peaks["event_loop_lag_ms"], (loop.time() - expected) * 1000)
                values = {"connections": len(hub.socket_sessions), "queues": len(hub._queues),
                          "queue_depth": max((q.qsize() for q in hub._queues.values()), default=0),
                          "queued_bytes": max(hub._queued_bytes.values(), default=0),
                          "senders": len(hub._senders), "renewals": len(hub._renewals),
                          "cleanup_tasks": len(hub._cleanup_tasks)}
                for key, value in values.items():
                    peaks[key] = max(peaks[key], value)

        def ws_metrics(x_pg95_nonce: str | None = Header(default=None)):
            authorize(x_pg95_nonce)
            presence = getattr(hub, "_presence_task", None)
            return {"peaks": dict(peaks), "handler_failures": dict(failures),
                    "deadlock_statements": dict(deadlock_statements),
                    "queues_pending": sum(hub._queued_bytes.values()),
                    "connections": len(hub.socket_sessions),
                    "queues": len(hub._queues), "senders": len(hub._senders),
                    "renewals": len(hub._renewals), "cleanup_tasks": len(hub._cleanup_tasks),
                    "presence_tasks": int(presence is not None and not presence.done())}

        app.add_api_route("/_pg95_ws_metrics", ws_metrics, methods=["GET"], include_in_schema=False)

        async def backpressure_probe(user_id: int, x_pg95_nonce: str | None = Header(default=None)):
            """Generate bounded synthetic traffic for the private transport test."""
            authorize(x_pg95_nonce)
            if user_id < 1 or user_id not in hub.conns:
                raise HTTPException(status_code=404)
            payload = {"type": "validation_probe", "data": "x" * 32768}
            count = 0
            for _ in range(512):
                if user_id not in hub.conns:
                    break
                await hub.send_to_users([user_id], payload)
                count += 1
                await asyncio.sleep(.001)
            return {"sent": count, "disconnected": user_id not in hub.conns}

        app.add_api_route("/_pg95_ws_backpressure", backpressure_probe,
                          methods=["POST"], include_in_schema=False)

        class ObservedServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                self.observer = asyncio.create_task(observe())

            async def shutdown(self, sockets=None):
                self.observer.cancel()
                await asyncio.gather(self.observer, return_exceptions=True)
                await super().shutdown(sockets)

        server_type = ObservedServer

    server = server_type(uvicorn.Config(app, host="127.0.0.1",
        port=int(os.environ["XACIONA_PG95_HTTP_PORT"]), ws="websockets", ws_max_size=WS_MAX_MESSAGE_BYTES,
        access_log=False, log_level="critical"))
    server.run()


if __name__ == "__main__":
    main()
