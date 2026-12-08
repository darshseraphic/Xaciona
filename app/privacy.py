from __future__ import annotations

from .database.contracts import DatabaseConnection, DatabaseRow
from . import main as core

def public_user(u) -> dict:
    keys = set(u.keys()) if hasattr(u, "keys") else set(u)
    avatar_url = f"/api/users/{u['id']}/avatar" if "avatar_mime" in keys and u["avatar_mime"] else None
    bio = u["bio"] if "bio" in keys else ""
    totp_ready = bool(u["totp_enabled"] and u["totp_secret_enc"]) if {"totp_enabled", "totp_secret_enc"}.issubset(keys) else False
    return {"id": u["id"], "username": u["username"], "display_name": u["display_name"],
            "bio": bio, "avatar_url": avatar_url, "is_admin": bool(u["is_admin"]),
            "two_factor_enabled": totp_ready}

VISIBILITY_VALUES = {"everyone", "contacts", "except", "nobody"}

PRIVACY_FIELDS = {
    "avatar_visibility": "avatar_visibility",
    "about_visibility": "about_visibility",
    "activity_visibility": "activity_visibility",
}

def ensure_user_settings(c: DatabaseConnection, user_id: int) -> DatabaseRow:
    c.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
    return c.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()

def is_contact(c: DatabaseConnection, owner_id: int, viewer_id: int) -> bool:
    if owner_id == viewer_id:
        return True
    return bool(c.execute(
        "SELECT 1 FROM groups g JOIN members a ON a.group_id=g.id JOIN members b ON b.group_id=g.id "
        "WHERE g.kind='dm' AND a.user_id=? AND b.user_id=? LIMIT 1",
        (owner_id, viewer_id)).fetchone())

def can_view_user_field(c: DatabaseConnection, owner_id: int, viewer_id: int, field: str) -> bool:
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

def public_user_for(c: DatabaseConnection, row, viewer_id: int) -> dict:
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
    with core.db() as c:
        viewer_settings = ensure_user_settings(c, viewer_id)
        if not viewer_settings["show_activity"]:
            return []
        visible = []
        for target_id in online_ids:
            target_settings = ensure_user_settings(c, target_id)
            if target_settings["show_activity"] and can_view_user_field(c, target_id, viewer_id, "activity_visibility"):
                visible.append(target_id)
        return visible

def is_blocked_between(c: DatabaseConnection, user_a: int, user_b: int) -> bool:
    return bool(c.execute(
        "SELECT 1 FROM blocked_users WHERE (blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?) LIMIT 1",
        (user_a, user_b, user_b, user_a)).fetchone())
