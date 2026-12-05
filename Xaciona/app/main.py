"""Xaciona server: login, groups with roles, live chat, resumable file sharing."""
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
import sqlite3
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

from .config import (
    CHUNK_SIZE, DATA_DIR, DB_PATH, FILES_DIR, MAX_FILE_BYTES, MAX_MESSAGE_CHARS,
    MIN_PASSWORD_CHARS, SESSION_SECONDS, TMP_DIR, SERVER_STORAGE_MIN_GB,
    SERVER_STORAGE_MAX_GB, SERVER_STORAGE_STEP_GB, SERVER_STORAGE_RESERVE_GB, SERVER_STORAGE_RESERVE_BYTES,
    MAX_ACTIVE_UPLOADS_PER_USER, MAX_ACTIVE_UPLOADS_SERVER, MAX_CONCURRENT_CHUNK_REQUESTS,
    MIN_FREE_DISK_BYTES, UPLOAD_CHUNK_BYTES, UPLOAD_STALE_SECONDS, TRUSTED_PROXY_CIDRS,
)
from .db import db, init_db
from .hub import Hub
from .security import hash_password, hash_token, new_token, verify_password
from .rate_limit import (
    POLICIES as RATE_LIMIT_POLICIES, initialize_key as initialize_rate_limit_key,
    consume_request_budget, check_failure_rules, record_failures, clear_failure_buckets,
    cleanup_rate_limit_data, dashboard_summary as rate_limit_dashboard_summary,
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
COOKIE = "oc_session"
TOTP_CHALLENGE_COOKIE = "oc_2fa_challenge"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ROLES = {"admin", "member", "readonly"}
hub = Hub()
_monitor_lock = threading.Lock()
_net_previous = None
_upload_chunk_semaphore: asyncio.Semaphore | None = None
_signup_body_semaphore: asyncio.Semaphore | None = None
MAX_SIGNUP_BODY_BYTES = 42 * 1024 * 1024  # 30 MiB avatar after base64 expansion plus JSON overhead
MAX_CONCURRENT_SIGNUP_BODIES = 3
_gpu_cache = {"at": 0.0, "value": {"available": False, "name": None,
                                      "utilization_percent": None,
                                      "memory_used_bytes": None,
                                      "memory_total_bytes": None}}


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


async def _run_maintenance_jobs() -> None:
    """Run housekeeping outside the event loop and never block server startup.

    The upload directory can contain many large files. Walking it, pruning
    expired messages, and cleaning limiter history are maintenance operations,
    not prerequisites for accepting HTTP connections.
    """
    jobs = (
        cleanup_expired_messages,
        cleanup_stale_uploads,
        cleanup_expired_sessions,
        cleanup_rate_limit_data,
    )
    for job in jobs:
        try:
            await run_in_threadpool(job)
        except Exception:
            logger.exception("Background maintenance task %s failed", job.__name__)


async def _upload_cleanup_loop() -> None:
    # Give the listener time to become usable before touching potentially large
    # message and upload stores. Then repeat the same maintenance hourly.
    await asyncio.sleep(30)
    while True:
        await _run_maintenance_jobs()
        await asyncio.sleep(60 * 60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _upload_chunk_semaphore, _signup_body_semaphore
    logger.info("XACIONA startup: applying database schema and migrations")
    init_db()
    logger.info("XACIONA startup: verifying persistent rate-limit key")
    initialize_rate_limit_key()
    _upload_chunk_semaphore = asyncio.Semaphore(MAX_CONCURRENT_CHUNK_REQUESTS)
    _signup_body_semaphore = asyncio.Semaphore(MAX_CONCURRENT_SIGNUP_BODIES)
    maintenance_task = asyncio.create_task(_upload_cleanup_loop(), name="xaciona-maintenance")
    logger.info("XACIONA startup complete; HTTP and WebSocket listeners may accept connections")
    try:
        yield
    finally:
        maintenance_task.cancel()
        try:
            await maintenance_task
        except asyncio.CancelledError:
            pass
        _upload_chunk_semaphore = None
        _signup_body_semaphore = None


app = FastAPI(title="XACIONA", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def _storage_limit_bytes(c) -> int:
    row = c.execute("SELECT value FROM server_settings WHERE key='storage_limit_gb'").fetchone()
    try:
        gb = int(row["value"]) if row else SERVER_STORAGE_MIN_GB
    except (TypeError, ValueError):
        gb = SERVER_STORAGE_MIN_GB
    gb = min(SERVER_STORAGE_MAX_GB, max(SERVER_STORAGE_MIN_GB, gb))
    return gb * 1024**3


def _storage_snapshot(c) -> dict:
    file_row = c.execute("SELECT COALESCE(SUM(size),0) AS bytes, COUNT(*) AS count FROM files").fetchone()
    upload_row = c.execute(
        "SELECT COALESCE(SUM(size),0) AS reserved, COALESCE(SUM(MAX(size-received,0)),0) AS remaining, "
        "COUNT(*) AS count FROM uploads"
    ).fetchone()
    file_bytes = int(file_row["bytes"] or 0)
    pending_bytes = int(upload_row["reserved"] or 0)
    used = file_bytes + pending_bytes
    quota = _storage_limit_bytes(c)
    hard_limit = quota + SERVER_STORAGE_RESERVE_BYTES
    reserve_used = min(SERVER_STORAGE_RESERVE_BYTES, max(0, used - quota))
    physical = shutil.disk_usage(DATA_DIR)
    return {
        "file_bytes": file_bytes,
        "file_count": int(file_row["count"] or 0),
        "pending_upload_bytes": pending_bytes,
        "pending_upload_remaining_bytes": int(upload_row["remaining"] or 0),
        "pending_upload_count": int(upload_row["count"] or 0),
        "used_bytes": used,
        "limit_bytes": quota,
        "reserve_bytes": SERVER_STORAGE_RESERVE_BYTES,
        "hard_limit_bytes": hard_limit,
        "free_to_limit_bytes": max(0, quota - used),
        "reserve_used_bytes": reserve_used,
        "reserve_remaining_bytes": max(0, SERVER_STORAGE_RESERVE_BYTES - reserve_used),
        "warning_active": used > quota,
        "over_limit": used > hard_limit,
        "physical_total_bytes": physical.total,
        "physical_used_bytes": physical.used,
        "physical_free_bytes": physical.free,
    }


def _gpu_snapshot() -> dict:
    global _gpu_cache
    now_mono = time.monotonic()
    with _monitor_lock:
        if now_mono - _gpu_cache["at"] < 8:
            return dict(_gpu_cache["value"])
        value = {"available": False, "name": None, "utilization_percent": None,
                 "memory_used_bytes": None, "memory_total_bytes": None}
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=1.5, check=True,
                creationflags=flags,
            )
            line = next((x.strip() for x in result.stdout.splitlines() if x.strip()), "")
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 4:
                value = {
                    "available": True,
                    "name": parts[0],
                    "utilization_percent": max(0.0, min(100.0, float(parts[1]))),
                    "memory_used_bytes": int(float(parts[2]) * 1024**2),
                    "memory_total_bytes": int(float(parts[3]) * 1024**2),
                }
        except (OSError, subprocess.SubprocessError, ValueError, StopIteration):
            pass
        _gpu_cache = {"at": now_mono, "value": value}
        return dict(value)


def _server_monitor_snapshot() -> dict:
    global _net_previous
    timestamp = time.time()
    if psutil is None:
        return {"available": False, "captured_at": int(timestamp), "error": "Install psutil to enable system monitoring."}
    cpu = psutil.cpu_percent(interval=None)
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    process = psutil.Process(os.getpid())
    process_memory = process.memory_info().rss
    process_cpu = process.cpu_percent(interval=None)
    net = psutil.net_io_counters()
    monotonic_now = time.monotonic()
    with _monitor_lock:
        previous = _net_previous
        _net_previous = (monotonic_now, net.bytes_sent, net.bytes_recv)
    tx_rate = rx_rate = 0.0
    if previous:
        elapsed = max(0.001, monotonic_now - previous[0])
        tx_rate = max(0.0, (net.bytes_sent - previous[1]) / elapsed)
        rx_rate = max(0.0, (net.bytes_recv - previous[2]) / elapsed)
    return {
        "available": True,
        "captured_at": int(timestamp),
        "cpu_percent": round(float(cpu), 1),
        "process_cpu_percent": round(float(process_cpu), 1),
        "ram_total_bytes": int(vm.total),
        "ram_used_bytes": int(vm.used),
        "ram_available_bytes": int(vm.available),
        "ram_percent": round(float(vm.percent), 1),
        "swap_total_bytes": int(swap.total),
        "swap_used_bytes": int(swap.used),
        "swap_percent": round(float(swap.percent), 1),
        "process_memory_bytes": int(process_memory),
        "network_rx_bytes_per_sec": round(rx_rate, 1),
        "network_tx_bytes_per_sec": round(tx_rate, 1),
        "network_rx_total_bytes": int(net.bytes_recv),
        "network_tx_total_bytes": int(net.bytes_sent),
        "gpu": _gpu_snapshot(),
    }


def _admin_user_overview(c) -> list[dict]:
    rows = c.execute(
        "SELECT u.id,u.username,u.display_name,u.is_admin,u.is_active,u.created_at, "
        "COALESCE(f.file_count,0) AS file_count,COALESCE(f.file_bytes,0) AS file_bytes, "
        "COALESCE(m.message_count,0) AS message_count "
        "FROM users u "
        "LEFT JOIN (SELECT uploader_id,COUNT(*) AS file_count,SUM(size) AS file_bytes "
        "FROM files GROUP BY uploader_id) f ON f.uploader_id=u.id "
        "LEFT JOIN (SELECT user_id,COUNT(*) AS message_count FROM messages GROUP BY user_id) m ON m.user_id=u.id "
        "ORDER BY u.username COLLATE NOCASE"
    ).fetchall()
    online_ids = set(hub.online_ids())
    result = []
    for user_row in rows:
        uid = user_row["id"]
        memberships = c.execute(
            "SELECT DISTINCT g.id,g.name,g.kind,peer.username AS peer_username "
            "FROM members m JOIN groups g ON g.id=m.group_id "
            "LEFT JOIN members pm ON pm.group_id=g.id AND pm.user_id<>m.user_id AND g.kind='dm' "
            "LEFT JOIN users peer ON peer.id=pm.user_id "
            "WHERE m.user_id=? ORDER BY g.name COLLATE NOCASE", (uid,)
        ).fetchall()
        group_names = []
        for membership in memberships:
            if membership["kind"] == "dm":
                label = f"DM: @{membership['peer_username']}" if membership["peer_username"] else "Direct message"
            else:
                label = membership["name"]
            group_names.append(label)
        result.append({
            "id": uid,
            "username": user_row["username"],
            "display_name": user_row["display_name"],
            "is_admin": bool(user_row["is_admin"]),
            "is_active": bool(user_row["is_active"]),
            "created_at": int(user_row["created_at"] or 0),
            "files_uploaded": int(user_row["file_count"] or 0),
            "file_bytes": int(user_row["file_bytes"] or 0),
            "messages_authored": int(user_row["message_count"] or 0),
            "groups": group_names,
            "activity": "online" if uid in online_ids and user_row["is_active"] else "offline",
        })
    return result


# ---------------------------------------------------------------- security middleware
@app.middleware("http")
async def security(request: Request, call_next):
    # Block cross-site writes: a page on another origin must not be able to act as the user.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)

    # Cheap source-level checks run before FastAPI parses JSON request bodies or
    # performs Argon2 verification. Auth routes fail closed if limiter storage is
    # unavailable; rate limiting is never silently bypassed.
    path = request.url.path
    method = request.method.upper()
    ip = _request_ip(request)
    request_rules: list[tuple[str, str, int, int]] = []
    if method == "POST" and path == "/api/setup":
        request_rules = [("setup_source", ip, 5, 900)]
    elif method == "POST" and path == "/api/login":
        request_rules = [("login_source", ip, 30, 300)]
    elif method == "POST" and path == "/api/login/2fa":
        request_rules = [("totp_source", ip, 30, 300)]
    elif method == "POST" and path == "/api/signup":
        request_rules = [("signup_source", ip, 5, 1800), ("signup_daily_source", ip, 20, 86400)]
    elif method == "POST" and path == "/api/join-request/status":
        request_rules = [("join_status_source", ip, 30, 60)]
    elif method == "POST" and path == "/api/join-request/resubmit":
        request_rules = [("join_resubmit_source", ip, 10, 1800)]
    elif method in {"POST", "PATCH", "DELETE"} and (
        path in {
            "/api/me/password", "/api/me/delete", "/api/me/deactivate",
            "/api/me/totp/setup", "/api/me/totp/enable", "/api/me/totp/disable",
            "/api/me/sessions/revoke-others",
        }
        or (method == "DELETE" and path.startswith("/api/me/sessions/"))
    ):
        request_rules = [("sensitive_source", ip, 20, 900)]

    try:
        for scope, key, limit, period in request_rules:
            retry = await run_in_threadpool(
                consume_request_budget, scope, key, limit, period, source_hint=ip
            )
            if retry:
                return JSONResponse(
                    {"detail": "Too many requests. Try again in a little while."},
                    status_code=429, headers={"Retry-After": str(retry), "Cache-Control": "no-store"},
                )

        # Signup accepts a base64 profile image, so cap the actual streamed body
        # instead of trusting Content-Length. This also covers chunked requests.
        if method == "POST" and path == "/api/signup":
            declared_length = request.headers.get("content-length")
            if declared_length is not None:
                try:
                    declared_length_value = int(declared_length)
                except ValueError:
                    return JSONResponse({"detail": "Invalid request length."}, status_code=400)
                if declared_length_value < 0 or declared_length_value > MAX_SIGNUP_BODY_BYTES:
                    return JSONResponse({"detail": "The signup request is too large."}, status_code=413)

            async def read_signup_body_bounded() -> JSONResponse | None:
                body = bytearray()
                async for part in request.stream():
                    if len(body) + len(part) > MAX_SIGNUP_BODY_BYTES:
                        return JSONResponse(
                            {"detail": "The signup request is too large."}, status_code=413,
                            headers={"Cache-Control": "no-store"},
                        )
                    body.extend(part)
                # Starlette's BaseHTTPMiddleware uses _CachedRequest; setting
                # _body tells its downstream receive wrapper to replay the
                # bounded bytes rather than an already-consumed empty stream.
                request._body = bytes(body)
                return None

            if _signup_body_semaphore is not None:
                async with _signup_body_semaphore:
                    body_error = await read_signup_body_bounded()
            else:
                body_error = await read_signup_body_bounded()
            if body_error is not None:
                return body_error
    except Exception:
        logger.exception("Persistent rate-limit service failed while processing %s", path)
        return JSONResponse(
            {"detail": "Security protection is temporarily unavailable. Please try again shortly."},
            status_code=503, headers={"Cache-Control": "no-store"},
        )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if not request.url.path.startswith("/api/files/"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob:; connect-src 'self' ws: wss:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
    return response


# ---------------------------------------------------------------- auth helpers
SESSION_ACTIVITY_TOUCH_SECONDS = 45
WS_SESSION_REVALIDATE_SECONDS = 20


def auth_context_from_token(token: str | None, *, touch: bool = True) -> dict | None:
    """Resolve a cookie token to its current database session and owning user.

    The database session row is authoritative for HTTP and WebSocket access.
    Only the token hash is read/stored; the raw cookie token is never returned.
    """
    if not token:
        return None
    token_digest = hash_token(token)
    timestamp = now()
    with db() as c:
        session_row = c.execute(
            "SELECT session_id,token_hash,user_id,created_at,expires_at,last_seen_at,user_agent,ip_address "
            "FROM sessions WHERE token_hash=? AND expires_at>?",
            (token_digest, timestamp),
        ).fetchone()
        if not session_row:
            return None
        user_row = c.execute("SELECT * FROM users WHERE id=?", (session_row["user_id"],)).fetchone()
        if not user_row:
            return None
        if not user_row["is_active"] and user_row["deactivated_until"] and user_row["deactivated_until"] <= timestamp:
            c.execute("UPDATE users SET is_active=1,deactivated_until=NULL WHERE id=?", (user_row["id"],))
            user_row = c.execute("SELECT * FROM users WHERE id=?", (user_row["id"],)).fetchone()
        if not user_row or not user_row["is_active"]:
            return None
        last_seen = int(session_row["last_seen_at"] or 0)
        if touch and timestamp - last_seen >= SESSION_ACTIVITY_TOUCH_SECONDS:
            c.execute("UPDATE sessions SET last_seen_at=? WHERE token_hash=? AND expires_at>?",
                      (timestamp, token_digest, timestamp))
            last_seen = timestamp
        session = {
            "session_id": session_row["session_id"],
            "token_hash": session_row["token_hash"],
            "user_id": session_row["user_id"],
            "created_at": session_row["created_at"],
            "expires_at": session_row["expires_at"],
            "last_seen_at": last_seen,
            "user_agent": session_row["user_agent"] or "",
            "ip_address": session_row["ip_address"] or "",
        }
        user = dict(user_row)
    return {"user": user, "session": session}


def user_from_token(token: str | None) -> dict | None:
    """Backward-compatible helper for existing internal call sites."""
    context = auth_context_from_token(token)
    return context["user"] if context else None


def current_session_context(request: Request) -> dict:
    context = auth_context_from_token(request.cookies.get(COOKIE))
    if not context:
        raise HTTPException(401, "Sign in to continue")
    return context


def current_user(context: dict = Depends(current_session_context)) -> dict:
    return context["user"]


def _session_device_label(user_agent: str | None) -> str:
    """Create a display-only browser/OS label from an untrusted user-agent string."""
    value = (user_agent or "")[:500]
    browser = "Unknown browser"
    if "Edg/" in value:
        browser = "Microsoft Edge"
    elif "OPR/" in value:
        browser = "Opera"
    elif "Firefox/" in value:
        browser = "Firefox"
    elif "Chrome/" in value and "Chromium/" not in value:
        browser = "Chrome"
    elif "Safari/" in value:
        browser = "Safari"
    operating_system = "Unknown device"
    if "Windows" in value:
        operating_system = "Windows"
    elif "Mac OS X" in value or "Macintosh" in value:
        operating_system = "macOS"
    elif "Android" in value:
        operating_system = "Android"
    elif "iPhone" in value or "iPad" in value:
        operating_system = "iOS"
    elif "Linux" in value:
        operating_system = "Linux"
    if browser == "Unknown browser" and operating_system == "Unknown device":
        return "Unknown device"
    if browser == "Unknown browser":
        return operating_system
    if operating_system == "Unknown device":
        return browser
    return f"{browser} on {operating_system}"


@lru_cache(maxsize=1)
def _trusted_proxy_networks():
    networks = []
    for item in TRUSTED_PROXY_CIDRS.split(","):
        value = item.strip()
        if not value:
            continue
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            logger.error("Ignoring invalid XACIONA_TRUSTED_PROXY_CIDRS entry: %s", value[:80])
    return tuple(networks)


def _request_ip(request: Request) -> str:
    """Resolve the client address, trusting forwarding headers only from configured proxies."""
    peer_text = (request.client.host if request.client else "")[:64]
    try:
        peer = ipaddress.ip_address(peer_text)
    except ValueError:
        return peer_text or "unknown"
    trusted = _trusted_proxy_networks()
    if not trusted or not any(peer in network for network in trusted):
        return str(peer)
    forwarded = request.headers.get("x-forwarded-for", "")
    if not forwarded:
        return str(peer)
    try:
        chain = [ipaddress.ip_address(part.strip()) for part in forwarded.split(",")]
    except ValueError:
        return str(peer)
    current = peer
    # Walk from the app-facing proxy toward the client, stopping at the first
    # untrusted hop. An arbitrary client cannot set this header unless its
    # immediate network peer is explicitly trusted above.
    for candidate in reversed(chain):
        if not any(current in network for network in trusted):
            break
        current = candidate
    return str(current)


def _safe_user_agent(request: Request) -> str:
    value = request.headers.get("user-agent", "")
    return "".join(ch for ch in value if ch >= " " and ch != "\x7f")[:500]


def admin_user(request: Request, user: dict = Depends(current_user)) -> dict:
    if not user["is_admin"]:
        raise HTTPException(403, "Only admins can do this")
    # Charge only authenticated administrators for state-changing admin actions.
    # This prevents an unauthenticated/non-admin client on a shared office IP
    # from exhausting the real administrator's mutation budget.
    path = request.url.path
    method = request.method.upper()
    is_sensitive_write = method in {"POST", "PATCH", "DELETE"} and (
        path in {"/api/admin/users", "/api/admin/server/settings"}
        or path.startswith("/api/admin/accounts/")
        or path.startswith("/api/admin/users/")
        or path.startswith("/api/admin/join-requests/")
        or path.startswith("/api/admin/groups")
    )
    if is_sensitive_write:
        _request_budget_or_429(
            "admin_sensitive_source", f"{user['id']}|{_request_ip(request)}", 30, 900,
            _request_ip(request),
        )
    return user


def public_user(u) -> dict:
    keys = set(u.keys()) if hasattr(u, "keys") else set(u)
    avatar_url = f"/api/users/{u['id']}/avatar" if "avatar_mime" in keys and u["avatar_mime"] else None
    bio = u["bio"] if "bio" in keys else ""
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"],
            "bio": bio, "avatar_url": avatar_url, "is_admin": bool(u["is_admin"]),
            "two_factor_enabled": bool(u["totp_enabled"]) if "totp_enabled" in keys else False}


VISIBILITY_VALUES = {"everyone", "contacts", "except", "nobody"}
PRIVACY_FIELDS = {
    "avatar_visibility": "avatar_visibility",
    "about_visibility": "about_visibility",
    "activity_visibility": "activity_visibility",
}

def ensure_user_settings(c: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    c.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
    return c.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()

def is_contact(c: sqlite3.Connection, owner_id: int, viewer_id: int) -> bool:
    if owner_id == viewer_id:
        return True
    return bool(c.execute(
        "SELECT 1 FROM groups g JOIN members a ON a.group_id=g.id JOIN members b ON b.group_id=g.id "
        "WHERE g.kind='dm' AND a.user_id=? AND b.user_id=? LIMIT 1",
        (owner_id, viewer_id)).fetchone())

def can_view_user_field(c: sqlite3.Connection, owner_id: int, viewer_id: int, field: str) -> bool:
    if owner_id == viewer_id:
        return True
    if is_blocked_between(c, owner_id, viewer_id):
        return False
    if field not in PRIVACY_FIELDS:
        return False
    settings = ensure_user_settings(c, owner_id)
    mode = settings[field]
    if mode == "everyone":
        return True
    contact = is_contact(c, owner_id, viewer_id)
    if mode == "contacts":
        return contact
    if mode == "except":
        if not contact:
            return False
        return not bool(c.execute(
            "SELECT 1 FROM privacy_exceptions WHERE user_id=? AND setting=? AND excluded_user_id=?",
            (owner_id, field, viewer_id)).fetchone())
    return False

def public_user_for(c: sqlite3.Connection, row, viewer_id: int) -> dict:
    data = public_user(row)
    if not can_view_user_field(c, row["id"], viewer_id, "avatar_visibility"):
        data["avatar_url"] = None
    if not can_view_user_field(c, row["id"], viewer_id, "about_visibility"):
        data["bio"] = ""
    settings = ensure_user_settings(c, row["id"])
    viewer_settings = ensure_user_settings(c, viewer_id)
    data["can_see_activity"] = bool(viewer_settings["show_activity"] and settings["show_activity"]
                                    and can_view_user_field(c, row["id"], viewer_id, "activity_visibility"))
    return data

def visible_online_ids(viewer_id: int, online_ids: list[int]) -> list[int]:
    with db() as c:
        viewer_settings = ensure_user_settings(c, viewer_id)
        if not viewer_settings["show_activity"]:
            return []
        visible = []
        for target_id in online_ids:
            target_settings = ensure_user_settings(c, target_id)
            if target_settings["show_activity"] and can_view_user_field(c, target_id, viewer_id, "activity_visibility"):
                visible.append(target_id)
        return visible

def is_blocked_between(c: sqlite3.Connection, user_a: int, user_b: int) -> bool:
    return bool(c.execute(
        "SELECT 1 FROM blocked_users WHERE (blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?) LIMIT 1",
        (user_a, user_b, user_b, user_a)).fetchone())

hub.presence_filter = visible_online_ids


def _rate_limit_reject(retry_after: int, detail: str = "Too many attempts. Try again in a little while.") -> None:
    retry = max(1, int(retry_after))
    raise HTTPException(429, detail, headers={"Retry-After": str(retry), "Cache-Control": "no-store"})


def _request_budget_or_429(scope: str, key: str, limit: int, period: int,
                           source_hint: str | None = None,
                           detail: str = "Too many requests. Try again in a little while.") -> None:
    retry = consume_request_budget(scope, key, limit, period, source_hint=source_hint)
    if retry:
        _rate_limit_reject(retry, detail)


def _login_failure_rules(ip: str, username: str) -> list[tuple[str, str, int, int]]:
    normalized = username.strip().casefold()[:64]
    return [
        ("login_pair_failures", f"{ip}|{normalized}", 5, 600),
        ("login_account_failures", normalized, 10, 900),
    ]


def _totp_failure_rules(ip: str, user_id: int) -> list[tuple[str, str, int, int]]:
    return [
        ("totp_pair_failures", f"{ip}|{user_id}", 5, 600),
        ("totp_account_failures", str(user_id), 10, 900),
    ]


def _reauth_failure_rules(ip: str, user_id: int) -> list[tuple[str, str, int, int]]:
    return [
        ("reauth_pair_failures", f"{ip}|{user_id}", 5, 900),
        ("reauth_account_failures", str(user_id), 10, 900),
    ]


def _check_failure_limit(rules: list[tuple[str, str, int, int]],
                          detail: str = "Too many attempts. Try again in a little while.") -> None:
    retry = check_failure_rules([(scope, key) for scope, key, _, _ in rules])
    if retry:
        _rate_limit_reject(retry, detail)


def _record_failed_verification(rules: list[tuple[str, str, int, int]],
                                request: Request, actor_user_id: int | None = None) -> int:
    return record_failures(rules, source_hint=_request_ip(request), actor_user_id=actor_user_id)


def _clear_failed_verification(rules: list[tuple[str, str, int, int]]) -> None:
    clear_failure_buckets((scope, key) for scope, key, _, _ in rules)


def _check_reauth_allowed(request: Request, user_id: int) -> list[tuple[str, str, int, int]]:
    rules = _reauth_failure_rules(_request_ip(request), user_id)
    _check_failure_limit(rules, "Too many security verification attempts. Try again later.")
    return rules


def _start_session(c: sqlite3.Connection, user_id: int, request: Request, response: Response) -> str:
    token = new_token()
    timestamp = now()
    session_id = secrets.token_urlsafe(24)
    c.execute(
        "INSERT INTO sessions (token_hash,user_id,created_at,expires_at,session_id,last_seen_at,user_agent,ip_address) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (hash_token(token), user_id, timestamp, timestamp + SESSION_SECONDS, session_id, timestamp,
         _safe_user_agent(request), _request_ip(request)),
    )
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")
    return session_id


def _totp_fernet() -> Fernet:
    """Load a server-local encryption key for TOTP seeds; never expose it to clients."""
    path = DATA_DIR / "totp.key"
    if not path.exists():
        # Never silently rotate the key when existing authenticator seeds depend on it.
        if DB_PATH.exists():
            probe = sqlite3.connect(DB_PATH)
            try:
                columns = {r[1] for r in probe.execute("PRAGMA table_info(users)").fetchall()}
                if "totp_secret_enc" in columns and probe.execute(
                        "SELECT 1 FROM users WHERE totp_enabled=1 AND totp_secret_enc IS NOT NULL LIMIT 1").fetchone():
                    raise RuntimeError("The XACIONA TOTP key is missing. Restore data/totp.key from your server backup; do not generate a replacement key.")
            finally:
                probe.close()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(key)
        except FileExistsError:
            key = path.read_bytes()
    else:
        key = path.read_bytes()
    try:
        return Fernet(key)
    except Exception as exc:
        raise RuntimeError("XACIONA TOTP encryption key is invalid. Restore data/totp.key from backup.") from exc


def _totp_code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff
    return f"{binary % 1_000_000:06d}"


def _verify_totp(secret: str, code: str, timestamp: int | None = None, last_counter: int = -1) -> int | None:
    if not re.fullmatch(r"\d{6}", str(code or "")):
        return None
    current = int((timestamp or now()) // 30)
    for counter in (current, current - 1, current + 1):
        if counter <= last_counter or counter < 0:
            continue
        if hmac.compare_digest(_totp_code(secret, counter), code):
            return counter
    return None


def _online_admin_ids() -> list[int]:
    with db() as c:
        return [int(r[0]) for r in c.execute("SELECT id FROM users WHERE is_admin=1 AND is_active=1").fetchall()]


async def _notify_admins_of_join_request(request_id: int, username: str, display_name: str) -> None:
    await hub.send_to_users(_online_admin_ids(), {
        "type": "join_request", "request": {"id": request_id, "username": username, "display_name": display_name}
    })


def check_username(name: str) -> str:
    name = name.strip()
    if not USERNAME_RE.match(name):
        raise HTTPException(422, "Username must be 3-32 characters: letters, numbers, dot, dash or underscore")
    return name


def check_password(pw: str) -> str:
    if len(pw) < MIN_PASSWORD_CHARS:
        raise HTTPException(422, f"Password must be at least {MIN_PASSWORD_CHARS} characters")
    return pw


def create_user(c, username, password, display_name, is_admin=False) -> int:
    username = check_username(username)
    check_password(password)
    try:
        cur = c.execute(
            "INSERT INTO users (username, display_name, password_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
            (username, (display_name or username).strip()[:60] or username,
             hash_password(password), int(is_admin), now()))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "That username is already taken")
    uid = cur.lastrowid
    c.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (uid,))
    general = c.execute("SELECT id FROM groups WHERE name = 'General' AND kind = 'chat'").fetchone()
    if general:
        c.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (general["id"], uid, "member"))
    return uid


# ---------------------------------------------------------------- group helpers
def get_group(c, gid: int):
    g = c.execute("SELECT * FROM groups WHERE id = ?", (gid,)).fetchone()
    if not g:
        raise HTTPException(404, "Group not found")
    return g


def role_of(c, gid: int, uid: int) -> str | None:
    r = c.execute("SELECT role FROM members WHERE group_id = ? AND user_id = ?", (gid, uid)).fetchone()
    return r["role"] if r else None


def require_member(c, gid: int, user: dict):
    g = get_group(c, gid)
    role = role_of(c, gid, user["id"])
    if role is None:
        raise HTTPException(404, "Group not found")      # don't reveal private groups
    return g, role


def can_post(group, role: str | None, user: dict) -> bool:
    if role is None or role == "readonly":
        return False
    if group["kind"] == "announcement":
        return role == "admin"
    return True


def can_manage(group, role: str | None, user: dict) -> bool:
    return group["kind"] != "dm" and (bool(user["is_admin"]) or role == "admin")


def member_ids(c, gid: int) -> list[int]:
    return [r["user_id"] for r in c.execute("SELECT user_id FROM members WHERE group_id = ?", (gid,))]


def group_dict(c, g, role: str | None, user: dict) -> dict:
    title, other_id = g["name"], None
    if g["kind"] == "dm":
        other = c.execute(
            "SELECT u.id, u.display_name FROM members m JOIN users u ON u.id = m.user_id "
            "WHERE m.group_id = ? AND m.user_id != ?", (g["id"], user["id"])).fetchone()
        title = other["display_name"] if other else "Direct message"
        other_id = other["id"] if other else None
    return {"id": g["id"], "name": g["name"], "title": title, "kind": g["kind"], "role": role,
            "other_id": other_id, "can_post": can_post(g, role, user), "can_manage": can_manage(g, role, user),
            "disappearing_seconds": g["disappearing_seconds"] if "disappearing_seconds" in g.keys() else 0}


MESSAGE_SQL = (
    "SELECT m.id, m.group_id, m.user_id, m.body, m.created_at, m.expires_at, "
    "m.reply_to_id, m.forwarded_from_id, m.pinned_at, m.pinned_by_id, m.moderation_label, "
    "m.attachment_name, m.attachment_mime, m.deleted_by_user_id, "
    "m.attachment_deleted_by_user_id, m.attachment_deleted_by_username, "
    "m.attachment_deleted_at, m.attachment_deletion_source, "
    "m.message_deleted_at, m.message_deleted_by_user_id, m.message_deleted_by_username, "
    "u.username, u.display_name, u.avatar_mime, u.bio, du.username AS deleted_by_username, "
    "f.id AS file_id, f.name AS file_name, f.size AS file_size, f.mime AS file_mime "
    "FROM messages m JOIN users u ON u.id = m.user_id "
    "LEFT JOIN users du ON du.id = m.deleted_by_user_id "
    "LEFT JOIN files f ON f.id = m.file_id ")


def message_dict(r) -> dict:
    message_deleted = bool(r["message_deleted_at"])
    file = None
    file_available = bool(
        not message_deleted and r["file_id"] and r["file_name"]
        and (FILES_DIR / r["file_id"]).is_file()
    )
    if file_available:
        file = {"id": r["file_id"], "name": r["file_name"], "size": r["file_size"],
                "image": r["file_mime"] in INLINE_IMAGE_TYPES}
    # The server-deleted notice belongs to the media placeholder only. It must
    # never replace or decorate a plain text message. Keep this distinction
    # explicit by requiring both the saved attachment name and MIME type.
    is_media_attachment = bool(r["attachment_name"] and r["attachment_mime"])
    deleted_attachment = bool(
        not message_deleted and is_media_attachment and not file_available
        and not r["moderation_label"]
    )
    deletion_source = r["attachment_deletion_source"] if deleted_attachment else None
    if deleted_attachment and deletion_source not in {"user", "server_missing"}:
        deletion_source = "server_missing"
    attachment_deleted_by_username = None
    if deleted_attachment and deletion_source == "user":
        attachment_deleted_by_username = (
            r["attachment_deleted_by_username"] or r["deleted_by_username"]
        )
    return {"id": r["id"], "group_id": r["group_id"], "user_id": r["user_id"],
            "username": r["username"], "display_name": r["display_name"],
            "avatar_url": f"/api/users/{r['user_id']}/avatar" if r["avatar_mime"] else None,
            "bio": r["bio"], "body": "" if message_deleted else r["body"], "created_at": r["created_at"],
            "expires_at": r["expires_at"], "file": file,
            "reply_to_id": r["reply_to_id"], "forwarded_from_id": r["forwarded_from_id"],
            "pinned_at": None if message_deleted else r["pinned_at"],
            "pinned_by_id": None if message_deleted else r["pinned_by_id"],
            "moderation_label": r["moderation_label"],
            "message_deleted": message_deleted,
            "message_deleted_at": r["message_deleted_at"],
            "message_deleted_by_user_id": r["message_deleted_by_user_id"],
            "message_deleted_by_username": r["message_deleted_by_username"],
            "attachment_deleted": deleted_attachment,
            "attachment_name": r["attachment_name"] if deleted_attachment else None,
            "attachment_mime": r["attachment_mime"] if deleted_attachment else None,
            "attachment_deletion_source": deletion_source,
            "attachment_deleted_at": r["attachment_deleted_at"] if deleted_attachment else None,
            "deleted_by_username": attachment_deleted_by_username,
            "reactions": [], "my_reactions": [], "is_starred": False}


def viewer_message_dict(r, viewer_id: int) -> dict:
    data = message_dict(r)
    with db() as c:
        if not can_view_user_field(c, r["user_id"], viewer_id, "avatar_visibility"):
            data["avatar_url"] = None
        if not can_view_user_field(c, r["user_id"], viewer_id, "about_visibility"):
            data["bio"] = ""
        reactions = c.execute(
            "SELECT emoji, COUNT(*) AS count, SUM(CASE WHEN user_id=? THEN 1 ELSE 0 END) AS mine "
            "FROM message_reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(created_at)",
            (viewer_id, r["id"])).fetchall()
        data["reactions"] = [{"emoji": x["emoji"], "count": x["count"], "mine": bool(x["mine"])} for x in reactions]
        data["my_reactions"] = [x["emoji"] for x in reactions if x["mine"]]
        data["is_starred"] = bool(c.execute(
            "SELECT 1 FROM message_stars WHERE message_id=? AND user_id=?", (r["id"], viewer_id)).fetchone())
    return data


def store_message(c, gid: int, uid: int, body: str, file_id: str | None = None,
                  reply_to_id: int | None = None, forwarded_from_id: int | None = None) -> dict:
    created = now()
    group = c.execute("SELECT kind, disappearing_seconds FROM groups WHERE id=?", (gid,)).fetchone()
    duration = group["disappearing_seconds"] if group and group["kind"] == "dm" else 0
    expires = created + duration if duration else None
    file_row = c.execute("SELECT name,mime FROM files WHERE id=?", (file_id,)).fetchone() if file_id else None
    cur = c.execute(
        "INSERT INTO messages (group_id,user_id,body,file_id,created_at,expires_at,reply_to_id,forwarded_from_id,attachment_name,attachment_mime) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (gid, uid, body, file_id, created, expires, reply_to_id, forwarded_from_id,
         file_row["name"] if file_row else None, file_row["mime"] if file_row else None))
    row = c.execute(MESSAGE_SQL + "WHERE m.id = ?", (cur.lastrowid,)).fetchone()
    return message_dict(row)


# ---------------------------------------------------------------- setup + sessions
class SetupIn(BaseModel):
    username: str
    password: str
    display_name: str = ""


class LoginIn(BaseModel):
    username: str
    password: str


@app.get("/api/setup-status")
def setup_status():
    with db() as c:
        return {"needs_setup": c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0}


@app.post("/api/setup")
def setup(body: SetupIn, request: Request, response: Response):
    """First run only: creates the admin account and the General channel."""
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            raise HTTPException(409, "Setup is already done")
        uid = create_user(c, body.username, body.password, body.display_name, is_admin=True)
        gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES ('General','chat',?,?)",
                        (uid, now())).lastrowid
        c.execute("INSERT OR REPLACE INTO members VALUES (?,?,?)", (gid, uid, "admin"))
        _start_session(c, uid, request, response)
        user = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    return public_user(user)


class SignupIn(BaseModel):
    username: str
    password: str
    confirm_password: str
    display_name: str = Field(min_length=1, max_length=20)
    bio: str = Field(default="", max_length=30)
    avatar_data: str | None = None


def parse_profile_avatar(data_url: str | None) -> tuple[str | None, bytes | None]:
    if not data_url:
        return None, None
    match = re.fullmatch(r"data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=]+)", data_url)
    if not match:
        raise HTTPException(422, "Profile picture must be a PNG, JPEG, GIF or WebP image")
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "The profile picture could not be read")
    if not raw or len(raw) > 30 * 1024 * 1024:
        raise HTTPException(413, "Profile pictures must be 30 MB or smaller")
    mime = match.group(1)
    signatures = {
        "image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
        "image/gif": raw.startswith((b"GIF87a", b"GIF89a")),
        "image/webp": len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP",
    }
    if not signatures[mime]:
        raise HTTPException(422, "The uploaded file is not a valid image")
    return mime, raw


@app.post("/api/signup")
async def signup(body: SignupIn):
    """Create a pending join request; no account or session exists until an admin approves it."""
    if body.password != body.confirm_password:
        raise HTTPException(422, "Passwords do not match")
    username = check_username(body.username)
    display_name = body.display_name.strip()
    bio = body.bio.strip()
    if not display_name:
        raise HTTPException(422, "Name is required")
    if len(display_name) > 20:
        raise HTTPException(422, "Name must be 20 characters or fewer")
    if len(bio) > 30:
        raise HTTPException(422, "Bio must be 30 characters or fewer")
    check_password(body.password)
    avatar_mime, avatar_blob = parse_profile_avatar(body.avatar_data)
    token = new_token()
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            raise HTTPException(503, "The server administrator must finish first-time setup before sign-up")
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(409, "That username is already taken")
        if c.execute("SELECT 1 FROM join_requests WHERE username=?", (username,)).fetchone():
            raise HTTPException(409, "A request for that username already exists")
        created = now()
        cur = c.execute(
            "INSERT INTO join_requests (username,password_hash,display_name,bio,avatar_mime,avatar_blob,"
            "request_token_hash,status,denied_count,data_purged,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,'pending',0,0,?,?)",
            (username, hash_password(body.password), display_name, bio, avatar_mime, avatar_blob,
             hash_token(token), created, created))
        request_id = int(cur.lastrowid)
    await _notify_admins_of_join_request(request_id, username, display_name)
    return {"request_sent": True, "request_token": token, "status": "pending", "message": "Your request has been sent to the server administrator."}


class JoinRequestTokenIn(BaseModel):
    request_token: str


@app.post("/api/join-request/status")
def join_request_status(body: JoinRequestTokenIn, request: Request):
    _request_budget_or_429("join_token_status", body.request_token, 60, 60, _request_ip(request))
    with db() as c:
        row = c.execute("SELECT status,denied_count,data_purged,updated_at FROM join_requests WHERE request_token_hash=?",
                        (hash_token(body.request_token),)).fetchone()
    if not row:
        raise HTTPException(404, "This request is no longer available. Contact the server administrator.")
    return {"status": row["status"], "denied_count": row["denied_count"],
            "data_purged": bool(row["data_purged"]), "updated_at": row["updated_at"]}


@app.post("/api/join-request/resubmit")
async def resubmit_join_request(body: JoinRequestTokenIn, request: Request):
    _request_budget_or_429("join_token_resubmit", body.request_token, 3, 86400, _request_ip(request))
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM join_requests WHERE request_token_hash=?",
                        (hash_token(body.request_token),)).fetchone()
        if not row:
            raise HTTPException(404, "This request is no longer available. Contact the server administrator.")
        if row["data_purged"] or row["denied_count"] >= 3:
            raise HTTPException(410, "This request has been denied three times and its submitted profile data was removed.")
        if row["status"] == "pending":
            return {"status": "pending", "message": "Your request is already waiting for review."}
        c.execute("UPDATE join_requests SET status='pending',updated_at=? WHERE id=?", (now(), row["id"]))
        request_id, username, display_name = row["id"], row["username"], row["display_name"]
    await _notify_admins_of_join_request(request_id, username, display_name)
    return {"status": "pending", "message": "Your request has been sent again."}


@app.get("/api/users/{uid}/avatar")
def get_user_avatar(uid: int, requester: dict = Depends(current_user)):
    with db() as c:
        row = c.execute("SELECT avatar_mime, avatar_blob FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone()
        if row and not can_view_user_field(c, uid, requester["id"], "avatar_visibility"):
            raise HTTPException(404, "Profile picture is not shared with you")
    if not row or not row["avatar_blob"] or not row["avatar_mime"]:
        raise HTTPException(404, "Profile picture not found")
    # Do not let browsers cache a missing/stale avatar across conversations or sessions.
    # The client performs an authenticated fetch and keeps a per-session object-URL cache.
    return Response(content=row["avatar_blob"], media_type=row["avatar_mime"],
                    headers={"Cache-Control": "private, no-store", "Vary": "Cookie",
                             "X-Content-Type-Options": "nosniff"})


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    ip = _request_ip(request)
    normalized_username = body.username.strip().casefold()
    failure_rules = _login_failure_rules(ip, normalized_username)
    # The source/account-pair cooldown blocks repeated guessing from this peer.
    # The account-wide bucket is checked only after an incorrect password so a
    # distributed attack cannot lock a legitimate user out of a valid login.
    _check_failure_limit(failure_rules[:1])
    invalid_credentials = False
    requires_2fa = False
    user = None
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE username = ?", (body.username.strip(),)).fetchone()
        # verify_password uses a dummy Argon2 hash for unknown users so invalid
        # username and invalid password responses retain similar timing.
        ok = verify_password(row["password_hash"] if row else None, body.password)
        if ok and row and not row["is_active"] and row["deactivated_until"] and row["deactivated_until"] <= now():
            c.execute("UPDATE users SET is_active=1, deactivated_until=NULL WHERE id=?", (row["id"],))
            row = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        if ok and row and not row["is_active"] and row["deactivated_until"]:
            raise HTTPException(403, f"Your account is deactivated until {datetime.fromtimestamp(row['deactivated_until'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
        if not (ok and row and row["is_active"]):
            invalid_credentials = True
        else:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
            if row["totp_enabled"]:
                challenge = new_token()
                c.execute("INSERT OR REPLACE INTO login_challenges (token_hash,user_id,created_at,expires_at,attempts) VALUES (?,?,?,?,0)",
                          (hash_token(challenge), row["id"], now(), now() + 300))
                response.delete_cookie(COOKIE, path="/")
                response.set_cookie(TOTP_CHALLENGE_COOKIE, challenge, max_age=300, httponly=True,
                                    samesite="strict", secure=request.url.scheme == "https", path="/")
                requires_2fa = True
                user = row
            else:
                _start_session(c, row["id"], request, response)
                user = row
    if invalid_credentials:
        _record_failed_verification(failure_rules, request)
        account_scope, account_key, _, _ = failure_rules[1]
        account_retry = check_failure_rules([(account_scope, account_key)])
        if account_retry:
            _rate_limit_reject(account_retry)
        raise HTTPException(401, "Wrong username or password")
    _clear_failed_verification(failure_rules)
    if requires_2fa:
        return {"requires_2fa": True}
    response.delete_cookie(TOTP_CHALLENGE_COOKIE, path="/")
    return public_user(user)


class TOTPVerifyIn(BaseModel):
    code: str = Field(min_length=6, max_length=6)


@app.post("/api/login/2fa")
def login_two_factor(body: TOTPVerifyIn, request: Request, response: Response):
    challenge = request.cookies.get(TOTP_CHALLENGE_COOKIE)
    if not challenge:
        raise HTTPException(401, "Your sign-in verification expired. Please log in again.")
    token_hash_value = hash_token(challenge)
    with db() as c:
        challenge_row = c.execute(
            "SELECT lc.user_id,u.is_active,u.totp_enabled FROM login_challenges lc JOIN users u ON u.id=lc.user_id "
            "WHERE lc.token_hash=? AND lc.expires_at>?", (token_hash_value, now())
        ).fetchone()
    if not challenge_row or not challenge_row["is_active"] or not challenge_row["totp_enabled"]:
        with db() as c:
            c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
        response.delete_cookie(TOTP_CHALLENGE_COOKIE, path="/")
        raise HTTPException(401, "Your sign-in verification expired. Please log in again.")

    failure_rules = _totp_failure_rules(_request_ip(request), int(challenge_row["user_id"]))
    # Keep source/account throttling before TOTP verification, but treat the
    # cross-source account bucket as a failure signal rather than a hard lock:
    # a valid fresh code can still recover access from another network.
    _check_failure_limit(failure_rules[:1], "Too many verification attempts. Please try signing in again later.")
    error_status = None
    error_message = None
    challenge_exhausted = False
    invalid_code = False
    user = None
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT lc.*,u.* FROM login_challenges lc JOIN users u ON u.id=lc.user_id "
                        "WHERE lc.token_hash=? AND lc.expires_at>?", (token_hash_value, now())).fetchone()
        if not row or not row["is_active"] or not row["totp_enabled"] or not row["totp_secret_enc"]:
            c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
            error_status, error_message = 401, "Your sign-in verification expired. Please log in again."
        elif row["attempts"] >= 5:
            c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
            error_status, error_message = 429, "Too many verification attempts. Please log in again."
        else:
            secret = _totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
            counter = _verify_totp(secret, body.code, last_counter=row["totp_last_counter"])
            if counter is None:
                attempts = int(row["attempts"]) + 1
                invalid_code = True
                challenge_exhausted = attempts >= 5
                if challenge_exhausted:
                    c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
                else:
                    c.execute("UPDATE login_challenges SET attempts=? WHERE token_hash=?", (attempts, token_hash_value))
            else:
                c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, row["id"]))
                c.execute("DELETE FROM login_challenges WHERE token_hash=?", (token_hash_value,))
                c.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
                _start_session(c, row["id"], request, response)
                user = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
    if invalid_code:
        cooldown = _record_failed_verification(failure_rules, request, int(challenge_row["user_id"]))
        if challenge_exhausted or cooldown:
            error_status, error_message = 429, "Too many verification attempts. Please log in again later."
        else:
            error_status, error_message = 401, "That authenticator code is incorrect or has already been used."
    if error_status:
        if error_status == 429 or "expired" in (error_message or ""):
            response.delete_cookie(TOTP_CHALLENGE_COOKIE, path="/")
        retry = max(1, cooldown) if error_status == 429 and invalid_code else (60 if error_status == 429 else 0)
        headers = {"Retry-After": str(retry)} if retry else None
        raise HTTPException(error_status, error_message, headers=headers)
    _clear_failed_verification(failure_rules)
    response.delete_cookie(TOTP_CHALLENGE_COOKIE, path="/")
    return public_user(user)


@app.post("/api/logout")
async def logout(request: Request, response: Response,
                 context: dict = Depends(current_session_context)):
    token_hash_value = context["session"]["token_hash"]
    session_id = context["session"]["session_id"]
    with db() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash_value,))
    response.delete_cookie(COOKIE, path="/")
    await hub.kick_session(session_id)
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return public_user(user)


@app.get("/api/me/sessions")
def list_my_sessions(response: Response, context: dict = Depends(current_session_context)):
    user_id = context["user"]["id"]
    current_session_id = context["session"]["session_id"]
    with db() as c:
        rows = c.execute(
            "SELECT session_id,created_at,last_seen_at,expires_at,user_agent,ip_address "
            "FROM sessions WHERE user_id=? AND expires_at>? ORDER BY last_seen_at DESC,created_at DESC",
            (user_id, now()),
        ).fetchall()
    response.headers["Cache-Control"] = "no-store"
    return [{
        "session_id": row["session_id"],
        "device": _session_device_label(row["user_agent"]),
        "ip_address": row["ip_address"] or "",
        "created_at": int(row["created_at"]),
        "last_seen_at": int(row["last_seen_at"] or row["created_at"]),
        "expires_at": int(row["expires_at"]),
        "is_current": row["session_id"] == current_session_id,
    } for row in rows]


@app.delete("/api/me/sessions/{session_id}")
async def revoke_my_session(session_id: str, response: Response,
                            context: dict = Depends(current_session_context)):
    if not (16 <= len(session_id) <= 128):
        raise HTTPException(404, "Session not found")
    user_id = context["user"]["id"]
    current_session_id = context["session"]["session_id"]
    with db() as c:
        row = c.execute("SELECT session_id FROM sessions WHERE session_id=? AND user_id=? AND expires_at>?",
                        (session_id, user_id, now())).fetchone()
        if not row:
            raise HTTPException(404, "Session not found")
        c.execute("DELETE FROM sessions WHERE session_id=? AND user_id=?", (session_id, user_id))
    is_current = session_id == current_session_id
    await hub.kick_session(session_id)
    if is_current:
        response.delete_cookie(COOKIE, path="/")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "is_current": is_current}


class RevokeOtherSessionsIn(BaseModel):
    password: str
    code: str | None = Field(default=None, min_length=6, max_length=6)


@app.post("/api/me/sessions/revoke-others")
async def revoke_other_sessions(body: RevokeOtherSessionsIn, request: Request, response: Response,
                                context: dict = Depends(current_session_context)):
    current = context["session"]
    user_id = context["user"]["id"]
    reauth_rules = _check_reauth_allowed(request, int(user_id))
    with db() as c:
        fresh_user = c.execute("SELECT * FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone()
    if not fresh_user or not verify_password(fresh_user["password_hash"], body.password):
        _record_failed_verification(reauth_rules, request, int(user_id))
        raise HTTPException(403, "Your password is incorrect")
    if fresh_user["totp_enabled"]:
        if not body.code:
            raise HTTPException(403, "Enter a current authenticator code to continue")
        secret = _totp_fernet().decrypt(bytes(fresh_user["totp_secret_enc"])).decode("ascii")
        if _verify_totp(secret, body.code, last_counter=fresh_user["totp_last_counter"]) is None:
            _record_failed_verification(reauth_rules, request, int(user_id))
            raise HTTPException(403, "The authenticator code is invalid or has already been used")

    revoked_ids: list[str] = []
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        latest_user = c.execute("SELECT * FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone()
        if not latest_user or latest_user["password_hash"] != fresh_user["password_hash"]:
            raise HTTPException(403, "Your account credentials changed. Sign in again and retry.")
        if latest_user["totp_enabled"]:
            if not body.code:
                raise HTTPException(403, "Enter a current authenticator code to continue")
            secret = _totp_fernet().decrypt(bytes(latest_user["totp_secret_enc"])).decode("ascii")
            counter = _verify_totp(secret, body.code, last_counter=latest_user["totp_last_counter"])
            if counter is None:
                raise HTTPException(403, "The authenticator code is invalid or has already been used")
            c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, user_id))
        current_row = c.execute(
            "SELECT 1 FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
            (current["session_id"], current["token_hash"], user_id, now()),
        ).fetchone()
        if not current_row:
            raise HTTPException(401, "Your current session has expired. Sign in again.")
        revoked_ids = [r[0] for r in c.execute(
            "SELECT session_id FROM sessions WHERE user_id=? AND session_id<>?",
            (user_id, current["session_id"]),
        ).fetchall()]
        c.execute("DELETE FROM sessions WHERE user_id=? AND session_id<>?",
                  (user_id, current["session_id"]))
    _clear_failed_verification(reauth_rules)
    for revoked_id in revoked_ids:
        await hub.kick_session(revoked_id)
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "revoked_count": len(revoked_ids)}


@app.post("/api/me/totp/setup")
def setup_totp(user: dict = Depends(current_user)):
    if user.get("totp_enabled"):
        raise HTTPException(409, "Two-factor authentication is already enabled")
    secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    with db() as c:
        c.execute("UPDATE users SET totp_pending_secret_enc=? WHERE id=?",
                  (_totp_fernet().encrypt(secret.encode("ascii")), user["id"]))
    label = f"XACIONA:{user['username']}"
    from urllib.parse import quote
    uri = f"otpauth://totp/{quote(label)}?secret={secret}&issuer=XACIONA&algorithm=SHA1&digits=6&period=30"
    qr = qrcode.make(uri, image_factory=SvgPathImage, box_size=5, border=4)
    return {"secret": secret, "otpauth_uri": uri, "period": 30, "digits": 6,
            "qr_svg": qr.to_string().decode("utf-8")}


@app.post("/api/me/totp/enable")
def enable_totp(body: TOTPVerifyIn, request: Request, user: dict = Depends(current_user)):
    reauth_rules = _check_reauth_allowed(request, int(user["id"]))
    with db() as c:
        row = c.execute("SELECT totp_pending_secret_enc,totp_last_counter FROM users WHERE id=?", (user["id"],)).fetchone()
    if not row or not row["totp_pending_secret_enc"]:
        raise HTTPException(400, "Start authenticator setup again to get a fresh QR code.")
    secret = _totp_fernet().decrypt(bytes(row["totp_pending_secret_enc"])).decode("ascii")
    counter = _verify_totp(secret, body.code, last_counter=row["totp_last_counter"])
    if counter is None:
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(400, "The code is incorrect or expired. Check your authenticator app and try again.")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT totp_pending_secret_enc,totp_last_counter FROM users WHERE id=?", (user["id"],)).fetchone()
        if not fresh or not fresh["totp_pending_secret_enc"]:
            raise HTTPException(400, "Authenticator setup expired. Start setup again.")
        fresh_secret = _totp_fernet().decrypt(bytes(fresh["totp_pending_secret_enc"])).decode("ascii")
        fresh_counter = _verify_totp(fresh_secret, body.code, last_counter=fresh["totp_last_counter"])
        if fresh_counter is None:
            # This can only happen if another request already consumed the code.
            fresh_counter = None
        else:
            c.execute("UPDATE users SET totp_enabled=1,totp_secret_enc=totp_pending_secret_enc,"
                      "totp_pending_secret_enc=NULL,totp_last_counter=? WHERE id=?", (fresh_counter, user["id"]))
    if fresh_counter is None:
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(400, "The code is incorrect or has already been used. Try the current code.")
    _clear_failed_verification(reauth_rules)
    return {"enabled": True}


class TOTPDisableIn(BaseModel):
    password: str
    code: str = Field(min_length=6, max_length=6)


@app.post("/api/me/totp/disable")
def disable_totp(body: TOTPDisableIn, request: Request, user: dict = Depends(current_user)):
    reauth_rules = _check_reauth_allowed(request, int(user["id"]))
    if not verify_password(user["password_hash"], body.password):
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(403, "Your password is incorrect")
    with db() as c:
        row = c.execute("SELECT totp_secret_enc,totp_last_counter,totp_enabled FROM users WHERE id=?", (user["id"],)).fetchone()
    if not row or not row["totp_enabled"] or not row["totp_secret_enc"]:
        _clear_failed_verification(reauth_rules)
        return {"enabled": False}
    secret = _totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
    counter = _verify_totp(secret, body.code, last_counter=row["totp_last_counter"])
    if counter is None:
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(403, "The authenticator code is incorrect or already used")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh = c.execute("SELECT totp_secret_enc,totp_last_counter,totp_enabled FROM users WHERE id=?", (user["id"],)).fetchone()
        if fresh and fresh["totp_enabled"] and fresh["totp_secret_enc"]:
            fresh_secret = _totp_fernet().decrypt(bytes(fresh["totp_secret_enc"])).decode("ascii")
            fresh_counter = _verify_totp(fresh_secret, body.code, last_counter=fresh["totp_last_counter"])
            if fresh_counter is not None:
                c.execute("UPDATE users SET totp_enabled=0,totp_secret_enc=NULL,totp_pending_secret_enc=NULL,totp_last_counter=-1 WHERE id=?",
                          (user["id"],))
                c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
                counter = fresh_counter
            else:
                counter = None
    if counter is None:
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(403, "The authenticator code is incorrect or already used")
    _clear_failed_verification(reauth_rules)
    return {"enabled": False}


class ProfilePatch(BaseModel):
    username: str | None = None
    display_name: str | None = Field(default=None, max_length=20)
    bio: str | None = Field(default=None, max_length=30)
    avatar_data: str | None = None


@app.patch("/api/me/profile")
async def update_my_profile(body: ProfilePatch, user: dict = Depends(current_user)):
    fields = body.model_fields_set
    avatar_mime = avatar_blob = None
    if "avatar_data" in fields and body.avatar_data:
        avatar_mime, avatar_blob = parse_profile_avatar(body.avatar_data)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        current = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        updates = []
        values = []
        if body.display_name is not None:
            name = body.display_name.strip()
            if not name:
                raise HTTPException(422, "Name is required")
            updates.append("display_name=?"); values.append(name)
        if body.bio is not None:
            if len(body.bio) > 30:
                raise HTTPException(422, "Bio must be 30 characters or fewer")
            updates.append("bio=?"); values.append(body.bio.strip())
        if body.username is not None and body.username.strip().casefold() != current["username"].casefold():
            username = check_username(body.username)
            if current["username_updated_at"] and now() < current["username_updated_at"] + 12 * 86400:
                next_change = current["username_updated_at"] + 12 * 86400
                remaining_days = max(1, (next_change - now() + 86399) // 86400)
                raise HTTPException(429, f"You can change your username again in {remaining_days} day(s).")
            if c.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE AND id!=?", (username, user["id"])).fetchone():
                raise HTTPException(409, "That username is already taken")
            updates.extend(["username=?", "username_updated_at=?"]); values.extend([username, now()])
        if avatar_mime is not None and avatar_blob is not None:
            updates.extend(["avatar_mime=?", "avatar_blob=?"]); values.extend([avatar_mime, avatar_blob])
        elif "avatar_data" in fields and body.avatar_data is None:
            # Explicit null leaves the existing picture untouched; an empty string clears it.
            pass
        if updates:
            c.execute(f"UPDATE users SET {', '.join(updates)} WHERE id=?", (*values, user["id"]))
        row = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    await hub.send_to_all({"type": "users_changed"})
    await hub.broadcast_presence()
    return public_user(row)


@app.get("/api/me/settings")
def my_settings(user: dict = Depends(current_user)):
    with db() as c:
        settings = ensure_user_settings(c, user["id"])
        exceptions = {field: [r[0] for r in c.execute(
            "SELECT excluded_user_id FROM privacy_exceptions WHERE user_id=? AND setting=? ORDER BY excluded_user_id",
            (user["id"], field)).fetchall()] for field in PRIVACY_FIELDS}
        blocked = c.execute(
            "SELECT u.id,u.username,u.display_name,u.bio,u.avatar_mime,u.is_admin FROM blocked_users b "
            "JOIN users u ON u.id=b.blocked_id WHERE b.blocker_id=? ORDER BY u.display_name COLLATE NOCASE",
            (user["id"],)).fetchall()
        profile = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        privacy = {"show_activity": bool(settings["show_activity"]),
                   "avatar_visibility": settings["avatar_visibility"],
                   "about_visibility": settings["about_visibility"],
                   "activity_visibility": settings["activity_visibility"],
                   "exceptions": exceptions,
                   "default_disappearing_seconds": settings["default_disappearing_seconds"]}
        blocked_users = [public_user_for(c, r, user["id"]) for r in blocked]
        return {"profile": public_user(profile), "privacy": privacy, "blocked": blocked_users,
                "username_change_after": (profile["username_updated_at"] + 12 * 86400) if profile["username_updated_at"] else None}


class PrivacyPatch(BaseModel):
    show_activity: bool | None = None
    avatar_visibility: str | None = None
    about_visibility: str | None = None
    activity_visibility: str | None = None
    exceptions: dict[str, list[int]] | None = None
    default_disappearing_seconds: int | None = None


@app.patch("/api/me/privacy")
async def update_privacy(body: PrivacyPatch, user: dict = Depends(current_user)):
    with db() as c:
        ensure_user_settings(c, user["id"])
        updates = []
        values = []
        for field in ("avatar_visibility", "about_visibility", "activity_visibility"):
            value = getattr(body, field)
            if value is not None:
                if value not in VISIBILITY_VALUES:
                    raise HTTPException(422, "Choose a valid privacy option")
                updates.append(f"{field}=?"); values.append(value)
        if body.show_activity is not None:
            updates.append("show_activity=?"); values.append(int(body.show_activity))
        if body.default_disappearing_seconds is not None:
            allowed_durations = {0, 86400, 7 * 86400, 90 * 86400}
            if body.default_disappearing_seconds not in allowed_durations:
                raise HTTPException(422, "Choose Off, 24 hours, 7 days or 90 days")
            updates.append("default_disappearing_seconds=?"); values.append(body.default_disappearing_seconds)
        if updates:
            c.execute(f"UPDATE user_settings SET {', '.join(updates)} WHERE user_id=?", (*values, user["id"]))
        if body.exceptions is not None:
            for field, ids in body.exceptions.items():
                if field not in PRIVACY_FIELDS:
                    raise HTTPException(422, "Invalid privacy exception category")
                clean_ids = sorted(set(int(uid) for uid in ids if int(uid) != user["id"]))
                for uid in clean_ids:
                    if not c.execute("SELECT 1 FROM users WHERE id=? AND is_active=1", (uid,)).fetchone():
                        raise HTTPException(422, "One of the selected contacts is unavailable")
                c.execute("DELETE FROM privacy_exceptions WHERE user_id=? AND setting=?", (user["id"], field))
                c.executemany("INSERT INTO privacy_exceptions (user_id,setting,excluded_user_id) VALUES (?,?,?)",
                              [(user["id"], field, uid) for uid in clean_ids])
        settings = ensure_user_settings(c, user["id"])
        result = {"show_activity": bool(settings["show_activity"]),
                  "avatar_visibility": settings["avatar_visibility"],
                  "about_visibility": settings["about_visibility"],
                  "activity_visibility": settings["activity_visibility"],
                  "default_disappearing_seconds": settings["default_disappearing_seconds"]}
    await hub.broadcast_presence()
    await hub.send_to_all({"type": "users_changed"})
    return {"privacy": result}


class BlockIn(BaseModel):
    user_id: int


@app.get("/api/me/blocked")
def list_blocked(user: dict = Depends(current_user)):
    with db() as c:
        rows = c.execute(
            "SELECT u.* FROM blocked_users b JOIN users u ON u.id=b.blocked_id "
            "WHERE b.blocker_id=? ORDER BY b.created_at DESC", (user["id"],)).fetchall()
        return [public_user_for(c, r, user["id"]) for r in rows]


@app.post("/api/me/blocked")
async def block_contact(body: BlockIn, user: dict = Depends(current_user)):
    if body.user_id == user["id"]:
        raise HTTPException(400, "You cannot block yourself")
    with db() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=? AND is_active=1", (body.user_id,)).fetchone():
            raise HTTPException(404, "User not found")
        c.execute("INSERT OR IGNORE INTO blocked_users (blocker_id,blocked_id,created_at) VALUES (?,?,?)",
                  (user["id"], body.user_id, now()))
    await hub.broadcast_presence()
    await hub.send_to_all({"type": "users_changed"})
    return {"ok": True}


@app.delete("/api/me/blocked/{uid}")
async def unblock_contact(uid: int, user: dict = Depends(current_user)):
    with db() as c:
        c.execute("DELETE FROM blocked_users WHERE blocker_id=? AND blocked_id=?", (user["id"], uid))
    await hub.broadcast_presence()
    await hub.send_to_all({"type": "users_changed"})
    return {"ok": True}


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@app.post("/api/me/password")
async def change_password(body: PasswordIn, request: Request, response: Response,
                          background_tasks: BackgroundTasks,
                          context: dict = Depends(current_session_context)):
    user = context["user"]
    current_session = context["session"]
    reauth_rules = _check_reauth_allowed(request, int(user["id"]))
    if not verify_password(user["password_hash"], body.old_password):
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(403, "Current password is wrong")
    _clear_failed_verification(reauth_rules)
    check_password(body.new_password)
    rotated_token = new_token()
    rotated_hash = hash_token(rotated_token)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        current_row = c.execute(
            "SELECT token_hash FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
            (current_session["session_id"], current_session["token_hash"], user["id"], now()),
        ).fetchone()
        if not current_row:
            raise HTTPException(401, "Your session has expired. Sign in again.")
        revoked_ids = [r[0] for r in c.execute(
            "SELECT session_id FROM sessions WHERE user_id=? AND session_id<>?",
            (user["id"], current_session["session_id"]),
        ).fetchall()]
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(body.new_password), user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=? AND session_id<>?",
                  (user["id"], current_session["session_id"]))
        rotated_at = now()
        c.execute("UPDATE sessions SET token_hash=?,last_seen_at=?,expires_at=? WHERE session_id=? AND user_id=?",
                  (rotated_hash, rotated_at, rotated_at + SESSION_SECONDS, current_session["session_id"], user["id"]))
        c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
    response.set_cookie(COOKIE, rotated_token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")
    for revoked_id in revoked_ids:
        await hub.kick_session(revoked_id)
    # Run after the response has delivered the rotated HttpOnly cookie. This
    # closes every tab bound to the old token without racing the browser's
    # follow-up /api/me check against the Set-Cookie response.
    background_tasks.add_task(hub.kick_session, current_session["session_id"])
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "sessions_revoked": len(revoked_ids), "session_rotated": True}


class DeleteAccountIn(BaseModel):
    password: str
    confirmation: str


@app.post("/api/me/delete")
async def delete_my_account(body: DeleteAccountIn, response: Response,
                            request: Request, user: dict = Depends(current_user)):
    if body.confirmation != "DELETE":
        raise HTTPException(422, 'Type "DELETE" to confirm account deletion')
    reauth_rules = _check_reauth_allowed(request, int(user["id"]))
    if not verify_password(user["password_hash"], body.password):
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(403, "Your password is incorrect")
    _clear_failed_verification(reauth_rules)
    with db() as c:
        if user["is_admin"] and c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0] <= 1:
            raise HTTPException(409, "Add another administrator before deleting the only admin account")
        # Preserve historical messages and file ownership references, but remove
        # credentials and personal profile data so this account can no longer be used.
        tombstone_username = f"deleted_{user['id']}_{uuid.uuid4().hex[:10]}"
        c.execute("UPDATE users SET username=?, display_name='Deleted User', bio='', avatar_mime=NULL, "
                  "avatar_blob=NULL, password_hash=?, is_admin=0, is_active=0, deactivated_until=NULL, "
                  "totp_enabled=0,totp_secret_enc=NULL,totp_pending_secret_enc=NULL,totp_last_counter=-1 "
                  "WHERE id=?", (tombstone_username, hash_password(uuid.uuid4().hex), user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM user_settings WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM privacy_exceptions WHERE user_id=? OR excluded_user_id=?", (user["id"], user["id"]))
        c.execute("DELETE FROM blocked_users WHERE blocker_id=? OR blocked_id=?", (user["id"], user["id"]))
        c.execute("DELETE FROM uploads WHERE user_id=?", (user["id"],))
    response.delete_cookie(COOKIE, path="/")
    await hub.kick(user["id"])
    await hub.send_to_all({"type": "users_changed"})
    await hub.broadcast_presence()
    return {"ok": True}


class DeactivateAccountIn(BaseModel):
    period: str
    custom_until: int | None = None
    password: str


@app.post("/api/me/deactivate")
async def deactivate_my_account(body: DeactivateAccountIn, request: Request, response: Response,
                                user: dict = Depends(current_user)):
    reauth_rules = _check_reauth_allowed(request, int(user["id"]))
    if not verify_password(user["password_hash"], body.password):
        _record_failed_verification(reauth_rules, request, int(user["id"]))
        raise HTTPException(403, "Your password is incorrect")
    _clear_failed_verification(reauth_rules)
    current = now()
    if body.period == "7_days":
        until = current + 7 * 86400
    elif body.period == "1_month":
        until = add_calendar_months(current, 1)
    elif body.period == "6_months":
        until = add_calendar_months(current, 6)
    elif body.period == "custom":
        until = body.custom_until or 0
        if until < current + 60 or until > current + 366 * 86400:
            raise HTTPException(422, "Choose a future date within the next year")
    else:
        raise HTTPException(422, "Choose a valid deactivation period")
    with db() as c:
        if user["is_admin"] and c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0] <= 1:
            raise HTTPException(409, "Add another administrator before deactivating the only admin account")
        c.execute("UPDATE users SET is_active=0, deactivated_until=? WHERE id=?", (until, user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        c.execute("DELETE FROM login_challenges WHERE user_id=?", (user["id"],))
    response.delete_cookie(COOKIE, path="/")
    await hub.kick(user["id"])
    await hub.send_to_all({"type": "users_changed"})
    await hub.broadcast_presence()
    return {"ok": True, "deactivated_until": until}


# ---------------------------------------------------------------- administrator join approval
@app.get("/api/admin/join-requests")
def admin_join_requests(admin: dict = Depends(admin_user)):
    with db() as c:
        rows = c.execute("SELECT id,username,display_name,bio,avatar_mime,denied_count,created_at "
                         "FROM join_requests WHERE status='pending' AND data_purged=0 ORDER BY created_at ASC").fetchall()
        return [{"id": r["id"], "username": r["username"], "display_name": r["display_name"],
                 "bio": r["bio"], "avatar_url": f"/api/admin/join-requests/{r['id']}/avatar" if r["avatar_mime"] else None,
                 "denied_count": r["denied_count"], "created_at": r["created_at"]} for r in rows]


@app.get("/api/admin/accounts")
def admin_accounts(response: Response, admin: dict = Depends(admin_user)):
    """Return the server account directory for administrators only."""
    with db() as c:
        accounts = _admin_user_overview(c)
    response.headers["Cache-Control"] = "no-store"
    return accounts


class AdminDeleteAccountIn(BaseModel):
    confirmation: str
    password: str
    code: str | None = Field(default=None, min_length=6, max_length=6)


@app.delete("/api/admin/accounts/{uid}")
async def admin_delete_account(uid: int, body: AdminDeleteAccountIn, request: Request, response: Response,
                               admin: dict = Depends(admin_user)):
    """Permanently erase one account and its account-owned server data."""
    if uid == admin["id"]:
        raise HTTPException(400, "You cannot delete the account you are currently using")
    reauth_rules = _check_reauth_allowed(request, int(admin["id"]))
    if not verify_password(admin.get("password_hash"), body.password):
        _record_failed_verification(reauth_rules, request, int(admin["id"]))
        raise HTTPException(403, "Your administrator password is incorrect")
    if admin.get("totp_enabled"):
        if not body.code:
            raise HTTPException(403, "Enter your current authenticator code to permanently delete an account")
        try:
            secret = _totp_fernet().decrypt(bytes(admin["totp_secret_enc"])).decode("ascii")
        except Exception:
            raise HTTPException(503, "The administrator authenticator key is unavailable")
        if _verify_totp(secret, body.code, last_counter=admin.get("totp_last_counter", -1)) is None:
            _record_failed_verification(reauth_rules, request, int(admin["id"]))
            raise HTTPException(403, "The authenticator code is incorrect or has already been used")
    _clear_failed_verification(reauth_rules)

    file_ids_to_remove: set[str] = set()
    temp_upload_ids: set[str] = set()
    affected_user_ids: set[int] = set()
    affected_group_ids: set[int] = set()
    group_recipients: dict[int, set[int]] = {}
    surviving_shared_group_ids: set[int] = set()
    removed_username = ""
    result = {}
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        admin_row = c.execute(
            "SELECT is_admin,is_active,password_hash,totp_enabled,totp_secret_enc,totp_last_counter "
            "FROM users WHERE id=?", (admin["id"],)
        ).fetchone()
        if not admin_row or not admin_row["is_admin"] or not admin_row["is_active"]:
            raise HTTPException(403, "Administrator access is no longer available")
        if not verify_password(admin_row["password_hash"], body.password):
            raise HTTPException(403, "Your administrator password has changed. Sign in again and retry.")
        if admin_row["totp_enabled"]:
            if not body.code:
                raise HTTPException(403, "Enter your current authenticator code to permanently delete an account")
            try:
                secret = _totp_fernet().decrypt(bytes(admin_row["totp_secret_enc"])).decode("ascii")
            except Exception:
                raise HTTPException(503, "The administrator authenticator key is unavailable")
            counter = _verify_totp(secret, body.code, last_counter=admin_row["totp_last_counter"])
            if counter is None:
                raise HTTPException(403, "The authenticator code is incorrect or has already been used")
            c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, admin["id"]))

        target = c.execute(
            "SELECT id,username,is_admin,is_active FROM users WHERE id=?", (uid,)
        ).fetchone()
        if not target:
            raise HTTPException(404, "Account not found")
        removed_username = target["username"]
        expected_confirmation = f"DELETE @{removed_username}"
        if body.confirmation != expected_confirmation:
            raise HTTPException(422, f'Type "{expected_confirmation}" exactly to confirm permanent deletion')
        if target["is_admin"] and target["is_active"]:
            active_admins = c.execute(
                "SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1"
            ).fetchone()[0]
            if active_admins <= 1:
                raise HTTPException(409, "The last active administrator account cannot be deleted")

        # Find all conversations this account participates in. Direct-message
        # conversations are account-specific and are erased for both participants.
        memberships = c.execute(
            "SELECT m.group_id,m.role,g.kind FROM members m JOIN groups g ON g.id=m.group_id "
            "WHERE m.user_id=?", (uid,)
        ).fetchall()
        created_groups = c.execute(
            "SELECT id,kind FROM groups WHERE created_by=?", (uid,)
        ).fetchall()
        content_groups = c.execute(
            "SELECT id,kind FROM groups g WHERE "
            "EXISTS (SELECT 1 FROM messages m WHERE m.group_id=g.id AND m.user_id=?) "
            "OR EXISTS (SELECT 1 FROM files f WHERE f.group_id=g.id AND f.uploader_id=?)", (uid, uid)
        ).fetchall()
        affected_group_ids = {int(row["group_id"]) for row in memberships}
        affected_group_ids.update(int(row["id"]) for row in created_groups)
        affected_group_ids.update(int(row["id"]) for row in content_groups)
        dm_group_ids = {int(row["group_id"]) for row in memberships if row["kind"] == "dm"}
        dm_group_ids.update(int(row["id"]) for row in created_groups if row["kind"] == "dm")
        dm_group_ids.update(int(row["id"]) for row in content_groups if row["kind"] == "dm")
        target_admin_group_ids = {int(row["group_id"]) for row in memberships if row["role"] == "admin"}
        shared_group_ids = affected_group_ids - dm_group_ids
        for gid in affected_group_ids:
            recipients = {int(member_row["user_id"]) for member_row in c.execute(
                "SELECT user_id FROM members WHERE group_id=? AND user_id<>?", (gid, uid)
            ).fetchall()}
            group_recipients[gid] = recipients
            affected_user_ids.update(recipients)

        # Capture all disk objects before deleting their metadata. The actual
        # filesystem removals happen only after the SQLite transaction commits.
        temp_upload_ids = {r["id"] for r in c.execute(
            "SELECT id FROM uploads WHERE user_id=?", (uid,)
        ).fetchall()}
        owned_file_ids = {r["id"] for r in c.execute(
            "SELECT id FROM files WHERE uploader_id=?", (uid,)
        ).fetchall()}
        dm_file_ids = set()
        for dm_gid in dm_group_ids:
            dm_file_ids.update(r["id"] for r in c.execute(
                "SELECT id FROM files WHERE group_id=?", (dm_gid,)
            ).fetchall())
        target_message_rows = c.execute(
            "SELECT id,file_id FROM messages WHERE user_id=?", (uid,)
        ).fetchall()
        target_message_file_ids = {r["file_id"] for r in target_message_rows if r["file_id"]}
        messages_to_delete = int(c.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id=?", (uid,)
        ).fetchone()[0])
        for dm_gid in dm_group_ids:
            messages_to_delete += int(c.execute(
                "SELECT COUNT(*) FROM messages WHERE group_id=? AND user_id<>?", (dm_gid, uid)
            ).fetchone()[0])
        file_ids_to_remove.update(owned_file_ids)
        file_ids_to_remove.update(dm_file_ids)

        # If another member's shared-group message points to a file uploaded by
        # this account, retain the text message but remove its media reference.
        # message_dict renders the existing server-missing media placeholder.
        if owned_file_ids:
            stamp = now()
            c.execute(
                "UPDATE messages SET "
                "attachment_name=COALESCE(attachment_name,(SELECT name FROM files WHERE files.id=messages.file_id)), "
                "attachment_mime=COALESCE(attachment_mime,(SELECT mime FROM files WHERE files.id=messages.file_id)), "
                "file_id=NULL,attachment_deleted_at=?,attachment_deleted_by_user_id=NULL, "
                "attachment_deleted_by_username=NULL,attachment_deletion_source='server_missing' "
                "WHERE file_id IN (SELECT id FROM files WHERE uploader_id=?) AND user_id<>?",
                (stamp, uid, uid)
            )

        # Clear forward provenance before removing the original messages.
        c.execute(
            "UPDATE messages SET forwarded_from_id=NULL WHERE forwarded_from_id IN "
            "(SELECT id FROM messages WHERE user_id=?)", (uid,)
        )
        # Remove the account's authored messages in all surviving shared groups.
        c.execute("DELETE FROM messages WHERE user_id=?", (uid,))

        # Delete each DM group before removing the target's membership, so DMs
        # created by the other participant are still found through membership.
        for dm_gid in dm_group_ids:
            c.execute("DELETE FROM groups WHERE id=? AND kind='dm'", (dm_gid,))
        # Remove the account's remaining memberships before checking whether
        # shared groups still have members or need a replacement group admin.
        c.execute("DELETE FROM members WHERE user_id=?", (uid,))

        # Remove now-empty non-DM groups. If a shared group remains but its
        # deleted member was the only group admin, promote an existing active
        # global admin first, then the oldest remaining member.
        additional_group_messages_deleted = 0
        for gid in shared_group_ids:
            remaining = c.execute("SELECT COUNT(*) FROM members WHERE group_id=?", (gid,)).fetchone()[0]
            if remaining == 0:
                additional_group_messages_deleted += int(c.execute(
                    "SELECT COUNT(*) FROM messages WHERE group_id=?", (gid,)
                ).fetchone()[0])
                extra_file_rows = c.execute("SELECT id FROM files WHERE group_id=?", (gid,)).fetchall()
                file_ids_to_remove.update(r["id"] for r in extra_file_rows)
                c.execute("DELETE FROM groups WHERE id=?", (gid,))
                continue
            surviving_shared_group_ids.add(gid)
            existing_group_admin = c.execute(
                "SELECT 1 FROM members m JOIN users u ON u.id=m.user_id "
                "WHERE m.group_id=? AND m.role='admin' AND u.is_active=1 LIMIT 1", (gid,)
            ).fetchone() if gid in target_admin_group_ids else True
            if not existing_group_admin:
                successor = c.execute(
                    "SELECT m.user_id FROM members m JOIN users u ON u.id=m.user_id "
                    "WHERE m.group_id=? AND u.is_active=1 "
                    "ORDER BY u.is_admin DESC,m.rowid ASC LIMIT 1", (gid,)
                ).fetchone()
                if successor:
                    c.execute("UPDATE members SET role='admin' WHERE group_id=? AND user_id=?",
                              (gid, successor["user_id"]))

        # Delete all files uploaded by this account. Any media references in
        # other users' messages were detached above; the message text remains.
        if owned_file_ids:
            c.execute("DELETE FROM files WHERE uploader_id=?", (uid,))

        # Files attached only to messages authored by this account can now be
        # safely erased as orphans, even if an older schema had another uploader.
        for fid in target_message_file_ids:
            if c.execute("SELECT 1 FROM files WHERE id=?", (fid,)).fetchone() and not c.execute(
                "SELECT 1 FROM messages WHERE file_id=? LIMIT 1", (fid,)
            ).fetchone():
                c.execute("DELETE FROM files WHERE id=?", (fid,))
                file_ids_to_remove.add(fid)

        # DMs and empty groups may have cascaded file records; retain their disk ids.
        file_ids_to_remove.update(dm_file_ids)
        file_ids_to_remove.update(owned_file_ids)
        if temp_upload_ids:
            c.execute("DELETE FROM uploads WHERE user_id=?", (uid,))

        # Deleting the user cascades sessions, 2FA challenges, privacy settings,
        # blocks, reactions, stars, reports and other user-owned relationships.
        # Remove the onboarding request and hashed request token associated with
        # the approved username so the deleted account leaves no registration residue.
        c.execute("DELETE FROM join_requests WHERE username=?", (removed_username,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))

        result = {
            "ok": True,
            "username": removed_username,
            "files_deleted": len(file_ids_to_remove),
            "messages_deleted": messages_to_delete + additional_group_messages_deleted,
            "direct_conversations_deleted": len(dm_group_ids),
            "shared_groups_preserved": len(surviving_shared_group_ids),
        }

    # Best-effort physical cleanup after the committed database purge. A later
    # stale-upload sweep also removes orphaned blobs if the OS temporarily locks one.
    for file_id in file_ids_to_remove:
        try:
            (FILES_DIR / file_id).unlink(missing_ok=True)
        except OSError:
            pass
    for upload_id in temp_upload_ids:
        try:
            (TMP_DIR / upload_id).unlink(missing_ok=True)
        except OSError:
            pass

    await hub.kick_user(uid)
    await hub.send_to_all({"type": "users_changed"})
    if affected_user_ids:
        await hub.send_to_users(affected_user_ids, {"type": "groups_changed"})
    for gid in surviving_shared_group_ids:
        recipients = group_recipients.get(gid, set())
        if recipients:
            await hub.send_to_users(recipients, {"type": "message_refresh", "group_id": gid})
    await hub.broadcast_presence()
    response.headers["Cache-Control"] = "no-store"
    return result


@app.get("/api/admin/join-requests/{request_id}/avatar")
def admin_join_request_avatar(request_id: int, admin: dict = Depends(admin_user)):
    with db() as c:
        row = c.execute("SELECT avatar_mime,avatar_blob FROM join_requests WHERE id=? AND status='pending' AND data_purged=0",
                        (request_id,)).fetchone()
    if not row or not row["avatar_mime"] or not row["avatar_blob"]:
        raise HTTPException(404, "Profile picture not found")
    return Response(content=row["avatar_blob"], media_type=row["avatar_mime"],
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


class JoinDecisionIn(BaseModel):
    decision: str


@app.post("/api/admin/join-requests/{request_id}/decision")
async def admin_decide_join_request(request_id: int, body: JoinDecisionIn, admin: dict = Depends(admin_user)):
    if body.decision not in {"approve", "deny"}:
        raise HTTPException(422, "Choose approve or deny")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM join_requests WHERE id=? AND status='pending' AND data_purged=0",
                        (request_id,)).fetchone()
        if not row:
            raise HTTPException(404, "This join request is no longer pending")
        if body.decision == "approve":
            try:
                cur = c.execute(
                    "INSERT INTO users (username,display_name,bio,avatar_mime,avatar_blob,password_hash,is_admin,is_active,created_at) "
                    "VALUES (?,?,?,?,?,?,0,1,?)",
                    (row["username"], row["display_name"], row["bio"], row["avatar_mime"], row["avatar_blob"],
                     row["password_hash"], now()))
            except sqlite3.IntegrityError:
                raise HTTPException(409, "That username was registered by another route before this request was approved")
            new_uid = int(cur.lastrowid)
            c.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (new_uid,))
            general = c.execute("SELECT id FROM groups WHERE name='General' AND kind='chat'").fetchone()
            if general:
                c.execute("INSERT OR IGNORE INTO members (group_id,user_id,role) VALUES (?,?,?)",
                          (general["id"], new_uid, "member"))
            denied_count = row["denied_count"]
            c.execute("UPDATE join_requests SET status='approved',password_hash='',display_name='',bio='',"
                      "avatar_mime=NULL,avatar_blob=NULL,data_purged=1,updated_at=? WHERE id=?", (now(), request_id))
            result = {"decision": "approved", "username": row["username"], "denied_count": denied_count}
        else:
            denied_count = int(row["denied_count"]) + 1
            if denied_count >= 3:
                # Keep only a minimal status tombstone; submitted profile and credential data is erased.
                c.execute("UPDATE join_requests SET status='denied',denied_count=?,password_hash='',display_name='',bio='',"
                          "avatar_mime=NULL,avatar_blob=NULL,data_purged=1,updated_at=? WHERE id=?",
                          (denied_count, now(), request_id))
            else:
                c.execute("UPDATE join_requests SET status='denied',denied_count=?,updated_at=? WHERE id=?",
                          (denied_count, now(), request_id))
            result = {"decision": "denied", "username": row["username"], "denied_count": denied_count,
                      "data_purged": denied_count >= 3}
    await hub.send_to_users(_online_admin_ids(), {"type": "join_requests_changed"})
    if body.decision == "approve":
        await hub.send_to_all({"type": "users_changed"})
    return result


# ---------------------------------------------------------------- server administration
class ServerSettingsIn(BaseModel):
    max_storage_gb: int = Field(
        ge=SERVER_STORAGE_MIN_GB,
        le=SERVER_STORAGE_MAX_GB,
        description="Whole-number XACIONA file-storage quota in GB (1 to 1,048,576).",
    )


@app.get("/api/admin/server/dashboard")
def admin_server_dashboard(admin: dict = Depends(admin_user)):
    with db() as c:
        storage = _storage_snapshot(c)
        limit_gb = storage["limit_bytes"] // 1024**3
        users = _admin_user_overview(c)
    return {
        "storage": storage,
        "max_storage_gb": int(limit_gb),
        "min_storage_gb": SERVER_STORAGE_MIN_GB,
        "max_allowed_storage_gb": SERVER_STORAGE_MAX_GB,
        "storage_step_gb": SERVER_STORAGE_STEP_GB,
        "reserve_gb": SERVER_STORAGE_RESERVE_GB,
        "monitor": _server_monitor_snapshot(),
        "users": users,
    }


@app.get("/api/admin/server/metrics")
def admin_server_metrics(admin: dict = Depends(admin_user)):
    with db() as c:
        storage = _storage_snapshot(c)
    return {"storage": storage, "monitor": _server_monitor_snapshot()}


@app.get("/api/admin/server/security")
def admin_server_security(response: Response, admin: dict = Depends(admin_user)):
    """Read-only, global-admin-only view of persistent rate-limit activity."""
    summary = rate_limit_dashboard_summary()
    response.headers["Cache-Control"] = "no-store"
    return summary


@app.patch("/api/admin/server/settings")
def update_server_settings(body: ServerSettingsIn, admin: dict = Depends(admin_user)):
    with db() as c:
        c.execute(
            "INSERT INTO server_settings (key,value,updated_at,updated_by_user_id) VALUES ('storage_limit_gb',?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at,"
            "updated_by_user_id=excluded.updated_by_user_id",
            (str(body.max_storage_gb), now(), admin["id"]),
        )
        storage = _storage_snapshot(c)
    return {"ok": True, "max_storage_gb": body.max_storage_gb, "storage": storage}


# ---------------------------------------------------------------- users
@app.get("/api/users")
def list_users(user: dict = Depends(current_user)):
    with db() as c:
        rows = c.execute("SELECT * FROM users ORDER BY display_name COLLATE NOCASE").fetchall()
        out = []
        for r in rows:
            d = public_user_for(c, r, user["id"])
            if user["is_admin"]:
                d["is_active"] = bool(r["is_active"])
            elif not r["is_active"]:
                continue
            out.append(d)
        return out


class NewUserIn(BaseModel):
    username: str
    password: str
    display_name: str = ""
    is_admin: bool = False


@app.post("/api/admin/users")
async def admin_create_user(body: NewUserIn, admin: dict = Depends(admin_user)):
    with db() as c:
        uid = create_user(c, body.username, body.password, body.display_name, body.is_admin)
        row = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        user_payload = public_user_for(c, row, admin["id"])
        general = c.execute("SELECT id FROM groups WHERE name = 'General'").fetchone()
    await hub.send_to_all({"type": "users_changed"})
    if general:
        await hub.send_to_users([uid], {"type": "groups_changed"})
    return {**user_payload, "is_active": True}


class UserPatch(BaseModel):
    password: str | None = None
    is_active: bool | None = None
    is_admin: bool | None = None
    display_name: str | None = None


@app.patch("/api/admin/users/{uid}")
async def admin_patch_user(uid: int, body: UserPatch, admin: dict = Depends(admin_user)):
    with db() as c:
        target = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not target:
            raise HTTPException(404, "User not found")
        if uid == admin["id"] and (body.is_active is False or body.is_admin is False):
            raise HTTPException(400, "You can't deactivate or demote yourself")
        if body.password is not None:
            check_password(body.password)
            c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(body.password), uid))
            c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            c.execute("DELETE FROM login_challenges WHERE user_id = ?", (uid,))
        if body.display_name is not None and body.display_name.strip():
            c.execute("UPDATE users SET display_name = ? WHERE id = ?", (body.display_name.strip()[:60], uid))
        if body.is_admin is not None:
            c.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(body.is_admin), uid))
        if body.is_active is not None:
            c.execute("UPDATE users SET is_active = ?, deactivated_until=NULL WHERE id = ?", (int(body.is_active), uid))
            if not body.is_active:
                c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
                c.execute("DELETE FROM login_challenges WHERE user_id = ?", (uid,))
        row = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        user_payload = public_user_for(c, row, admin["id"])
    if body.is_active is False or body.password is not None:
        await hub.kick(uid)
    await hub.send_to_all({"type": "users_changed"})
    return {**user_payload, "is_active": bool(row["is_active"])}


# ---------------------------------------------------------------- groups
@app.get("/api/groups")
def my_groups(user: dict = Depends(current_user)):
    with db() as c:
        rows = c.execute(
            "SELECT g.*, m.role, latest.body AS last_body, latest.created_at AS last_at, "
            "latest.user_id AS last_user_id, latest.file_id AS last_file_id, latest.expires_at AS last_expires_at, "
            "latest.moderation_label AS last_moderation_label, "
            "latest.message_deleted_at AS last_message_deleted_at, "
            "latest.message_deleted_by_user_id AS last_message_deleted_by_user_id, "
            "latest.message_deleted_by_username AS last_message_deleted_by_username "
            "FROM groups g JOIN members m ON m.group_id = g.id "
            "LEFT JOIN messages latest ON latest.id = ("
            "  SELECT id FROM messages WHERE group_id = g.id AND (expires_at IS NULL OR expires_at > ?) "
            "  ORDER BY id DESC LIMIT 1"
            ") WHERE m.user_id = ? "
            "ORDER BY (g.kind = 'dm'), g.name COLLATE NOCASE", (now(), user["id"])).fetchall()
        groups = []
        for g in rows:
            if g["kind"] == "dm":
                peer = c.execute("SELECT user_id FROM members WHERE group_id=? AND user_id!=?", (g["id"], user["id"])).fetchone()
                if peer and is_blocked_between(c, user["id"], peer["user_id"]):
                    continue
            item = group_dict(c, g, g["role"], user)
            if g["last_moderation_label"]:
                last_message = g["last_moderation_label"]
            elif g["last_message_deleted_at"]:
                actor = f"@{g['last_message_deleted_by_username']}" if g["last_message_deleted_by_username"] else "A user"
                last_message = (f"{actor} deleted the message"
                                if g["last_message_deleted_by_user_id"] == g["last_user_id"]
                                else f"Deleted by {actor}")
            else:
                last_message = g["last_body"] or ("Shared a file" if g["last_file_id"] else "")
            item["last_message"] = last_message
            item["last_at"] = g["last_at"]
            item["last_user_id"] = g["last_user_id"]
            item["last_expires_at"] = g["last_expires_at"]
            groups.append(item)
        return groups


@app.get("/api/admin/groups")
def all_groups(admin: dict = Depends(admin_user)):
    with db() as c:
        rows = c.execute(
            "SELECT g.*, (SELECT COUNT(*) FROM members WHERE group_id = g.id) AS n "
            "FROM groups g WHERE kind != 'dm' ORDER BY name COLLATE NOCASE").fetchall()
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "members": r["n"]} for r in rows]


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: str = "chat"
    members: list[str] = []


@app.post("/api/groups")
async def create_group(body: GroupIn, admin: dict = Depends(admin_user)):
    if body.kind not in ("chat", "announcement"):
        raise HTTPException(422, "Kind must be chat or announcement")
    name = body.name.strip()
    with db() as c:
        try:
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES (?,?,?,?)",
                            (name, body.kind, admin["id"], now())).lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(409, "A group with that name already exists")
        c.execute("INSERT INTO members VALUES (?,?,?)", (gid, admin["id"], "admin"))
        for uname in body.members:
            u = c.execute("SELECT id FROM users WHERE username = ? AND is_active = 1", (uname.strip(),)).fetchone()
            if u:
                c.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (gid, u["id"], "member"))
        g = get_group(c, gid)
        ids = member_ids(c, gid)
        result = group_dict(c, g, "admin", admin)
    await hub.send_to_users(ids, {"type": "groups_changed"})
    return result


@app.delete("/api/groups/{gid}")
async def delete_group(gid: int, admin: dict = Depends(admin_user)):
    with db() as c:
        g = get_group(c, gid)
        if g["name"] == "General" and g["kind"] == "chat":
            raise HTTPException(400, "The General channel can't be deleted")
        ids = member_ids(c, gid)
        files = [r["id"] for r in c.execute("SELECT id FROM files WHERE group_id = ?", (gid,))]
        c.execute("DELETE FROM groups WHERE id = ?", (gid,))
    for fid in files:
        (FILES_DIR / fid).unlink(missing_ok=True)
    await hub.send_to_users(ids, {"type": "groups_changed"})
    return {"ok": True}


class DMIn(BaseModel):
    user_id: int


@app.post("/api/dm")
async def open_dm(body: DMIn, user: dict = Depends(current_user)):
    if body.user_id == user["id"]:
        raise HTTPException(400, "Pick someone else")
    a, b = sorted((user["id"], body.user_id))
    name = f"dm:{a}:{b}"
    created = False
    with db() as c:
        other = c.execute("SELECT id FROM users WHERE id = ? AND is_active = 1", (body.user_id,)).fetchone()
        if not other:
            raise HTTPException(404, "User not found")
        if is_blocked_between(c, user["id"], body.user_id):
            raise HTTPException(403, "This direct conversation is unavailable")
        g = c.execute("SELECT * FROM groups WHERE name = ?", (name,)).fetchone()
        if not g:
            prefs = ensure_user_settings(c, user["id"])
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES (?,?,?,?)",
                            (name, "dm", user["id"], now())).lastrowid
            c.execute("UPDATE groups SET disappearing_seconds=? WHERE id=?",
                      (prefs["default_disappearing_seconds"], gid))
            c.execute("INSERT INTO members VALUES (?,?,'member')", (gid, a))
            c.execute("INSERT INTO members VALUES (?,?,'member')", (gid, b))
            g = get_group(c, gid)
            created = True
        result = group_dict(c, g, "member", user)
    if created:
        await hub.send_to_users([body.user_id], {"type": "groups_changed"})
    return result


# ---------------------------------------------------------------- members
@app.get("/api/groups/{gid}/members")
def group_members(gid: int, user: dict = Depends(current_user)):
    with db() as c:
        require_member(c, gid, user)
        rows = c.execute(
            "SELECT u.id, u.username, u.display_name, m.role FROM members m JOIN users u ON u.id = m.user_id "
            "WHERE m.group_id = ? AND u.is_active = 1 ORDER BY u.display_name COLLATE NOCASE", (gid,)).fetchall()
    return [dict(r) for r in rows]


class MemberIn(BaseModel):
    role: str = "member"


@app.put("/api/groups/{gid}/members/{uid}")
async def set_member(gid: int, uid: int, body: MemberIn, user: dict = Depends(current_user)):
    if body.role not in ROLES:
        raise HTTPException(422, "Role must be admin, member or readonly")
    with db() as c:
        g = get_group(c, gid)
        if not can_manage(g, role_of(c, gid, user["id"]), user):
            raise HTTPException(403, "Only group admins can change members")
        if not c.execute("SELECT 1 FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone():
            raise HTTPException(404, "User not found")
        c.execute("INSERT OR REPLACE INTO members VALUES (?,?,?)", (gid, uid, body.role))
        ids = member_ids(c, gid)
    await hub.send_to_users(ids, {"type": "members_changed", "group_id": gid})
    await hub.send_to_users([uid], {"type": "groups_changed"})
    return {"ok": True}


@app.delete("/api/groups/{gid}/members/{uid}")
async def remove_member(gid: int, uid: int, user: dict = Depends(current_user)):
    with db() as c:
        g = get_group(c, gid)
        role = role_of(c, gid, user["id"])
        if g["kind"] == "dm" or not (can_manage(g, role, user) or (uid == user["id"] and role)):
            raise HTTPException(403, "You can't remove this member")
        ids = member_ids(c, gid)
        c.execute("DELETE FROM members WHERE group_id = ? AND user_id = ?", (gid, uid))
    await hub.send_to_users(ids, {"type": "members_changed", "group_id": gid})
    await hub.send_to_users([uid], {"type": "groups_changed"})
    return {"ok": True}


# ---------------------------------------------------------------- messages
@app.get("/api/groups/{gid}/messages")
def history(gid: int, before: int | None = None, limit: int = 50, user: dict = Depends(current_user)):
    limit = max(1, min(limit, 200))
    cleanup_expired_messages()
    with db() as c:
        group, _role = require_member(c, gid, user)
        if group["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in member_ids(c, gid) if peer_id != user["id"]):
            raise HTTPException(404, "Conversation not found")
        rows = c.execute(
            MESSAGE_SQL + "WHERE m.group_id = ? AND m.id < ? "
            "AND (m.expires_at IS NULL OR m.expires_at > ?) "
            "ORDER BY m.id DESC LIMIT ?",
            (gid, before or 2**62, now(), limit)
        ).fetchall()
    return {"messages": [viewer_message_dict(r, user["id"]) for r in reversed(rows)], "has_more": len(rows) == limit}


class ReactionIn(BaseModel):
    emoji: str = Field(min_length=1, max_length=16)


class ForwardIn(BaseModel):
    message_id: int


def _message_for_member(c, message_id: int, user: dict):
    row = c.execute(MESSAGE_SQL + "WHERE m.id=?", (message_id,)).fetchone()
    if not row or (row["expires_at"] is not None and row["expires_at"] <= now()):
        raise HTTPException(404, "Message not found")
    group, role = require_member(c, row["group_id"], user)
    if group["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in member_ids(c, group["id"]) if peer_id != user["id"]):
        raise HTTPException(404, "Message not found")
    return row, group, role


def _discard_file_if_unused(c, file_id: str | None) -> None:
    if not file_id:
        return
    if c.execute("SELECT 1 FROM messages WHERE file_id=? LIMIT 1", (file_id,)).fetchone():
        return
    c.execute("DELETE FROM files WHERE id=?", (file_id,))
    (FILES_DIR / file_id).unlink(missing_ok=True)


@app.post("/api/messages/{message_id}/reactions")
async def add_message_reaction(message_id: int, body: ReactionIn, user: dict = Depends(current_user)):
    emoji = body.emoji.strip()
    if not emoji or any(ch.isspace() for ch in emoji):
        raise HTTPException(422, "Choose a single emoji")
    with db() as c:
        row, group, _role = _message_for_member(c, message_id, user)
        if row["moderation_label"] or row["message_deleted_at"]:
            raise HTTPException(409, "This message is no longer available for reactions")
        c.execute("INSERT OR IGNORE INTO message_reactions (message_id,user_id,emoji,created_at) VALUES (?,?,?,?)",
                  (message_id, user["id"], emoji, now()))
        ids = member_ids(c, group["id"])
    await hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}


@app.delete("/api/messages/{message_id}/reactions")
async def remove_message_reaction(message_id: int, emoji: str, user: dict = Depends(current_user)):
    with db() as c:
        row, group, _role = _message_for_member(c, message_id, user)
        c.execute("DELETE FROM message_reactions WHERE message_id=? AND user_id=? AND emoji=?",
                  (message_id, user["id"], emoji))
        ids = member_ids(c, group["id"])
    await hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}


@app.post("/api/messages/{message_id}/pin")
async def pin_message(message_id: int, user: dict = Depends(current_user)):
    with db() as c:
        row, group, role = _message_for_member(c, message_id, user)
        if not can_manage(group, role, user):
            raise HTTPException(403, "Only a group admin can pin messages")
        c.execute("UPDATE messages SET pinned_at=?,pinned_by_id=? WHERE id=?", (now(), user["id"], message_id))
        ids = member_ids(c, group["id"])
    await hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}


@app.delete("/api/messages/{message_id}/pin")
async def unpin_message(message_id: int, user: dict = Depends(current_user)):
    with db() as c:
        row, group, role = _message_for_member(c, message_id, user)
        if not can_manage(group, role, user):
            raise HTTPException(403, "Only a group admin can unpin messages")
        c.execute("UPDATE messages SET pinned_at=NULL,pinned_by_id=NULL WHERE id=?", (message_id,))
        ids = member_ids(c, group["id"])
    await hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}


@app.post("/api/messages/{message_id}/star")
def star_message(message_id: int, user: dict = Depends(current_user)):
    with db() as c:
        _row, _group, _role = _message_for_member(c, message_id, user)
        c.execute("INSERT OR IGNORE INTO message_stars (message_id,user_id,created_at) VALUES (?,?,?)",
                  (message_id, user["id"], now()))
    return {"ok": True}


@app.delete("/api/messages/{message_id}/star")
def unstar_message(message_id: int, user: dict = Depends(current_user)):
    with db() as c:
        _row, _group, _role = _message_for_member(c, message_id, user)
        c.execute("DELETE FROM message_stars WHERE message_id=? AND user_id=?", (message_id, user["id"]))
    return {"ok": True}


@app.get("/api/me/starred")
def starred_messages(user: dict = Depends(current_user)):
    with db() as c:
        rows = c.execute(
            MESSAGE_SQL + "JOIN message_stars ms ON ms.message_id=m.id "
            "JOIN groups g ON g.id=m.group_id WHERE ms.user_id=? "
            "AND (m.expires_at IS NULL OR m.expires_at>?) "
            "ORDER BY ms.created_at DESC LIMIT 200",
            (user["id"], now())).fetchall()
        result = []
        for row in rows:
            role = role_of(c, row["group_id"], user["id"])
            if role is None:
                continue
            grp = c.execute("SELECT name,kind FROM groups WHERE id=?", (row["group_id"],)).fetchone()
            if not grp or (grp["kind"] == "dm" and any(
                is_blocked_between(c, user["id"], peer_id)
                for peer_id in member_ids(c, row["group_id"]) if peer_id != user["id"])):
                continue
            item = viewer_message_dict(row, user["id"])
            item["group_title"] = grp["name"]
            result.append(item)
    return {"messages": result}


@app.post("/api/messages/{message_id}/report")
async def report_message(message_id: int, user: dict = Depends(current_user)):
    with db() as c:
        row, group, role = _message_for_member(c, message_id, user)
        if row["user_id"] == user["id"]:
            raise HTTPException(400, "You can't report your own message")
        if row["message_deleted_at"]:
            raise HTTPException(409, "This message has already been deleted")
        if row["moderation_label"]:
            return {"status": "already_moderated", "label": row["moderation_label"]}
        c.execute("INSERT OR IGNORE INTO message_reports (message_id,user_id,created_at) VALUES (?,?,?)",
                  (message_id, user["id"], now()))
        admin_report = bool(user.get("is_admin")) or role == "admin"
        reporter_count = c.execute(
            "SELECT COUNT(*) FROM message_reports mr JOIN members m "
            "ON m.user_id=mr.user_id AND m.group_id=? "
            "JOIN users u ON u.id=mr.user_id "
            "WHERE mr.message_id=? AND mr.user_id<>? AND m.role<>'admin' AND u.is_admin=0",
            (group["id"], message_id, row["user_id"])).fetchone()[0]
        eligible = c.execute(
            "SELECT COUNT(*) FROM members m JOIN users u ON u.id=m.user_id "
            "WHERE m.group_id=? AND m.user_id<>? AND m.role<>'admin' AND u.is_admin=0",
            (group["id"], row["user_id"])).fetchone()[0]
        threshold = max(1, (eligible * 60 + 99) // 100)
        moderated = admin_report or reporter_count >= threshold
        label = f"Reported by @{user['username']}" if admin_report else "Mass report take placed"
        file_id = row["file_id"] if moderated else None
        if moderated:
            c.execute(
                "UPDATE messages SET body='',file_id=NULL,moderation_label=?,deleted_by_user_id=?, "
                "attachment_name=NULL,attachment_mime=NULL WHERE id=?",
                (label, user["id"], message_id)
            )
            _discard_file_if_unused(c, file_id)
        ids = member_ids(c, group["id"])
    if moderated:
        await hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"status": "moderated" if moderated else "recorded", "count": reporter_count,
            "threshold": threshold, "label": label if moderated else None}


@app.delete("/api/messages/{message_id}")
async def delete_message(message_id: int, user: dict = Depends(current_user)):
    """Delete a user's own message, or let an administrator delete another member's message."""
    with db() as c:
        row, group, role = _message_for_member(c, message_id, user)
        # Tombstones and moderation notices are retained as conversation context;
        # they are not eligible for another deletion action.
        if row["message_deleted_at"] or row["moderation_label"]:
            raise HTTPException(409, "This message has already been deleted or moderated")

        is_owner = int(row["user_id"]) == int(user["id"])
        is_admin_actor = bool(user.get("is_admin")) or can_manage(group, role, user)
        if not is_owner and not is_admin_actor:
            raise HTTPException(403, "Only the sender or an administrator can delete this message")

        file_id = row["file_id"]
        c.execute(
            "UPDATE messages SET body='',file_id=NULL,attachment_name=NULL,attachment_mime=NULL, "
            "attachment_deleted_by_user_id=NULL,attachment_deleted_by_username=NULL, "
            "attachment_deleted_at=NULL,attachment_deletion_source=NULL, "
            "message_deleted_at=?,message_deleted_by_user_id=?,message_deleted_by_username=?, "
            "pinned_at=NULL,pinned_by_id=NULL WHERE id=?",
            (now(), user["id"], user["username"], message_id)
        )
        c.execute("DELETE FROM message_reactions WHERE message_id=?", (message_id,))
        c.execute("DELETE FROM message_user_deletions WHERE message_id=?", (message_id,))
        _discard_file_if_unused(c, file_id)
        notify_ids = member_ids(c, group["id"])
    await hub.send_to_users(notify_ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True, "scope": "everyone", "deleted_by": user["username"]}

@app.delete("/api/messages/{message_id}/attachment")
async def delete_message_attachment(message_id: int, user: dict = Depends(current_user)):
    with db() as c:
        row, group, role = _message_for_member(c, message_id, user)
        if row["user_id"] != user["id"] and not (bool(user.get("is_admin")) or can_manage(group, role, user)):
            raise HTTPException(403, "Only the sender or an administrator can delete this attachment")
        if not row["file_id"]:
            raise HTTPException(404, "Attachment not found")
        file_id = row["file_id"]
        if (FILES_DIR / file_id).is_file():
            # The application is removing an existing blob, so attribution is
            # appropriate and the username snapshot is retained permanently.
            c.execute(
                "UPDATE messages SET file_id=NULL,deleted_by_user_id=?, "
                "attachment_deleted_by_user_id=?,attachment_deleted_by_username=?, "
                "attachment_deleted_at=?,attachment_deletion_source='user' WHERE id=?",
                (user["id"], user["id"], user["username"], now(), message_id))
        else:
            # If the blob vanished outside the application before the request,
            # do not attribute that earlier loss to the user who clicked Delete.
            c.execute(
                "UPDATE messages SET file_id=NULL,deleted_by_user_id=NULL, "
                "attachment_deleted_by_user_id=NULL,attachment_deleted_by_username=NULL, "
                "attachment_deleted_at=?,attachment_deletion_source='server_missing' WHERE id=?",
                (now(), message_id))
        _discard_file_if_unused(c, file_id)
        ids = member_ids(c, group["id"])
    await hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}


@app.post("/api/groups/{gid}/messages/forward")
async def forward_message(gid: int, body: ForwardIn, user: dict = Depends(current_user)):
    with db() as c:
        source, _sg, _sr = _message_for_member(c, body.message_id, user)
        target_group, target_role = require_member(c, gid, user)
        if target_group["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                                  for peer_id in member_ids(c, gid) if peer_id != user["id"]):
            raise HTTPException(404, "Conversation not found")
        if not can_post(target_group, target_role, user):
            raise HTTPException(403, "You can't forward messages into this conversation")
        if source["moderation_label"] or source["message_deleted_at"]:
            raise HTTPException(409, "This message is no longer available to forward")
        new_file_id = None
        if source["file_id"]:
            old_file = c.execute("SELECT * FROM files WHERE id=?", (source["file_id"],)).fetchone()
            if not old_file or not (FILES_DIR / old_file["id"]).exists():
                raise HTTPException(404, "The original attachment is no longer available")
            new_file_id = uuid.uuid4().hex
            shutil.copyfile(FILES_DIR / old_file["id"], FILES_DIR / new_file_id)
            c.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?)",
                      (new_file_id, gid, user["id"], old_file["name"], old_file["size"], old_file["mime"], now()))
        copied = store_message(c, gid, user["id"], source["body"], new_file_id, forwarded_from_id=source["id"])
        recipients = member_ids(c, gid)
    copied["bio"] = ""
    await hub.send_to_users(recipients, {"type": "message", "message": copied})
    return copied


# ---------------------------------------------------------------- live socket
@app.websocket("/ws")
async def socket(ws: WebSocket):
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        await ws.close(code=1008)
        return
    token = ws.cookies.get(COOKIE)
    auth_context = auth_context_from_token(token)
    if not auth_context:
        await ws.close(code=1008)
        return
    user = auth_context["user"]
    session_id = auth_context["session"]["session_id"]
    await ws.accept()
    await hub.add(user["id"], session_id, ws)
    try:
        # Close the registration/revocation race: a session may have been
        # revoked after the first validation but before the socket was added.
        verified = auth_context_from_token(token)
        if not verified or verified["session"]["session_id"] != session_id:
            await ws.close(code=1008, reason="This session is no longer valid")
            return
        while True:
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=WS_SESSION_REVALIDATE_SECONDS)
            except asyncio.TimeoutError:
                # This server-side timeout runs even when mobile browsers suspend
                # their JavaScript timers and stop sending heartbeat pings.
                refreshed = auth_context_from_token(token)
                if not refreshed or refreshed["session"]["session_id"] != session_id:
                    await ws.close(code=1008, reason="This session has been signed out")
                    return
                continue
            except WebSocketDisconnect:
                break

            # Revalidate every inbound event, including pings and unknown event
            # types. A revoked or expired cookie must not keep a live socket.
            refreshed = auth_context_from_token(token)
            if not refreshed or refreshed["session"]["session_id"] != session_id:
                await ws.close(code=1008, reason="This session has been signed out")
                return
            fresh = refreshed["user"]

            try:
                msg = json.loads(raw)
                kind = msg.get("type")
            except (ValueError, AttributeError):
                continue
            if kind == "ping":
                await ws.send_json({"type": "pong"})
                continue
            if kind != "send":
                continue
            gid = msg.get("group_id")
            body = str(msg.get("body", "")).strip()
            reply_to_id = msg.get("reply_to_id")
            if not isinstance(reply_to_id, int):
                reply_to_id = None
            error = None
            ids: list[int] = []
            stored = None
            with db() as c:
                # Recheck the exact session immediately before the state-changing
                # operation, not merely the user account or socket registration.
                valid = c.execute(
                    "SELECT 1 FROM sessions WHERE session_id=? AND token_hash=? AND user_id=? AND expires_at>?",
                    (session_id, hash_token(token), fresh["id"], now()),
                ).fetchone()
                active_user = c.execute("SELECT is_active FROM users WHERE id=?", (fresh["id"],)).fetchone()
                if not valid or not active_user or not active_user["is_active"]:
                    await ws.close(code=1008, reason="This session has been signed out")
                    return
                g = c.execute("SELECT * FROM groups WHERE id = ?", (gid,)).fetchone() if isinstance(gid, int) else None
                role = role_of(c, gid, fresh["id"]) if g else None
                if not g or role is None:
                    error = "You're not a member of this group"
                elif g["kind"] == "dm" and any(is_blocked_between(c, fresh["id"], member_id)
                                                for member_id in member_ids(c, gid) if member_id != fresh["id"]):
                    error = "This direct conversation is unavailable"
                elif not can_post(g, role, fresh):
                    error = ("Only admins can post in this announcement channel"
                             if g["kind"] == "announcement" else "You have read-only access here")
                elif not body:
                    continue
                elif len(body) > MAX_MESSAGE_CHARS:
                    error = f"Messages are limited to {MAX_MESSAGE_CHARS} characters"
                elif reply_to_id and not c.execute("SELECT 1 FROM messages WHERE id=? AND group_id=?", (reply_to_id, gid)).fetchone():
                    error = "The message you're replying to is no longer available"
                else:
                    stored = store_message(c, gid, fresh["id"], body, reply_to_id=reply_to_id)
                    ids = member_ids(c, gid)
            if error:
                await ws.send_json({"type": "error", "group_id": gid, "message": error})
            else:
                stored["bio"] = ""
                await hub.send_to_users(ids, {"type": "message", "message": stored})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await hub.remove(user["id"], session_id, ws)


# ---------------------------------------------------------------- resumable uploads
def clean_filename(name: str) -> str:
    name = re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").split("/")[-1]).strip()
    return name[:200] or "file"


class UploadIn(BaseModel):
    group_id: int
    name: str
    size: int = Field(ge=0)


def own_upload(c, upload_id: str, user: dict):
    u = c.execute("SELECT * FROM uploads WHERE id = ? AND user_id = ?", (upload_id, user["id"])).fetchone()
    if not u:
        raise HTTPException(404, "Upload not found")
    return u


@app.post("/api/uploads")
def start_upload(body: UploadIn, request: Request, user: dict = Depends(current_user)):
    _request_budget_or_429("upload_start_user", str(user["id"]), 10, 60, _request_ip(request))
    if body.size > MAX_FILE_BYTES:
        raise HTTPException(413, f"A single file cannot exceed {MAX_FILE_BYTES // 1024**3} GB")
    with db() as c:
        # Serialize reservations so parallel upload starts cannot overbook the
        # selected quota or its one-gigabyte emergency reserve.
        c.execute("BEGIN IMMEDIATE")
        g, role = require_member(c, body.group_id, user)
        if g["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in member_ids(c, body.group_id) if peer_id != user["id"]):
            raise HTTPException(403, "This direct conversation is unavailable")
        if not can_post(g, role, user):
            raise HTTPException(403, "You can't share files in this group")

        counts = c.execute(
            "SELECT COUNT(*) AS server_count, "
            "SUM(CASE WHEN user_id=? THEN 1 ELSE 0 END) AS user_count "
            "FROM uploads", (user["id"],)
        ).fetchone()
        if int(counts["user_count"] or 0) >= MAX_ACTIVE_UPLOADS_PER_USER:
            raise HTTPException(429, f"You can have at most {MAX_ACTIVE_UPLOADS_PER_USER} active uploads")
        if int(counts["server_count"] or 0) >= MAX_ACTIVE_UPLOADS_SERVER:
            raise HTTPException(503, "The server is handling too many active uploads. Try again later.")

        file_total = int(c.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0] or 0)
        upload_total = int(c.execute("SELECT COALESCE(SUM(size),0) FROM uploads").fetchone()[0] or 0)
        used = file_total + upload_total
        quota = _storage_limit_bytes(c)
        hard_limit = quota + SERVER_STORAGE_RESERVE_BYTES
        if used + body.size > hard_limit:
            if used > quota:
                detail = "The server's 1 GB emergency storage reserve is exhausted. An administrator must clean up storage."
            else:
                detail = "The configured server storage limit would be exceeded. An administrator can increase the limit or clean up files."
            raise HTTPException(507, detail)

        # Include the unwritten portions of all active uploads in the physical
        # disk reservation check. This keeps parallel sessions from promising
        # more bytes than the host disk can accept.
        pending = c.execute("SELECT COALESCE(SUM(MAX(size-received,0)),0) FROM uploads").fetchone()[0] or 0
        free = shutil.disk_usage(DATA_DIR).free
        if body.size > max(0, free - int(pending) - MIN_FREE_DISK_BYTES):
            raise HTTPException(507, "The host disk does not have enough free space for this upload")

        uid = uuid.uuid4().hex
        (TMP_DIR / uid).touch(exist_ok=False)
        c.execute("INSERT INTO uploads VALUES (?,?,?,?,?,0,?)",
                  (uid, user["id"], body.group_id, clean_filename(body.name), body.size, now()))
    return {"id": uid, "chunk_size": CHUNK_SIZE, "received": 0}


@app.get("/api/uploads/{upload_id}")
def upload_status(upload_id: str, user: dict = Depends(current_user)):
    with db() as c:
        u = own_upload(c, upload_id, user)
    return {"received": u["received"], "size": u["size"]}


def _write_chunk(path: Path, offset: int, data: bytes) -> None:
    with open(path, "r+b") as f:
        f.seek(offset)
        f.write(data)


async def _read_bounded_chunk(request: Request, maximum: int) -> bytes:
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > maximum:
            raise HTTPException(413, "Upload chunks are limited to 8 MiB and the declared remaining file size")
        data.extend(part)
    return bytes(data)


@app.put("/api/uploads/{upload_id}")
async def upload_chunk(upload_id: str, offset: int, request: Request, user: dict = Depends(current_user)):
    if offset < 0:
        raise HTTPException(400, "Upload offset must not be negative")
    declared_length = request.headers.get("content-length")
    if declared_length:
        try:
            if int(declared_length) > UPLOAD_CHUNK_BYTES:
                raise HTTPException(413, "Upload chunks are limited to 8 MiB")
        except ValueError:
            raise HTTPException(400, "Invalid Content-Length")

    # Reject unauthorized or out-of-order requests before reading their body.
    with db() as c:
        existing = own_upload(c, upload_id, user)
        if offset != existing["received"]:
            return JSONResponse({"detail": "Out of sync", "received": existing["received"]}, status_code=409)
        maximum = min(UPLOAD_CHUNK_BYTES, max(0, int(existing["size"]) - offset))

    # Stream the request and enforce the bound even when Content-Length is
    # absent, false, or supplied by an untrusted client.
    if _upload_chunk_semaphore is not None:
        async with _upload_chunk_semaphore:
            data = await _read_bounded_chunk(request, maximum)
    else:
        data = await _read_bounded_chunk(request, maximum)
    if not data and existing["size"] != offset:
        raise HTTPException(400, "Empty upload chunks are not allowed")

    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        u = own_upload(c, upload_id, user)
        if offset != u["received"]:
            return JSONResponse({"detail": "Out of sync", "received": u["received"]}, status_code=409)
        if offset + len(data) > u["size"]:
            raise HTTPException(400, "More data than the declared file size")
        await run_in_threadpool(_write_chunk, TMP_DIR / upload_id, offset, bytes(data))
        c.execute("UPDATE uploads SET received = ? WHERE id = ?", (offset + len(data), upload_id))
    return {"received": offset + len(data)}


@app.post("/api/uploads/{upload_id}/complete")
async def finish_upload(upload_id: str, user: dict = Depends(current_user)):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        u = own_upload(c, upload_id, user)
        if u["received"] != u["size"]:
            raise HTTPException(409, "Upload isn't finished yet")
        g, role = require_member(c, u["group_id"], user)
        if g["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in member_ids(c, u["group_id"]) if peer_id != user["id"]):
            raise HTTPException(403, "This direct conversation is unavailable")
        if not can_post(g, role, user):
            raise HTTPException(403, "You can't share files in this group")
        temp_path = TMP_DIR / upload_id
        if not temp_path.is_file() or temp_path.stat().st_size != int(u["size"]):
            raise HTTPException(409, "The uploaded file is incomplete or its size does not match")
        mime = mimetypes.guess_type(u["name"])[0] or "application/octet-stream"
        c.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?)",
                  (upload_id, u["group_id"], user["id"], u["name"], u["size"], mime, now()))
        os.replace(temp_path, FILES_DIR / upload_id)
        c.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
        message = store_message(c, u["group_id"], user["id"], "", upload_id)
        ids = member_ids(c, u["group_id"])
    await hub.send_to_users(ids, {"type": "message", "message": message})
    return message


@app.delete("/api/uploads/{upload_id}")
def cancel_upload(upload_id: str, user: dict = Depends(current_user)):
    with db() as c:
        own_upload(c, upload_id, user)
        c.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
    (TMP_DIR / upload_id).unlink(missing_ok=True)
    return {"ok": True}



def cleanup_expired_messages() -> None:
    """Permanently remove expired disappearing messages and orphaned attachment blobs."""
    timestamp = now()
    with db() as c:
        expired_files = [r["file_id"] for r in c.execute(
            "SELECT DISTINCT file_id FROM messages WHERE expires_at IS NOT NULL AND expires_at <= ? AND file_id IS NOT NULL",
            (timestamp,)).fetchall()]
        c.execute("DELETE FROM messages WHERE expires_at IS NOT NULL AND expires_at <= ?", (timestamp,))
        for file_id in expired_files:
            still_used = c.execute("SELECT 1 FROM messages WHERE file_id=? LIMIT 1", (file_id,)).fetchone()
            if not still_used:
                c.execute("DELETE FROM files WHERE id=?", (file_id,))
                (FILES_DIR / file_id).unlink(missing_ok=True)

def cleanup_stale_uploads() -> None:
    cutoff = now() - UPLOAD_STALE_SECONDS
    with db() as c:
        stale = [r["id"] for r in c.execute("SELECT id FROM uploads WHERE created_at < ?", (cutoff,)).fetchall()]
        for upload_id in stale:
            (TMP_DIR / upload_id).unlink(missing_ok=True)
        c.execute("DELETE FROM uploads WHERE created_at < ?", (cutoff,))
        active_uploads = {r["id"] for r in c.execute("SELECT id FROM uploads").fetchall()}
        known_files = {r["id"] for r in c.execute("SELECT id FROM files").fetchall()}

    # Also remove old orphan blobs left behind by interrupted operations or
    # cascaded account removal. Never remove a file still represented in DB.
    for directory, known_names in ((TMP_DIR, active_uploads), (FILES_DIR, known_files)):
        for path in directory.iterdir():
            try:
                if path.is_file() and path.name not in known_names and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                continue


@app.get("/api/messages/{message_id}/download")
def download_message(message_id: int, user: dict = Depends(current_user)):
    cleanup_expired_messages()
    with db() as c:
        selected, group, _role = _message_for_member(c, message_id, user)
        rows = c.execute(MESSAGE_SQL + "WHERE m.group_id=? ORDER BY m.id", (group["id"],)).fetchall()
        indexes = {r["id"]: i for i, r in enumerate(rows)}
        index = indexes.get(message_id)
        if index is None:
            raise HTTPException(404, "Message not found")
        selected_row = rows[index]
        image_row = bool(selected_row["file_id"] and selected_row["file_mime"] in INLINE_IMAGE_TYPES)
        grouped = [selected_row] if image_row else []
        if image_row:
            left = index
            right = index
            while left > 0:
                prev, cur = rows[left - 1], rows[left]
                if prev["user_id"] != selected_row["user_id"] or not prev["file_id"] or prev["file_mime"] not in INLINE_IMAGE_TYPES or cur["created_at"] - prev["created_at"] > 120:
                    break
                left -= 1
            while right + 1 < len(rows):
                cur, nxt = rows[right], rows[right + 1]
                if nxt["user_id"] != selected_row["user_id"] or not nxt["file_id"] or nxt["file_mime"] not in INLINE_IMAGE_TYPES or nxt["created_at"] - cur["created_at"] > 120:
                    break
                right += 1
            grouped = rows[left:right + 1]
        if len(grouped) > 1:
            archive_path = TMP_DIR / f"{uuid.uuid4().hex}.zip"
            try:
                with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    used_names = set()
                    for item in grouped:
                        path = FILES_DIR / item["file_id"]
                        if not path.is_file():
                            continue
                        name = item["file_name"] or f"image-{item['id']}"
                        candidate = name
                        suffix = 2
                        while candidate.casefold() in used_names:
                            stem, ext = os.path.splitext(name)
                            candidate = f"{stem} ({suffix}){ext}"
                            suffix += 1
                        used_names.add(candidate.casefold())
                        archive.write(path, arcname=candidate)
            except Exception:
                archive_path.unlink(missing_ok=True)
                raise
            return FileResponse(archive_path, filename=f"xaciona-images-{message_id}.zip",
                                media_type="application/zip",
                                background=BackgroundTask(lambda: archive_path.unlink(missing_ok=True)))
        if not selected["file_id"]:
            raise HTTPException(404, "This message has no downloadable attachment")
        file_row = c.execute("SELECT * FROM files WHERE id=?", (selected["file_id"],)).fetchone()
        if not file_row:
            raise HTTPException(404, "File not found")
        if group["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in member_ids(c, group["id"]) if peer_id != user["id"]):
            raise HTTPException(404, "File not found")
    path = FILES_DIR / file_row["id"]
    if not path.is_file():
        raise HTTPException(404, "File is missing on the server")
    return FileResponse(path, filename=file_row["name"], media_type="application/octet-stream")


@app.get("/api/files/{file_id}")
def download(file_id: str, inline: int = 0, user: dict = Depends(current_user)):
    with db() as c:
        f = c.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        if not f:
            raise HTTPException(404, "File not found")
        group, _role = require_member(c, f["group_id"], user)
        expired = c.execute("SELECT 1 FROM messages WHERE file_id=? AND expires_at IS NOT NULL AND expires_at<=? LIMIT 1",
                            (file_id, now())).fetchone()
        if expired:
            raise HTTPException(404, "File not found")
        if group["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in member_ids(c, f["group_id"]) if peer_id != user["id"]):
            raise HTTPException(404, "File not found")
    path = FILES_DIR / f["id"]
    if not path.exists():
        raise HTTPException(404, "File is missing on the server")
    show_inline = bool(inline) and f["mime"] in INLINE_IMAGE_TYPES
    return FileResponse(
        path, filename=f["name"], media_type=f["mime"] if show_inline else "application/octet-stream",
        content_disposition_type="inline" if show_inline else "attachment",
        headers={"Content-Security-Policy": "sandbox", "Cache-Control": "private, max-age=3600"})


# ---------------------------------------------------------------- web app
@app.get("/healthz", include_in_schema=False)
def healthz():
    """Minimal readiness probe: deliberately exposes no host or database details."""
    return {"status": "ok"}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
