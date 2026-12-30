"""Compose the XACIONA FastAPI application and register domain routers."""
from __future__ import annotations

import json
import asyncio
import base64
import binascii
import hashlib
import hmac
import ipaddress
import logging
import struct
import secrets
import zipfile
import calendar
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from functools import lru_cache

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .request_security import (
    AllowedHostMiddleware, configured_allowed_hosts, CSRF_COOKIE, CSRF_HEADER,
    csrf_token_hash, new_csrf_token, set_csrf_cookie, clear_csrf_cookie,
    configured_setup_token, setup_remote_access_enabled, setup_request_is_loopback, setup_token_matches,
)
from .config import (
    CHUNK_SIZE, DATA_DIR, DB_PATH, FILES_DIR, MAX_FILE_BYTES, MAX_MESSAGE_CHARS,
    MIN_PASSWORD_CHARS, SESSION_SECONDS, TMP_DIR, SERVER_STORAGE_MIN_GB,
    SERVER_STORAGE_MAX_GB, SERVER_STORAGE_STEP_GB, SERVER_STORAGE_RESERVE_GB, SERVER_STORAGE_RESERVE_BYTES,
    MAX_ACTIVE_UPLOADS_PER_USER, MAX_ACTIVE_UPLOADS_SERVER, MAX_CONCURRENT_CHUNK_REQUESTS,
    MIN_FREE_DISK_BYTES, UPLOAD_CHUNK_BYTES, UPLOAD_STALE_SECONDS, TRUSTED_PROXY_CIDRS,
)
from .db import (
    db, init_db, initialize_database, get_database_backend,
    database_health_check, close_database_backend,
)
from .audit import initialize_audit_key, initialize_audit_chain, archive_expired_events, verify_chain
from .sql import update_allowlisted_row
from .hub import Hub
from .security import hash_password, hash_token, new_token, verify_password
from .rate_limit import (
    POLICIES as RATE_LIMIT_POLICIES, initialize_key as initialize_rate_limit_key,
    consume_request_budget, check_failure_rules, record_failures, clear_failure_buckets,
    cleanup_rate_limit_data, dashboard_summary as rate_limit_dashboard_summary,
    mask_address as _mask_security_address, cache_login_challenge,
    get_login_challenge_cache, record_login_challenge_attempt, clear_login_challenge_cache,
)
from cryptography.fernet import Fernet
import qrcode
try:
    import psutil
except ImportError:  # keep the server's messaging path importable if monitoring extras are missing
    psutil = None
from qrcode.image.svg import SvgPathImage

STATIC_DIR = Path(__file__).parent / "static"
logger = logging.getLogger("xaciona.security")
AUDIT_SEVERITIES = {"informational", "low", "medium", "high", "critical"}
COOKIE = "oc_session"
TOTP_CHALLENGE_COOKIE = "oc_2fa_challenge"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ROLES = {"admin", "member", "readonly"}
hub = Hub()
_upload_chunk_semaphore: asyncio.Semaphore | None = None
_signup_body_semaphore: asyncio.Semaphore | None = None
MAX_SIGNUP_BODY_BYTES = 42 * 1024 * 1024  # 30 MiB avatar after base64 expansion plus JSON overhead
MAX_CONCURRENT_SIGNUP_BODIES = 3

def now() -> int:
    return int(time.time())

def cleanup_expired_sessions() -> int:
    """Remove expired database sessions; live sockets independently revalidate."""
    with db() as c:
        cur = c.execute("DELETE FROM sessions WHERE expires_at<=?", (now(),))
        return int(cur.rowcount or 0)

def add_calendar_months(timestamp: int, months: int) -> int:
    current = datetime.fromtimestamp(timestamp, timezone.utc)
    month_index = current.month - 1 + months
    year = current.year + month_index // 12
    month = month_index % 12 + 1
    day = min(current.day, calendar.monthrange(year, month)[1])
    return int(current.replace(year=year, month=month, day=day).timestamp())

def cleanup_security_layer4_data() -> int:
    """Prune one-use grants and recovery codes; archive audit history through signed checkpoints."""
    timestamp = now()
    with db() as c:
        grants = c.execute(
            "DELETE FROM security_verification_grants WHERE expires_at<=? OR consumed_at IS NOT NULL",
            (timestamp,),
        ).rowcount
        c.execute(
            "DELETE FROM totp_recovery_codes WHERE used_at IS NOT NULL AND used_at<?",
            (timestamp - 365 * 86400,),
        )
    try:
        with db() as c:
            archived = archive_expired_events(c, timestamp)
        if archived:
            logger.info("Archived %s expired security audit events behind a signed integrity checkpoint", archived)
    except Exception:
        # Preserve all audit records when integrity cannot be confirmed. This
        # maintenance failure must be visible but should not block unrelated jobs.
        logger.exception("Security audit retention was skipped because integrity verification failed")
    return int(grants or 0)

from .lifecycle import lifespan

app = FastAPI(title="XACIONA", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

from .server_monitor import (
    _storage_limit_bytes, _storage_snapshot, _gpu_snapshot, _server_monitor_snapshot, _admin_user_overview,
)
from .auth_context import (
    auth_context_from_token, user_from_token, current_session_context, current_user,
    _session_device_label, _trusted_proxy_networks, _request_ip, _safe_user_agent, admin_user,
)
from .privacy import (
    public_user, VISIBILITY_VALUES, PRIVACY_FIELDS, ensure_user_settings, is_contact,
    can_view_user_field, public_user_for, visible_online_ids, is_blocked_between,
)
from .redis_ephemeral import initialize as initialize_redis_ephemeral, close as close_redis_ephemeral
from .rate_limit_helpers import (
    _rate_limit_reject, _request_budget_or_429, _login_failure_rules, _totp_failure_rules,
    _reauth_failure_rules, _check_failure_limit, _record_failed_verification,
    _clear_failed_verification, _check_reauth_allowed,
)
from .security_factors import (
    _user_totp_ready, _start_session, _totp_fernet, _totp_code, _verify_totp,
    _audit_security_event, _normalize_recovery_code, _recovery_code_hash,
    _generate_recovery_codes, _consume_recovery_code, _valid_step_up_scope,
    _require_step_up, _scope_target_id, _rotate_current_session, _online_admin_ids,
    _notify_admins_of_join_request,
)
from .chat_services import (
    check_username, check_password, create_user, get_group, role_of, require_member,
    can_post, can_manage, member_ids, group_dict, MESSAGE_SQL, message_dict,
    viewer_message_dict, store_message, _message_for_member, _discard_file_if_unused,
)

from .middleware import security
app.middleware("http")(security)
# Host protection is outermost and applies to both HTTP and WebSocket ASGI scopes.
app.add_middleware(AllowedHostMiddleware, allowed_hosts=configured_allowed_hosts())
from .maintenance import maintenance_http
app.middleware("http")(maintenance_http)


SESSION_ACTIVITY_TOUCH_SECONDS = 45
WS_SESSION_REVALIDATE_SECONDS = 20
STEP_UP_GRANT_SECONDS = 120
ADMIN_2FA_ALLOWLIST = {
    ("POST", "/api/setup"),  # first-run is still guarded by the one-time database check
    ("GET", "/api/setup-status"),
    ("GET", "/api/me"),
    ("GET", "/api/me/security/status"),
    ("GET", "/api/me/security/csrf"),
    ("POST", "/api/me/totp/setup"),
    ("POST", "/api/me/totp/enable"),
    ("POST", "/api/logout"),
}

hub.presence_filter = visible_online_ids











@app.get("/healthz", include_in_schema=False)
def healthz():
    """Minimal readiness probe: deliberately exposes no host or database details."""
    return {"status": "ok"}

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

from .routes.auth import router as auth_router, parse_profile_avatar
from .routes.security import router as security_router
from .routes.account_sessions import router as account_sessions_router
from .routes.account_profile import router as account_profile_router
from .routes.account_lifecycle import router as account_lifecycle_router
from .routes.admin_accounts import router as admin_accounts_router
from .routes.admin_join_requests import router as admin_join_requests_router
from .routes.admin_server import router as admin_server_router
from .routes.groups import router as groups_router
from .routes.messages import router as messages_router
from .routes.polls import router as polls_router
from .routes.audit import router as audit_router
from .routes.websocket import router as websocket_router
from .routes.uploads import (
    router as uploads_router, cleanup_expired_messages, cleanup_stale_uploads,
)
from .routes.file_approvals import router as file_approvals_router

for _router in (
    auth_router, security_router, account_sessions_router, account_profile_router, account_lifecycle_router,
    admin_accounts_router, admin_join_requests_router, admin_server_router, groups_router,
    messages_router, polls_router, audit_router, websocket_router, uploads_router, file_approvals_router,
):
    app.include_router(_router)


# FastAPI 0.137.2+ stores included routers as nested route contexts instead of
# flattening every APIRoute into app.routes. Use the public iterator when present;
# fall back to the flat route list on older FastAPI versions.
try:
    from fastapi.routing import iter_route_contexts as _iter_route_contexts
except ImportError:  # FastAPI versions before 0.137.2
    _iter_route_contexts = None


def _effective_http_route_pairs():
    if _iter_route_contexts is not None:
        for _context in _iter_route_contexts(app.routes):
            _route = getattr(_context, "route", None)
            if _route is None:
                _route = getattr(_context, "original_route", None)
            _path = getattr(_context, "path", None) or getattr(_route, "path", None)
            _methods = (
                getattr(_context, "methods", None)
                or getattr(_route, "methods", None)
                or ()
            )
            if _path:
                for _method in _methods:
                    yield str(_method).upper(), _path
        return

    for _route in app.routes:
        _path = getattr(_route, "path", None)
        _methods = getattr(_route, "methods", None) or ()
        if _path:
            for _method in _methods:
                yield str(_method).upper(), _path


# Fail fast if the poll API is accidentally omitted during route registration.
# This turns a confusing browser-side 404 into a clear startup error.
_required_poll_routes = {
    ("POST", "/api/polls/create"),
    ("GET", "/api/polls/{poll_id}/votes"),
    ("POST", "/api/polls/{poll_id}/vote"),
}
_registered_routes = set(_effective_http_route_pairs())
_missing_poll_routes = _required_poll_routes - _registered_routes
if _missing_poll_routes:
    logger.error(
        "Poll API routes missing after registration: %s",
        ", ".join(f"{method} {path}" for method, path in sorted(_missing_poll_routes)),
    )
else:
    logger.info("Poll API routes registered successfully")
