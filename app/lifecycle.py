from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI

from . import main as core


async def _run_maintenance_jobs() -> None:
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
    core.logger.info("XACIONA startup: applying database schema and migrations")
    core.init_db()
    core.logger.info("XACIONA startup: initializing tamper-evident security audit logging")
    with core.db() as audit_conn:
        audit_conn.execute("BEGIN IMMEDIATE")
        core.initialize_audit_key(audit_conn)
        core.initialize_audit_chain(audit_conn)
    core.logger.info("XACIONA startup: verifying persistent rate-limit key")
    core.initialize_rate_limit_key()
    core._upload_chunk_semaphore = asyncio.Semaphore(core.MAX_CONCURRENT_CHUNK_REQUESTS)
    core._signup_body_semaphore = asyncio.Semaphore(core.MAX_CONCURRENT_SIGNUP_BODIES)
    disable_maintenance = core.os.environ.get("XACIONA_DISABLE_BACKGROUND_MAINTENANCE", "").strip().casefold() in {
        "1", "true", "yes", "on",
    }
    maintenance_task = None if disable_maintenance else asyncio.create_task(
        _upload_cleanup_loop(), name="xaciona-maintenance"
    )
    core.logger.info("XACIONA startup complete; HTTP and WebSocket listeners may accept connections")
    try:
        yield
    finally:
        await core.hub.close_all()
        if maintenance_task is not None:
            maintenance_task.cancel()
            try:
                await maintenance_task
            except asyncio.CancelledError:
                pass
        core._upload_chunk_semaphore = None
        core._signup_body_semaphore = None
