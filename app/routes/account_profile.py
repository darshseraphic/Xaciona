from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

class ProfilePatch(core.BaseModel):
    username: str | None = None
    display_name: str | None = core.Field(default=None, max_length=20)
    bio: str | None = core.Field(default=None, max_length=30)
    avatar_data: str | None = None

@router.patch("/api/me/profile")
async def update_my_profile(body: ProfilePatch, user: dict = core.Depends(core.current_user)):
    fields = body.model_fields_set
    avatar_mime = avatar_blob = None
    if "avatar_data" in fields and body.avatar_data:
        avatar_mime, avatar_blob = core.parse_profile_avatar(body.avatar_data)
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        current = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        updates = {}
        if body.display_name is not None:
            name = body.display_name.strip()
            if not name:
                raise core.HTTPException(422, "Name is required")
            updates["display_name"] = name
        if body.bio is not None:
            if len(body.bio) > 30:
                raise core.HTTPException(422, "Bio must be 30 characters or fewer")
            updates["bio"] = body.bio.strip()
        if body.username is not None and body.username.strip().casefold() != current["username"].casefold():
            username = core.check_username(body.username)
            if current["username_updated_at"] and core.now() < current["username_updated_at"] + 12 * 86400:
                next_change = current["username_updated_at"] + 12 * 86400
                remaining_days = max(1, (next_change - core.now() + 86399) // 86400)
                raise core.HTTPException(429, f"You can change your username again in {remaining_days} day(s).")
            if c.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE AND id!=?", (username, user["id"])).fetchone():
                raise core.HTTPException(409, "That username is already taken")
            updates["username"] = username
            updates["username_updated_at"] = core.now()
        if avatar_mime is not None and avatar_blob is not None:
            updates["avatar_mime"] = avatar_mime
            updates["avatar_blob"] = avatar_blob
        elif "avatar_data" in fields and body.avatar_data is None:
            # Explicit null leaves the existing picture untouched; an empty string clears it.
            pass
        if updates:
            core.update_allowlisted_row(c, "users", updates, where_column="id", where_value=user["id"])
        row = c.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    await core.hub.send_to_all({"type": "users_changed"})
    await core.hub.broadcast_presence()
    return core.public_user(row)

@router.get("/api/me/settings")
def my_settings(user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        settings = core.ensure_user_settings(c, user["id"])
        exceptions = {field: [r[0] for r in c.execute(
            "SELECT excluded_user_id FROM privacy_exceptions WHERE user_id=? AND setting=? ORDER BY excluded_user_id",
            (user["id"], field)).fetchall()] for field in core.PRIVACY_FIELDS}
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
        blocked_users = [core.public_user_for(c, r, user["id"]) for r in blocked]
        return {"profile": core.public_user(profile), "privacy": privacy, "blocked": blocked_users,
                "username_change_after": (profile["username_updated_at"] + 12 * 86400) if profile["username_updated_at"] else None}

class PrivacyPatch(core.BaseModel):
    show_activity: bool | None = None
    avatar_visibility: str | None = None
    about_visibility: str | None = None
    activity_visibility: str | None = None
    exceptions: dict[str, list[int]] | None = None
    default_disappearing_seconds: int | None = None

@router.patch("/api/me/privacy")
async def update_privacy(body: PrivacyPatch, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.ensure_user_settings(c, user["id"])
        updates = {}
        for field in ("avatar_visibility", "about_visibility", "activity_visibility"):
            value = getattr(body, field)
            if value is not None:
                if value not in core.VISIBILITY_VALUES:
                    raise core.HTTPException(422, "Choose a valid privacy option")
                updates[field] = value
        if body.show_activity is not None:
            updates["show_activity"] = int(body.show_activity)
        if body.default_disappearing_seconds is not None:
            allowed_durations = {0, 86400, 7 * 86400, 90 * 86400}
            if body.default_disappearing_seconds not in allowed_durations:
                raise core.HTTPException(422, "Choose Off, 24 hours, 7 days or 90 days")
            updates["default_disappearing_seconds"] = body.default_disappearing_seconds
        if updates:
            core.update_allowlisted_row(
                c, "user_settings", updates, where_column="user_id", where_value=user["id"]
            )
        if body.exceptions is not None:
            for field, ids in body.exceptions.items():
                if field not in core.PRIVACY_FIELDS:
                    raise core.HTTPException(422, "Invalid privacy exception category")
                clean_ids = sorted(set(int(uid) for uid in ids if int(uid) != user["id"]))
                for uid in clean_ids:
                    if not c.execute("SELECT 1 FROM users WHERE id=? AND is_active=1", (uid,)).fetchone():
                        raise core.HTTPException(422, "One of the selected contacts is unavailable")
                c.execute("DELETE FROM privacy_exceptions WHERE user_id=? AND setting=?", (user["id"], field))
                c.executemany("INSERT INTO privacy_exceptions (user_id,setting,excluded_user_id) VALUES (?,?,?)",
                              [(user["id"], field, uid) for uid in clean_ids])
        settings = core.ensure_user_settings(c, user["id"])
        result = {"show_activity": bool(settings["show_activity"]),
                  "avatar_visibility": settings["avatar_visibility"],
                  "about_visibility": settings["about_visibility"],
                  "activity_visibility": settings["activity_visibility"],
                  "default_disappearing_seconds": settings["default_disappearing_seconds"]}
    await core.hub.broadcast_presence()
    await core.hub.send_to_all({"type": "users_changed"})
    return {"privacy": result}

class BlockIn(core.BaseModel):
    user_id: int

@router.get("/api/me/blocked")
def list_blocked(user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        rows = c.execute(
            "SELECT u.* FROM blocked_users b JOIN users u ON u.id=b.blocked_id "
            "WHERE b.blocker_id=? ORDER BY b.created_at DESC", (user["id"],)).fetchall()
        return [core.public_user_for(c, r, user["id"]) for r in rows]

@router.post("/api/me/blocked")
async def block_contact(body: BlockIn, user: dict = core.Depends(core.current_user)):
    if body.user_id == user["id"]:
        raise core.HTTPException(400, "You cannot block yourself")
    with core.db() as c:
        if not c.execute("SELECT 1 FROM users WHERE id=? AND is_active=1", (body.user_id,)).fetchone():
            raise core.HTTPException(404, "User not found")
        c.execute("INSERT OR IGNORE INTO blocked_users (blocker_id,blocked_id,created_at) VALUES (?,?,?)",
                  (user["id"], body.user_id, core.now()))
    await core.hub.broadcast_presence()
    await core.hub.send_to_all({"type": "users_changed"})
    return {"ok": True}

@router.delete("/api/me/blocked/{uid}")
async def unblock_contact(uid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        c.execute("DELETE FROM blocked_users WHERE blocker_id=? AND blocked_id=?", (user["id"], uid))
    await core.hub.broadcast_presence()
    await core.hub.send_to_all({"type": "users_changed"})
    return {"ok": True}
