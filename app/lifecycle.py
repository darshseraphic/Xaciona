from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI

from . import main as core


async def _run_maintenance_jobs() -> None:
    from .maintenance import maintenance_active
    if maintenance_active():
        return
    jobs = (
        core.cleanup_expired_messages,
        core.cleanup_stale_uploads,
        core.cleanup_expired_sessions,
        core.cleanup_rate_limit_data,
        core.cleanup_security_layer4_data,
    )
    for job in jobs:
        try:
            await core.run_in_threadpool(job)
        except Exception:
            core.logger.exception("Background maintenance task %s failed", job.__name__)


async def _upload_cleanup_loop() -> None:
    await asyncio.sleep(30)
    while True:
        await _run_maintenance_jobs()
        await asyncio.sleep(60 * 60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    maintenance_task = None
    try:
        from .maintenance import block_until_restart, maintenance_active
        if maintenance_active():
            core.logger.info("XACIONA startup held in maintenance without database initialization")
            with block_until_restart():
                yield
            return
        backend = core.get_database_backend()
        core.logger.info(
            "XACIONA startup: initializing %s database and applying schema migrations",
            backend.name,
        )
        core.initialize_database()
        if not core.database_health_check():
            raise RuntimeError("The configured XACIONA database failed its startup health check.")
        core.logger.info("XACIONA startup: database initialization and health check completed")

        from .pg7_startup_guard import assert_pg7_audit_chain_ready
        assert_pg7_audit_chain_ready(core)

        core.logger.info("XACIONA startup: initializing tamper-evident security audit logging")
        with core.db() as audit_conn:
            audit_conn.execute("BEGIN IMMEDIATE")
            core.initialize_audit_key(audit_conn)
            core.initialize_audit_chain(audit_conn)

        core.logger.info("XACIONA startup: verifying persistent rate-limit key")
        core.initialize_rate_limit_key()
        redis_available = core.initialize_redis_ephemeral()
        from .ws_security import validate_worker_configuration
        validate_worker_configuration(redis_available)
        from .ws_bus import bus
        await bus.start(core.hub)
        core.logger.info("XACIONA Redis ephemeral auth service available=%s", redis_available)
        core._upload_chunk_semaphore = asyncio.Semaphore(core.MAX_CONCURRENT_CHUNK_REQUESTS)
        core._signup_body_semaphore = asyncio.Semaphore(core.MAX_CONCURRENT_SIGNUP_BODIES)
        disable_maintenance = core.os.environ.get("XACIONA_DISABLE_BACKGROUND_MAINTENANCE", "").strip().casefold() in {
            "1", "true", "yes", "on",
        }
        if not disable_maintenance:
            maintenance_task = asyncio.create_task(
                _upload_cleanup_loop(), name="xaciona-maintenance"
            )
        core.logger.info(
            "XACIONA startup complete; database backend=%s; HTTP and WebSocket listeners may accept connections",
            backend.name,
        )
        yield
    finally:
        if maintenance_task is not None:
            maintenance_task.cancel()
            try:
                await maintenance_task
            except asyncio.CancelledError:
                pass
        try:
            await core.hub.close_all()
        finally:
            from .ws_bus import bus
            await bus.stop()
            core._upload_chunk_semaphore = None
            core._signup_body_semaphore = None
            try:
                core.close_redis_ephemeral()
            except Exception:
                core.logger.exception("XACIONA Redis ephemeral service shutdown failed")
            try:
                core.close_database_backend()
            except Exception:
                core.logger.exception("XACIONA database backend shutdown failed")
