"""Live PostgreSQL runtime acceptance harness for XACIONA PG-3.9.11.

Exercises the real FastAPI lifespan, PostgreSQL pool lifecycle, maintenance-task
cancellation, WebSocket hub cleanup, repeated startup/shutdown, and persistence.
No users, sessions, files, or other application rows are created or changed by
this harness. The only simulated WebSocket is an in-memory probe object.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(os.environ.get("XACIONA_PG39_PROJECT_ROOT", "")).resolve()
if not PROJECT_ROOT.is_dir():
    raise SystemExit("XACIONA_PG39_PROJECT_ROOT must point to the XACIONA project root")
sys.path.insert(0, str(PROJECT_ROOT))

import psycopg  # noqa: E402
from app import main as core  # noqa: E402
from app.audit import verify_chain  # noqa: E402
from app.database.config import load_database_settings  # noqa: E402
from app.database import manager as database_manager  # noqa: E402

EXPECTED_DATABASE = "xaciona_pg39_test"
EXPECTED_ROLE = "xaciona_app"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 5432
TEST_DATA_DIR = Path(os.environ.get("XACIONACHAT_DATA", "")).resolve()
REPORT_PATH = Path(os.environ.get("XACIONA_PG39_REPORT", "")).resolve()
RUN_ID = uuid.uuid4().hex[:12]
CYCLES = 3

RESULTS: dict[str, Any] = {
    "run_id": RUN_ID,
    "phase": "PG-3.9.11",
    "database": EXPECTED_DATABASE,
    "runtime_role": EXPECTED_ROLE,
    "status": "running",
    "cycles_requested": CYCLES,
    "cycles_completed": 0,
    "checks": [],
    "cleanup": {"status": "not_required", "reason": "No database or filesystem fixtures are created."},
}


def emit(message: str) -> None:
    print(message, flush=True)


def require(condition: Any, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def passed(name: str, detail: str | None = None) -> None:
    item: dict[str, Any] = {"name": name, "status": "passed"}
    if detail:
        item["detail"] = detail
    RESULTS["checks"].append(item)
    emit(f"   PASS: {name}" + (f" — {detail}" if detail else ""))


class PoolRollbackCapture(logging.Handler):
    """Capture Psycopg pool safety rollbacks without changing its behaviour."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.rollback_messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if "rolling back returned connection" in message.casefold():
            self.rollback_messages.append(message)


class ProbeWebSocket:
    """Small in-memory stand-in to exercise Hub.close_all() without a client."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self.close_code: int | None = None
        self.close_reason: str | None = None

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = True
        self.close_code = code
        self.close_reason = reason


def _connect_kwargs(settings) -> dict[str, Any]:
    values: dict[str, Any] = {
        "host": settings.postgres_host,
        "port": settings.postgres_port,
        "dbname": settings.postgres_database,
        "user": settings.postgres_user,
        "password": settings.postgres_password,
        "connect_timeout": 5,
        "application_name": "xaciona-pg39-shutdown-observer",
        "options": "-c search_path=xaciona",
    }
    if settings.postgres_ssl_mode:
        values["sslmode"] = settings.postgres_ssl_mode
    return values


def observer_query(settings, sql: str, parameters: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    """Run a short read-only probe on a direct observer connection."""
    with psycopg.connect(**_connect_kwargs(settings)) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        row = connection.execute(sql, parameters).fetchone()
        return tuple(row) if row is not None else ()


def app_pool_connection_count(settings) -> int:
    row = observer_query(
        settings,
        """
        SELECT COUNT(*)
        FROM pg_catalog.pg_stat_activity
        WHERE datname = current_database()
          AND usename = current_user
          AND application_name = 'xaciona'
          AND pid <> pg_backend_pid()
        """,
    )
    return int(row[0])


def persistence_snapshot(settings) -> dict[str, Any]:
    """Capture non-secret durable state to compare before/after restarts."""
    with psycopg.connect(**_connect_kwargs(settings)) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM xaciona.sessions")
            session_count = int(cursor.fetchone()[0])
            cursor.execute(
                "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM xaciona.security_audit_events"
            )
            audit_count, audit_max_id = (int(value) for value in cursor.fetchone())
            cursor.execute(
                "SELECT last_event_id, chain_head, state_mac "
                "FROM xaciona.security_audit_chain_state WHERE id=1"
            )
            chain = cursor.fetchone()
            require(chain is not None, "Audit chain state row is missing")
            cursor.execute("SELECT COUNT(*) FROM xaciona.rate_limit_buckets")
            limiter_count = int(cursor.fetchone()[0])
            cursor.execute(
                "SELECT COUNT(*) FROM xaciona.security_verification_grants"
            )
            grant_count = int(cursor.fetchone()[0])
    return {
        "session_count": session_count,
        "audit_count": audit_count,
        "audit_max_id": audit_max_id,
        "audit_last_event_id": int(chain[0]),
        "audit_chain_head_sha256": hashlib.sha256(str(chain[1]).encode()).hexdigest(),
        "audit_state_mac_sha256": hashlib.sha256(str(chain[2]).encode()).hexdigest(),
        "rate_limit_bucket_count": limiter_count,
        "verification_grant_count": grant_count,
    }


def key_fingerprints(settings) -> dict[str, str]:
    result: dict[str, str] = {}
    for filename in ("audit.key", "rate_limit.key"):
        path = settings.data_dir / filename
        require(path.is_file(), f"Required isolated key file is missing: {filename}")
        data = path.read_bytes()
        require(len(data) == 32, f"Unexpected key length for {filename}")
        result[filename] = hashlib.sha256(data).hexdigest()
    return result


def pool_stats(pool) -> dict[str, int]:
    raw = pool.get_stats()
    return {str(key): int(value) for key, value in raw.items() if isinstance(value, (int, bool))}


async def run_cycle(settings, cycle_number: int, previous_backend, rollback_capture: PoolRollbackCapture):
    maintenance_task: asyncio.Task | None = None
    backend = None
    pool = None
    socket = ProbeWebSocket()
    probe_user_id = 9_110_000 + cycle_number
    probe_session_id = f"pg39-shutdown-{RUN_ID}-{cycle_number}"

    require(not core.hub.conns and not core.hub.session_conns and not core.hub.socket_sessions,
            "Hub has live WebSocket entries before startup")

    emit(f"\n--- Shutdown cycle {cycle_number}/{CYCLES} ---")
    async with core.app.router.lifespan_context(core.app):
        backend = core.get_database_backend()
        require(backend.name == "postgresql", "FastAPI lifespan selected a non-PostgreSQL backend")
        pool = backend._pool
        require(pool is not None, "FastAPI startup did not initialize a PostgreSQL pool")
        require(not bool(pool.closed), "PostgreSQL pool is closed while FastAPI is running")
        if previous_backend is not None:
            require(backend is not previous_backend, "Backend instance was reused after shutdown")
        maintenance_tasks = [
            task for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and task.get_name() == "xaciona-maintenance"
            and not task.done()
        ]
        require(len(maintenance_tasks) == 1,
                f"Expected exactly one maintenance task, found {len(maintenance_tasks)}")
        maintenance_task = maintenance_tasks[0]
        require(core._upload_chunk_semaphore is not None,
                "Upload semaphore was not initialized during lifespan startup")
        require(core._signup_body_semaphore is not None,
                "Signup semaphore was not initialized during lifespan startup")

        with core.db() as connection:
            identity = connection.execute(
                "SELECT current_database(), current_user"
            ).fetchone()
            require(str(identity[0]) == EXPECTED_DATABASE, "Lifespan DB operation reached the wrong database")
            require(str(identity[1]) == EXPECTED_ROLE, "Lifespan DB operation used the wrong runtime role")
            connection.execute("SELECT COUNT(*) FROM sessions").fetchone()

        stats = pool_stats(pool)
        size = stats.get("pool_size")
        available = stats.get("pool_available")
        waiting = stats.get("requests_waiting", 0)
        require(size is not None and size >= 2, f"Unexpected PostgreSQL pool size stats: {stats}")
        require(available == size,
                f"Connections are still checked out before shutdown (pool_size={size}, pool_available={available})")
        require(waiting == 0, f"Pool has queued requests before shutdown: {waiting}")

        await core.hub.add(probe_user_id, probe_session_id, socket)  # type: ignore[arg-type]
        require(socket in core.hub.socket_sessions, "Hub did not register shutdown probe socket")
        await asyncio.sleep(0)  # allow the named maintenance task to enter its initial sleep

        chain_result: dict[str, Any]
        with core.db() as connection:
            chain_result = verify_chain(connection)
        require(chain_result.get("status") == "verified",
                f"Audit chain verification failed during cycle {cycle_number}: {chain_result.get('reason')}")

        passed(
            f"Cycle {cycle_number}: FastAPI lifespan starts a fresh PostgreSQL pool and maintenance task",
            f"pool_size={size}, idle={available}, waiting={waiting}",
        )
        passed(
            f"Cycle {cycle_number}: DB transaction contexts return all pool connections idle",
            f"pool_available={available}/{size}",
        )
        passed(
            f"Cycle {cycle_number}: Audit chain remains valid while application is running",
            f"{chain_result.get('checked_events', 0)} events checked",
        )
        passed(
            f"Cycle {cycle_number}: WebSocket hub probe registered for shutdown cleanup",
            "in-memory probe only; no real client or DB row created",
        )

    # The FastAPI lifespan context has now executed its real finally block.
    require(maintenance_task is not None and maintenance_task.done() and maintenance_task.cancelled(),
            f"Cycle {cycle_number}: maintenance task was not cancelled and joined")
    remaining_maintenance = [
        task for task in asyncio.all_tasks()
        if task is not asyncio.current_task()
        and task.get_name() == "xaciona-maintenance"
        and not task.done()
    ]
    require(not remaining_maintenance, f"Cycle {cycle_number}: leaked maintenance task remains")
    require(socket.closed and socket.close_code == 1001,
            f"Cycle {cycle_number}: hub did not close its WebSocket during shutdown")
    require(not core.hub.conns and not core.hub.session_conns and not core.hub.socket_sessions,
            f"Cycle {cycle_number}: WebSocket hub indexes were not cleared")
    require(core._upload_chunk_semaphore is None and core._signup_body_semaphore is None,
            f"Cycle {cycle_number}: runtime semaphores were not reset")
    require(pool is not None and bool(pool.closed), f"Cycle {cycle_number}: Psycopg pool did not close")
    require(backend is not None and backend._pool is None,
            f"Cycle {cycle_number}: backend retained a reference to the closed pool")
    require(not database_manager._BACKEND_CACHE,
            f"Cycle {cycle_number}: database backend cache was not cleared")

    # A second close must be harmless, and no new cached backend may be left.
    core.close_database_backend()
    require(not database_manager._BACKEND_CACHE,
            f"Cycle {cycle_number}: repeated close left cached backend instances")

    leaked_connections = app_pool_connection_count(settings)
    require(leaked_connections == 0,
            f"Cycle {cycle_number}: {leaked_connections} app-named PostgreSQL connection(s) remain after pool close")

    passed(
        f"Cycle {cycle_number}: Maintenance task cancellation and join",
        "task done, cancelled, and no named maintenance task remains",
    )
    passed(
        f"Cycle {cycle_number}: WebSocket hub and runtime semaphores cleaned up",
        "hub indexes empty; semaphores reset; probe closed with code 1001",
    )
    passed(
        f"Cycle {cycle_number}: PostgreSQL pool and backend cache closed",
        "pool.closed=True; backend._pool=None; backend cache empty",
    )
    passed(
        f"Cycle {cycle_number}: No PostgreSQL pool connections leaked",
        "pg_stat_activity shows zero xaciona_app connections with application_name=xaciona",
    )

    return backend


async def run_lifespan_acceptance(settings, rollback_capture: PoolRollbackCapture) -> None:
    previous_backend = None
    baseline_snapshot = persistence_snapshot(settings)
    baseline_keys = key_fingerprints(settings)
    require(app_pool_connection_count(settings) == 0,
            "Another XACIONA process is already connected to the isolated test DB; stop it before this acceptance run")

    for cycle in range(1, CYCLES + 1):
        previous_backend = await run_cycle(settings, cycle, previous_backend, rollback_capture)
        current_snapshot = persistence_snapshot(settings)
        require(current_snapshot == baseline_snapshot,
                f"Persistent database state changed unexpectedly across cycle {cycle}")
        require(key_fingerprints(settings) == baseline_keys,
                f"Security key files changed across cycle {cycle}")
        RESULTS["cycles_completed"] = cycle
        RESULTS.setdefault("persistence", []).append({
            "cycle": cycle,
            "database_snapshot": current_snapshot,
            "security_key_files_unchanged": True,
        })
        passed(
            f"Cycle {cycle}: Sessions, security state, audit state and rate-limit state persist unchanged",
            f"sessions={current_snapshot['session_count']}, audit_events={current_snapshot['audit_count']}, "
            f"rate_limit_buckets={current_snapshot['rate_limit_bucket_count']}",
        )


def save_report() -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(RESULTS, indent=2, sort_keys=True), encoding="utf-8")


def main() -> int:
    settings = load_database_settings()
    require(settings.backend == "postgresql", "Configured backend is not PostgreSQL")
    require(settings.postgres_database == EXPECTED_DATABASE, "Refusing to test a non-PG-3.9 database")
    require(settings.postgres_user == EXPECTED_ROLE, "Refusing to test using a role other than xaciona_app")
    require(settings.postgres_host == EXPECTED_HOST and settings.postgres_port == EXPECTED_PORT,
            "Unexpected PostgreSQL endpoint")
    require(settings.postgres_pool_min_size == 2 and settings.postgres_pool_max_size == 4,
            "Unexpected PG-3.9 test pool bounds")
    require(settings.data_dir.resolve() == TEST_DATA_DIR,
            "Configured application data directory does not match isolated PG-3.9 directory")
    require(TEST_DATA_DIR.name == "PG39-TestData", "Unexpected test data directory")
    require(REPORT_PATH.is_absolute() and REPORT_PATH.parent == (TEST_DATA_DIR / "reports"),
            "Acceptance report must be saved inside the isolated PG-3.9 reports directory")
    require(REPORT_PATH != Path.cwd(), "Invalid report path")
    require(not os.environ.get("XACIONA_DISABLE_BACKGROUND_MAINTENANCE", "").strip().casefold()
            in {"1", "true", "yes", "on"},
            "Background maintenance is disabled; runner must enable it for shutdown acceptance")

    baseline_keys = key_fingerprints(settings)
    observer_identity = observer_query(
        settings,
        "SELECT current_database(), current_user, current_setting('application_name')",
    )
    require(observer_identity[0] == EXPECTED_DATABASE and observer_identity[1] == EXPECTED_ROLE,
            "Observer connection reached an unexpected database or role")

    emit("============================================")
    emit(" XACIONA PG-3.9.11 SHUTDOWN ACCEPTANCE")
    emit("============================================")
    emit(f"Backend:       {settings.backend}")
    emit(f"Database:      {settings.postgres_database}")
    emit(f"Runtime role:  {settings.postgres_user}")
    emit(f"Endpoint:      {settings.postgres_host}:{settings.postgres_port}")
    emit(f"Pool:          min={settings.postgres_pool_min_size}, max={settings.postgres_pool_max_size}, timeout={settings.postgres_pool_timeout}s")
    emit(f"Data directory:{settings.data_dir}")
    emit(f"Run ID:        {RUN_ID}")
    emit("Frontend:      untouched; no frontend files are written")

    rollback_capture = PoolRollbackCapture()
    pool_logger = logging.getLogger("psycopg.pool")
    original_pool_logger_level = pool_logger.level
    pool_logger.addHandler(rollback_capture)
    pool_logger.setLevel(logging.WARNING)

    try:
        require(not core.hub.conns and not core.hub.session_conns and not core.hub.socket_sessions,
                "Hub is not empty before acceptance")
        asyncio.run(run_lifespan_acceptance(settings, rollback_capture))
        if rollback_capture.rollback_messages:
            RESULTS["transaction_reset_warnings"] = len(rollback_capture.rollback_messages)
            RESULTS["transaction_reset_warning_examples"] = rollback_capture.rollback_messages[:3]
            raise AssertionError(
                f"{len(rollback_capture.rollback_messages)} pool 'rolling back returned connection' warning(s) remain; inspect transaction scopes"
            )
        RESULTS["transaction_reset_warnings"] = 0
        passed(
            "No Psycopg pool INTRANS return warnings during startup, DB probes or shutdown",
            "health_check explicitly rolls back its read transaction before returning the pooled lease",
        )
        RESULTS["status"] = "passed"
        emit("\n============================================")
        emit(" PG-3.9.11 SHUTDOWN: ALL PASSED")
        emit("============================================")
        return 0
    except Exception as exc:
        RESULTS["status"] = "failed"
        RESULTS["error"] = f"{type(exc).__name__}: {exc}"
        emit(f"\nFAIL: {type(exc).__name__}: {exc}")
        return 1
    finally:
        pool_logger.removeHandler(rollback_capture)
        pool_logger.setLevel(original_pool_logger_level)
        try:
            # Ensure a failure cannot leave an app-owned pool cached.
            core.close_database_backend()
        except Exception as exc:
            RESULTS["final_backend_close_error"] = f"{type(exc).__name__}: {exc}"
            RESULTS["status"] = "failed"
        try:
            if not database_manager._BACKEND_CACHE:
                RESULTS["backend_cache_empty_at_exit"] = True
        except Exception:
            pass
        try:
            save_report()
            emit(f"Acceptance report: {REPORT_PATH}")
        except Exception as exc:
            RESULTS["status"] = "failed"
            emit(f"WARNING: Could not write acceptance report: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
