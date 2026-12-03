"""Xaciona server: login, groups with roles, live chat, resumable file sharing."""
from __future__ import annotations

import json
import base64
import binascii
import calendar
import mimetypes
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import (CHUNK_SIZE, FILES_DIR, MAX_FILE_BYTES, MAX_MESSAGE_CHARS,
                     MIN_PASSWORD_CHARS, SESSION_SECONDS, TMP_DIR)
from .db import db, init_db
from .hub import Hub
from .security import hash_password, hash_token, new_token, verify_password

STATIC_DIR = Path(__file__).parent / "static"
COOKIE = "oc_session"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ROLES = {"admin", "member", "readonly"}
hub = Hub()


def now() -> int:
    return int(time.time())


def add_calendar_months(timestamp: int, months: int) -> int:
    current = datetime.fromtimestamp(timestamp, timezone.utc)
    month_index = current.month - 1 + months
    year = current.year + month_index // 12
    month = month_index % 12 + 1
    day = min(current.day, calendar.monthrange(year, month)[1])
    return int(current.replace(year=year, month=month, day=day).timestamp())


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    cleanup_stale_uploads()
    yield


app = FastAPI(title="XACIONA", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# ---------------------------------------------------------------- security middleware
@app.middleware("http")
async def security(request: Request, call_next):
    # Block cross-site writes: a page on another origin must not be able to act as the user.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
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
def user_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    with db() as c:
        row = c.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ?",
            (hash_token(token), now())).fetchone()
        if row and not row["is_active"] and row["deactivated_until"] and row["deactivated_until"] <= now():
            c.execute("UPDATE users SET is_active=1, deactivated_until=NULL WHERE id=?", (row["id"],))
            row = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
    return dict(row) if row and row["is_active"] else None


def current_user(request: Request) -> dict:
    user = user_from_token(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "Sign in to continue")
    return user


def admin_user(user: dict = Depends(current_user)) -> dict:
    if not user["is_admin"]:
        raise HTTPException(403, "Only admins can do this")
    return user


def public_user(u) -> dict:
    keys = set(u.keys()) if hasattr(u, "keys") else set(u)
    avatar_url = f"/api/users/{u['id']}/avatar" if "avatar_mime" in keys and u["avatar_mime"] else None
    bio = u["bio"] if "bio" in keys else ""
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"],
            "bio": bio, "avatar_url": avatar_url, "is_admin": bool(u["is_admin"])}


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


_fails: dict[tuple[str, str], list[float]] = {}   # (ip, username) -> [count, locked_until]


def _check_lock(key) -> None:
    entry = _fails.get(key)
    if entry and entry[1] > time.time():
        raise HTTPException(429, f"Too many attempts. Try again in {int(entry[1] - time.time()) + 1} seconds.")


def _register_fail(key) -> None:
    entry = _fails.setdefault(key, [0, 0.0])
    entry[0] += 1
    if entry[0] >= 5:
        entry[0], entry[1] = 0, time.time() + 60


def _start_session(c: sqlite3.Connection, user_id: int, request: Request, response: Response) -> None:
    token = new_token()
    c.execute("INSERT INTO sessions VALUES (?,?,?,?)",
              (hash_token(token), user_id, now(), now() + SESSION_SECONDS))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")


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
    "SELECT m.id, m.group_id, m.user_id, m.body, m.created_at, m.expires_at, u.username, u.display_name, u.avatar_mime, u.bio, "
    "f.id AS file_id, f.name AS file_name, f.size AS file_size, f.mime AS file_mime "
    "FROM messages m JOIN users u ON u.id = m.user_id LEFT JOIN files f ON f.id = m.file_id ")


def message_dict(r) -> dict:
    file = None
    if r["file_id"]:
        file = {"id": r["file_id"], "name": r["file_name"], "size": r["file_size"],
                "image": r["file_mime"] in INLINE_IMAGE_TYPES}
    return {"id": r["id"], "group_id": r["group_id"], "user_id": r["user_id"],
            "username": r["username"], "display_name": r["display_name"],
            "avatar_url": f"/api/users/{r['user_id']}/avatar" if r["avatar_mime"] else None,
            "bio": r["bio"], "body": r["body"], "created_at": r["created_at"],
            "expires_at": r["expires_at"], "file": file}


def viewer_message_dict(r, viewer_id: int) -> dict:
    data = message_dict(r)
    with db() as c:
        if not can_view_user_field(c, r["user_id"], viewer_id, "avatar_visibility"):
            data["avatar_url"] = None
        if not can_view_user_field(c, r["user_id"], viewer_id, "about_visibility"):
            data["bio"] = ""
    return data


def store_message(c, gid: int, uid: int, body: str, file_id: str | None = None) -> dict:
    created = now()
    group = c.execute("SELECT kind, disappearing_seconds FROM groups WHERE id=?", (gid,)).fetchone()
    duration = group["disappearing_seconds"] if group and group["kind"] == "dm" else 0
    expires = created + duration if duration else None
    cur = c.execute("INSERT INTO messages (group_id, user_id, body, file_id, created_at, expires_at) VALUES (?,?,?,?,?,?)",
                    (gid, uid, body, file_id, created, expires))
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
def signup(body: SignupIn, request: Request, response: Response):
    """Public registration creates a standard member account with its profile, never an admin."""
    if body.password != body.confirm_password:
        raise HTTPException(422, "Passwords do not match")
    display_name = body.display_name.strip()
    bio = body.bio.strip()
    if not display_name:
        raise HTTPException(422, "Name is required")
    if len(display_name) > 20:
        raise HTTPException(422, "Name must be 20 characters or fewer")
    if len(bio) > 30:
        raise HTTPException(422, "Bio must be 30 characters or fewer")
    avatar_mime, avatar_blob = parse_profile_avatar(body.avatar_data)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            raise HTTPException(503, "The server administrator must finish first-time setup before sign-up")
        uid = create_user(c, body.username, body.password, display_name, is_admin=False)
        c.execute("UPDATE users SET bio = ?, avatar_mime = ?, avatar_blob = ? WHERE id = ?",
                  (bio, avatar_mime, avatar_blob, uid))
        row = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        _start_session(c, uid, request, response)
    return public_user(row)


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
    key = (request.client.host if request.client else "?", body.username.strip().lower())
    _check_lock(key)
    with db() as c:
        row = c.execute("SELECT * FROM users WHERE username = ?", (body.username.strip(),)).fetchone()
        ok = verify_password(row["password_hash"] if row else None, body.password)
        if ok and row and not row["is_active"] and row["deactivated_until"] and row["deactivated_until"] <= now():
            c.execute("UPDATE users SET is_active=1, deactivated_until=NULL WHERE id=?", (row["id"],))
            row = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        if ok and row and not row["is_active"] and row["deactivated_until"]:
            raise HTTPException(403, f"Your account is deactivated until {datetime.fromtimestamp(row['deactivated_until'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
        if not (ok and row and row["is_active"]):
            _register_fail(key)
            raise HTTPException(401, "Wrong username or password")
        _fails.pop(key, None)
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
        _start_session(c, row["id"], request, response)
    return public_user(row)


@app.post("/api/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        with db() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return public_user(user)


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
def change_password(body: PasswordIn, request: Request, user: dict = Depends(current_user)):
    if not verify_password(user["password_hash"], body.old_password):
        raise HTTPException(403, "Current password is wrong")
    check_password(body.new_password)
    keep = hash_token(request.cookies[COOKIE])
    with db() as c:
        c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(body.new_password), user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user["id"], keep))
    return {"ok": True}


class DeleteAccountIn(BaseModel):
    password: str
    confirmation: str


@app.post("/api/me/delete")
async def delete_my_account(body: DeleteAccountIn, response: Response,
                            request: Request, user: dict = Depends(current_user)):
    if body.confirmation != "DELETE":
        raise HTTPException(422, 'Type "DELETE" to confirm account deletion')
    if not verify_password(user["password_hash"], body.password):
        raise HTTPException(403, "Your password is incorrect")
    with db() as c:
        if user["is_admin"] and c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1").fetchone()[0] <= 1:
            raise HTTPException(409, "Add another administrator before deleting the only admin account")
        # Preserve historical messages and file ownership references, but remove
        # credentials and personal profile data so this account can no longer be used.
        tombstone_username = f"deleted_{user['id']}_{uuid.uuid4().hex[:10]}"
        c.execute("UPDATE users SET username=?, display_name='Deleted User', bio='', avatar_mime=NULL, "
                  "avatar_blob=NULL, password_hash=?, is_admin=0, is_active=0, deactivated_until=NULL "
                  "WHERE id=?", (tombstone_username, hash_password(uuid.uuid4().hex), user["id"]))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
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
async def deactivate_my_account(body: DeactivateAccountIn, response: Response,
                                user: dict = Depends(current_user)):
    if not verify_password(user["password_hash"], body.password):
        raise HTTPException(403, "Your password is incorrect")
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
    response.delete_cookie(COOKIE, path="/")
    await hub.kick(user["id"])
    await hub.send_to_all({"type": "users_changed"})
    await hub.broadcast_presence()
    return {"ok": True, "deactivated_until": until}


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
        if body.display_name is not None and body.display_name.strip():
            c.execute("UPDATE users SET display_name = ? WHERE id = ?", (body.display_name.strip()[:60], uid))
        if body.is_admin is not None:
            c.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(body.is_admin), uid))
        if body.is_active is not None:
            c.execute("UPDATE users SET is_active = ?, deactivated_until=NULL WHERE id = ?", (int(body.is_active), uid))
            if not body.is_active:
                c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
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
            "latest.user_id AS last_user_id, latest.file_id AS last_file_id, latest.expires_at AS last_expires_at "
            "FROM groups g JOIN members m ON m.group_id = g.id "
            "LEFT JOIN messages latest ON latest.id = ("
            "  SELECT id FROM messages WHERE group_id = g.id AND (expires_at IS NULL OR expires_at > ?) ORDER BY id DESC LIMIT 1"
            ") WHERE m.user_id = ? "
            "ORDER BY (g.kind = 'dm'), g.name COLLATE NOCASE", (now(), user["id"])).fetchall()
        groups = []
        for g in rows:
            if g["kind"] == "dm":
                peer = c.execute("SELECT user_id FROM members WHERE group_id=? AND user_id!=?", (g["id"], user["id"])).fetchone()
                if peer and is_blocked_between(c, user["id"], peer["user_id"]):
                    continue
            item = group_dict(c, g, g["role"], user)
            item["last_message"] = g["last_body"] or ("Shared a file" if g["last_file_id"] else "")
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
    with db() as c:
        group, _role = require_member(c, gid, user)
        if group["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in member_ids(c, gid) if peer_id != user["id"]):
            raise HTTPException(404, "Conversation not found")
        rows = c.execute(MESSAGE_SQL + "WHERE m.group_id = ? AND m.id < ? AND (m.expires_at IS NULL OR m.expires_at > ?) ORDER BY m.id DESC LIMIT ?",
                         (gid, before or 2**62, now(), limit)).fetchall()
    return {"messages": [viewer_message_dict(r, user["id"]) for r in reversed(rows)], "has_more": len(rows) == limit}


# ---------------------------------------------------------------- live socket
@app.websocket("/ws")
async def socket(ws: WebSocket):
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        await ws.close(code=1008)
        return
    token = ws.cookies.get(COOKIE)
    user = user_from_token(token)
    if not user:
        await ws.close(code=1008)
        return
    await ws.accept()
    await hub.add(user["id"], ws)
    try:
        while True:
            raw = await ws.receive_text()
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
            error = None
            ids: list[int] = []
            stored = None
            with db() as c:
                fresh = user_from_token(token)         # session may have been revoked
                if not fresh:
                    await ws.close(code=1008)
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
                else:
                    stored = store_message(c, gid, fresh["id"], body)
                    ids = member_ids(c, gid)
            if error:
                await ws.send_json({"type": "error", "group_id": gid, "message": error})
            else:
                # Bio and image access are resolved separately for each viewer via their profile directory
                # and the authenticated avatar endpoint, so a broadcast never leaks private About data.
                stored["bio"] = ""
                await hub.send_to_users(ids, {"type": "message", "message": stored})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await hub.remove(user["id"], ws)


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
def start_upload(body: UploadIn, user: dict = Depends(current_user)):
    if body.size > MAX_FILE_BYTES:
        raise HTTPException(413, f"Files are limited to {MAX_FILE_BYTES // 1024**3} GB")
    with db() as c:
        g, role = require_member(c, body.group_id, user)
        if g["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in member_ids(c, body.group_id) if peer_id != user["id"]):
            raise HTTPException(403, "This direct conversation is unavailable")
        if not can_post(g, role, user):
            raise HTTPException(403, "You can't share files in this group")
        free = shutil.disk_usage(TMP_DIR).free
        if body.size > free - 256 * 1024**2:
            raise HTTPException(507, "The server doesn't have enough free disk space for this file")
        uid = uuid.uuid4().hex
        (TMP_DIR / uid).touch()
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


@app.put("/api/uploads/{upload_id}")
async def upload_chunk(upload_id: str, offset: int, request: Request, user: dict = Depends(current_user)):
    length = int(request.headers.get("content-length") or 0)
    if length > CHUNK_SIZE * 2:
        raise HTTPException(413, "Chunk too large")
    data = await request.body()
    with db() as c:
        u = own_upload(c, upload_id, user)
        if offset != u["received"]:
            return JSONResponse({"detail": "Out of sync", "received": u["received"]}, status_code=409)
        if offset + len(data) > u["size"]:
            raise HTTPException(400, "More data than the declared file size")
        await run_in_threadpool(_write_chunk, TMP_DIR / upload_id, offset, data)
        c.execute("UPDATE uploads SET received = ? WHERE id = ?", (offset + len(data), upload_id))
    return {"received": offset + len(data)}


@app.post("/api/uploads/{upload_id}/complete")
async def finish_upload(upload_id: str, user: dict = Depends(current_user)):
    with db() as c:
        u = own_upload(c, upload_id, user)
        if u["received"] != u["size"]:
            raise HTTPException(409, "Upload isn't finished yet")
        g, role = require_member(c, u["group_id"], user)
        if g["kind"] == "dm" and any(is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in member_ids(c, u["group_id"]) if peer_id != user["id"]):
            raise HTTPException(403, "This direct conversation is unavailable")
        if not can_post(g, role, user):
            raise HTTPException(403, "You can't share files in this group")
        mime = mimetypes.guess_type(u["name"])[0] or "application/octet-stream"
        os.replace(TMP_DIR / upload_id, FILES_DIR / upload_id)
        c.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?)",
                  (upload_id, u["group_id"], user["id"], u["name"], u["size"], mime, now()))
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


def cleanup_stale_uploads() -> None:
    cutoff = now() - 7 * 24 * 3600
    with db() as c:
        for r in c.execute("SELECT id FROM uploads WHERE created_at < ?", (cutoff,)).fetchall():
            (TMP_DIR / r["id"]).unlink(missing_ok=True)
        c.execute("DELETE FROM uploads WHERE created_at < ?", (cutoff,))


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
@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
