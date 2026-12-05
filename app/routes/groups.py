from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

@router.get("/api/groups")
def my_groups(user: dict = core.Depends(core.current_user)):
    with core.db() as c:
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
            "ORDER BY (g.kind = 'dm'), g.name COLLATE NOCASE", (core.now(), user["id"])).fetchall()
        groups = []
        for g in rows:
            if g["kind"] == "dm":
                peer = c.execute("SELECT user_id FROM members WHERE group_id=? AND user_id!=?", (g["id"], user["id"])).fetchone()
                if peer and core.is_blocked_between(c, user["id"], peer["user_id"]):
                    continue
            item = core.group_dict(c, g, g["role"], user)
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

@router.get("/api/admin/groups")
def all_groups(admin: dict = core.Depends(core.admin_user)):
    with core.db() as c:
        rows = c.execute(
            "SELECT g.*, (SELECT COUNT(*) FROM members WHERE group_id = g.id) AS n "
            "FROM groups g WHERE kind != 'dm' ORDER BY name COLLATE NOCASE").fetchall()
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "members": r["n"]} for r in rows]

class GroupIn(core.BaseModel):
    name: str = core.Field(min_length=1, max_length=60)
    kind: str = "chat"
    members: list[str] = []

@router.post("/api/groups")
async def create_group(body: GroupIn, request: core.Request, admin: dict = core.Depends(core.admin_user)):
    core._require_step_up(request, admin, "admin.group.create")
    if body.kind not in ("chat", "announcement"):
        raise core.HTTPException(422, "Kind must be chat or announcement")
    name = body.name.strip()
    with core.db() as c:
        try:
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES (?,?,?,?)",
                            (name, body.kind, admin["id"], core.now())).lastrowid
        except core.sqlite3.IntegrityError:
            raise core.HTTPException(409, "A group with that name already exists")
        c.execute("INSERT INTO members VALUES (?,?,?)", (gid, admin["id"], "admin"))
        for uname in body.members:
            u = c.execute("SELECT id FROM users WHERE username = ? AND is_active = 1", (uname.strip(),)).fetchone()
            if u:
                c.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (gid, u["id"], "member"))
        g = core.get_group(c, gid)
        ids = core.member_ids(c, gid)
        result = core.group_dict(c, g, "admin", admin)
        core._audit_security_event(c, request, event_type="admin_group_created", result="success",
                              actor_user_id=int(admin["id"]), action_scope="admin.group.create",
                              metadata={"group_id": int(gid), "kind": body.kind})
    await core.hub.send_to_users(ids, {"type": "groups_changed"})
    return result

@router.delete("/api/groups/{gid}")
async def delete_group(gid: int, request: core.Request, admin: dict = core.Depends(core.admin_user)):
    core._require_step_up(request, admin, f"admin.group.delete:{gid}")
    with core.db() as c:
        g = core.get_group(c, gid)
        if g["name"] == "General" and g["kind"] == "chat":
            raise core.HTTPException(400, "The General channel can't be deleted")
        ids = core.member_ids(c, gid)
        files = [r["id"] for r in c.execute("SELECT id FROM files WHERE group_id = ?", (gid,))]
        group_name = g["name"]
        c.execute("DELETE FROM groups WHERE id = ?", (gid,))
        core._audit_security_event(c, request, event_type="admin_group_deleted", result="success",
                              actor_user_id=int(admin["id"]), action_scope=f"admin.group.delete:{gid}",
                              metadata={"group_id": int(gid), "group_name": group_name})
    for fid in files:
        (core.FILES_DIR / fid).unlink(missing_ok=True)
    await core.hub.send_to_users(ids, {"type": "groups_changed"})
    return {"ok": True}

class DMIn(core.BaseModel):
    user_id: int

@router.post("/api/dm")
async def open_dm(body: DMIn, user: dict = core.Depends(core.current_user)):
    if body.user_id == user["id"]:
        raise core.HTTPException(400, "Pick someone else")
    a, b = sorted((user["id"], body.user_id))
    name = f"dm:{a}:{b}"
    created = False
    with core.db() as c:
        other = c.execute("SELECT id FROM users WHERE id = ? AND is_active = 1", (body.user_id,)).fetchone()
        if not other:
            raise core.HTTPException(404, "User not found")
        if core.is_blocked_between(c, user["id"], body.user_id):
            raise core.HTTPException(403, "This direct conversation is unavailable")
        g = c.execute("SELECT * FROM groups WHERE name = ?", (name,)).fetchone()
        if not g:
            prefs = core.ensure_user_settings(c, user["id"])
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES (?,?,?,?)",
                            (name, "dm", user["id"], core.now())).lastrowid
            c.execute("UPDATE groups SET disappearing_seconds=? WHERE id=?",
                      (prefs["default_disappearing_seconds"], gid))
            c.execute("INSERT INTO members VALUES (?,?,'member')", (gid, a))
            c.execute("INSERT INTO members VALUES (?,?,'member')", (gid, b))
            g = core.get_group(c, gid)
            created = True
        result = core.group_dict(c, g, "member", user)
    if created:
        await core.hub.send_to_users([body.user_id], {"type": "groups_changed"})
    return result

@router.get("/api/groups/{gid}/members")
def group_members(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        rows = c.execute(
            "SELECT u.id, u.username, u.display_name, m.role FROM members m JOIN users u ON u.id = m.user_id "
            "WHERE m.group_id = ? AND u.is_active = 1 ORDER BY u.display_name COLLATE NOCASE", (gid,)).fetchall()
    return [dict(r) for r in rows]

class MemberIn(core.BaseModel):
    role: str = "member"

@router.put("/api/groups/{gid}/members/{uid}")
async def set_member(gid: int, uid: int, body: MemberIn, user: dict = core.Depends(core.current_user)):
    if body.role not in core.ROLES:
        raise core.HTTPException(422, "Role must be admin, member or readonly")
    with core.db() as c:
        g = core.get_group(c, gid)
        if not core.can_manage(g, core.role_of(c, gid, user["id"]), user):
            raise core.HTTPException(403, "Only group admins can change members")
        if not c.execute("SELECT 1 FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone():
            raise core.HTTPException(404, "User not found")
        c.execute("INSERT OR REPLACE INTO members VALUES (?,?,?)", (gid, uid, body.role))
        ids = core.member_ids(c, gid)
    await core.hub.send_to_users(ids, {"type": "members_changed", "group_id": gid})
    await core.hub.send_to_users([uid], {"type": "groups_changed"})
    return {"ok": True}

@router.delete("/api/groups/{gid}/members/{uid}")
async def remove_member(gid: int, uid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        g = core.get_group(c, gid)
        role = core.role_of(c, gid, user["id"])
        if g["kind"] == "dm" or not (core.can_manage(g, role, user) or (uid == user["id"] and role)):
            raise core.HTTPException(403, "You can't remove this member")
        ids = core.member_ids(c, gid)
        c.execute("DELETE FROM members WHERE group_id = ? AND user_id = ?", (gid, uid))
    await core.hub.send_to_users(ids, {"type": "members_changed", "group_id": gid})
    await core.hub.send_to_users([uid], {"type": "groups_changed"})
    return {"ok": True}
