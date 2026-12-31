"""Private loopback application entry point for the PG-9.5 runner."""
import os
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
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1",
        port=int(os.environ["XACIONA_PG95_HTTP_PORT"]), ws="websockets", ws_max_size=WS_MAX_MESSAGE_BYTES,
        access_log=False, log_level="critical"))
    server.run()


if __name__ == "__main__":
    main()
