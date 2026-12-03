"""Xaciona server: login, groups with roles, live chat, resumable file sharing."""
from __future__ import annotations

import json
import base64
import binascii
import mimetypes
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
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


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    cleanup_stale_uploads()
    yield


app = FastAPI(title="Xaciona", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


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
            "WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1",
            (hash_token(token), now())).fetchone()
    return dict(row) if row else None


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
            "other_id": other_id, "can_post": can_post(g, role, user), "can_manage": can_manage(g, role, user)}


MESSAGE_SQL = (
    "SELECT m.id, m.group_id, m.user_id, m.body, m.created_at, u.username, u.display_name, u.avatar_mime, u.bio, "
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
            "bio": r["bio"], "body": r["body"], "created_at": r["created_at"], "file": file}


def store_message(c, gid: int, uid: int, body: str, file_id: str | None = None) -> dict:
    cur = c.execute("INSERT INTO messages (group_id, user_id, body, file_id, created_at) VALUES (?,?,?,?,?)",
                    (gid, uid, body, file_id, now()))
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
def get_user_avatar(uid: int, _: dict = Depends(current_user)):
    with db() as c:
        row = c.execute("SELECT avatar_mime, avatar_blob FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone()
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
        if not (ok and row["is_active"]):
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


# ---------------------------------------------------------------- users
@app.get("/api/users")
def list_users(user: dict = Depends(current_user)):
    with db() as c:
        rows = c.execute("SELECT * FROM users ORDER BY display_name COLLATE NOCASE").fetchall()
    out = []
    for r in rows:
        d = public_user(r)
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
        general = c.execute("SELECT id FROM groups WHERE name = 'General'").fetchone()
    await hub.send_to_all({"type": "users_changed"})
    if general:
        await hub.send_to_users([uid], {"type": "groups_changed"})
    return {**public_user(row), "is_active": True}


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
            c.execute("UPDATE users SET is_active = ? WHERE id = ?", (int(body.is_active), uid))
            if not body.is_active:
                c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
        row = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if body.is_active is False or body.password is not None:
        await hub.kick(uid)
    await hub.send_to_all({"type": "users_changed"})
    return {**public_user(row), "is_active": bool(row["is_active"])}


# ---------------------------------------------------------------- groups
@app.get("/api/groups")
def my_groups(user: dict = Depends(current_user)):
    with db() as c:
        rows = c.execute(
            "SELECT g.*, m.role, latest.body AS last_body, latest.created_at AS last_at, "
            "latest.user_id AS last_user_id, latest.file_id AS last_file_id "
            "FROM groups g JOIN members m ON m.group_id = g.id "
            "LEFT JOIN messages latest ON latest.id = ("
            "  SELECT id FROM messages WHERE group_id = g.id ORDER BY id DESC LIMIT 1"
            ") WHERE m.user_id = ? "
            "ORDER BY (g.kind = 'dm'), g.name COLLATE NOCASE", (user["id"],)).fetchall()
        groups = []
        for g in rows:
            item = group_dict(c, g, g["role"], user)
            item["last_message"] = g["last_body"] or ("Shared a file" if g["last_file_id"] else "")
            item["last_at"] = g["last_at"]
            item["last_user_id"] = g["last_user_id"]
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
        g = c.execute("SELECT * FROM groups WHERE name = ?", (name,)).fetchone()
        if not g:
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES (?,?,?,?)",
                            (name, "dm", user["id"], now())).lastrowid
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
        require_member(c, gid, user)
        rows = c.execute(MESSAGE_SQL + "WHERE m.group_id = ? AND m.id < ? ORDER BY m.id DESC LIMIT ?",
                         (gid, before or 2**62, limit)).fetchall()
    return {"messages": [message_dict(r) for r in reversed(rows)], "has_more": len(rows) == limit}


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
        require_member(c, f["group_id"], user)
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
