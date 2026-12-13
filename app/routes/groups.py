from __future__ import annotations

from ..database.errors import is_database_integrity_error

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

def _ensure_conversation_state(c, gid: int, uid: int):
    c.execute(
        "INSERT OR IGNORE INTO conversation_user_state "
        "(user_id,group_id,last_read_message_id,updated_at) "
        "VALUES (?,?,COALESCE((SELECT MAX(id) FROM messages WHERE group_id=?),0),?)",
        (uid, gid, gid, core.now()),
    )


@router.get("/api/groups")
def my_groups(archived: bool = False, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        # Lazily initialize preferences for memberships added after an older
        # database was migrated. Existing chats are considered read on first use.
        c.execute(
            "INSERT OR IGNORE INTO conversation_user_state "
            "(user_id,group_id,last_read_message_id,updated_at) "
            "SELECT m.user_id,m.group_id,COALESCE((SELECT MAX(msg.id) FROM messages msg WHERE msg.group_id=m.group_id),0),? "
            "FROM members m WHERE m.user_id=?",
            (core.now(), user["id"]),
        )
        rows = c.execute(
            "SELECT g.*, m.role, "
            "latest.body AS last_body, latest.created_at AS last_at, "
            "latest.user_id AS last_user_id, latest.file_id AS last_file_id, latest.expires_at AS last_expires_at, "
            "latest.moderation_label AS last_moderation_label, "
            "latest.message_deleted_at AS last_message_deleted_at, "
            "latest.message_deleted_by_user_id AS last_message_deleted_by_user_id, "
            "latest.message_deleted_by_username AS last_message_deleted_by_username, "
            "COALESCE(cs.archived_at,0) AS archived_at, cs.pinned_at, COALESCE(cs.favorite,0) AS is_favorite, "
            "COALESCE(cs.manual_unread,0) AS manual_unread, "
            "(SELECT COUNT(*) FROM messages unread_msg WHERE unread_msg.group_id=g.id "
            " AND unread_msg.id>COALESCE(cs.last_read_message_id,0) AND unread_msg.user_id<>? "
            " AND (unread_msg.expires_at IS NULL OR unread_msg.expires_at>?) "
            " AND NOT EXISTS (SELECT 1 FROM message_user_hidden mud WHERE mud.message_id=unread_msg.id AND mud.user_id=?)) AS calculated_unread "
            "FROM groups g JOIN members m ON m.group_id = g.id "
            "LEFT JOIN conversation_user_state cs ON cs.group_id=g.id AND cs.user_id=m.user_id "
            "LEFT JOIN messages latest ON latest.id = ("
            "  SELECT msg.id FROM messages msg WHERE msg.group_id = g.id "
            "    AND (msg.expires_at IS NULL OR msg.expires_at > ?) "
            "    AND NOT EXISTS (SELECT 1 FROM message_user_hidden mud WHERE mud.message_id=msg.id AND mud.user_id=?) "
            "  ORDER BY msg.id DESC LIMIT 1"
            ") WHERE m.user_id = ? AND COALESCE(cs.hidden_at,0)=0 "
            "AND ((?=1 AND cs.archived_at IS NOT NULL AND cs.archived_at > 0) OR (?=0 AND (cs.archived_at IS NULL OR cs.archived_at <= 0))) "
            "ORDER BY (cs.pinned_at IS NOT NULL) DESC, cs.pinned_at ASC, (g.kind = 'dm'), g.name COLLATE NOCASE",
            (user["id"], core.now(), user["id"], core.now(), user["id"], user["id"], int(archived), int(archived)),
        ).fetchall()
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
            item["archived"] = bool(g["archived_at"])
            item["pinned_at"] = g["pinned_at"]
            item["is_favorite"] = bool(g["is_favorite"])
            item["unread_count"] = max(int(g["calculated_unread"] or 0), 1 if g["manual_unread"] else 0)
            groups.append(item)
        return groups


@router.post("/api/groups/{gid}/archive")
async def archive_conversation(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        c.execute("UPDATE conversation_user_state SET archived_at=?,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), core.now(), user["id"], gid))
        core._audit_security_event(c, None, event_type="conversation_archived", result="success",
                                  actor_user_id=int(user["id"]), action_scope="conversation.archive",
                                  metadata={"group_id": int(gid)})
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.delete("/api/groups/{gid}/archive")
async def unarchive_conversation(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        c.execute("UPDATE conversation_user_state SET archived_at=NULL,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), user["id"], gid))
        core._audit_security_event(c, None, event_type="conversation_unarchived", result="success",
                                  actor_user_id=int(user["id"]), action_scope="conversation.unarchive",
                                  metadata={"group_id": int(gid)})
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.post("/api/groups/{gid}/pin")
async def pin_conversation(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        # Serialize the four-pin limit across browser tabs/devices. Without an
        # immediate write lock, two concurrent pin requests could both observe
        # three existing pins and exceed the per-user cap.
        c.execute("BEGIN IMMEDIATE")
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        existing = c.execute("SELECT pinned_at FROM conversation_user_state WHERE user_id=? AND group_id=?",
                             (user["id"], gid)).fetchone()
        if existing and existing["pinned_at"] is None:
            count = c.execute("SELECT COUNT(*) FROM conversation_user_state WHERE user_id=? AND pinned_at IS NOT NULL",
                              (user["id"],)).fetchone()[0]
            if count >= 4:
                raise core.HTTPException(409, "You can pin up to four chats. Unpin another chat first.")
            c.execute("UPDATE conversation_user_state SET pinned_at=?,updated_at=? WHERE user_id=? AND group_id=?",
                      (core.now(), core.now(), user["id"], gid))
        core._audit_security_event(c, None, event_type="conversation_pinned", result="success",
                                  actor_user_id=int(user["id"]), action_scope="conversation.pin",
                                  metadata={"group_id": int(gid)})
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.delete("/api/groups/{gid}/pin")
async def unpin_conversation(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        c.execute("UPDATE conversation_user_state SET pinned_at=NULL,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), user["id"], gid))
        core._audit_security_event(c, None, event_type="conversation_unpinned", result="success",
                                  actor_user_id=int(user["id"]), action_scope="conversation.unpin",
                                  metadata={"group_id": int(gid)})
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.post("/api/groups/{gid}/favorite")
async def favorite_conversation(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        c.execute("UPDATE conversation_user_state SET favorite=1,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), user["id"], gid))
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.delete("/api/groups/{gid}/favorite")
async def unfavorite_conversation(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        c.execute("UPDATE conversation_user_state SET favorite=0,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), user["id"], gid))
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.post("/api/groups/{gid}/unread")
async def mark_conversation_unread(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        c.execute("UPDATE conversation_user_state SET manual_unread=1,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), user["id"], gid))
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.post("/api/groups/{gid}/read")
async def mark_conversation_read(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        latest = c.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE group_id=?", (gid,)).fetchone()[0]
        c.execute("UPDATE conversation_user_state SET manual_unread=0,last_read_message_id=?,updated_at=? WHERE user_id=? AND group_id=?",
                  (latest, core.now(), user["id"], gid))
    return {"ok": True}


@router.post("/api/groups/{gid}/clear")
async def clear_conversation(gid: int, request: core.Request, user: dict = core.Depends(core.current_user)):
    files_to_remove: list[str] = []
    # Determine whether the caller is a group/global administrator before
    # consuming a one-use step-up grant on a separate database connection.
    with core.db() as c:
        _group, initial_role = core.require_member(c, gid, user)
        initially_privileged = bool(user.get("is_admin") or initial_role == "admin")
    if initially_privileged:
        core._require_step_up(request, user, f"admin.group.clear:{gid}")
    with core.db() as c:
        group, role = core.require_member(c, gid, user)
        clear_for_everyone = bool(user.get("is_admin") or role == "admin")
        if clear_for_everyone and not initially_privileged:
            raise core.HTTPException(409, "Group permissions changed. Retry the clear action and verify your identity.")
        if clear_for_everyone:
            files_to_remove = [row["id"] for row in c.execute("SELECT id FROM files WHERE group_id=?", (gid,))]
            c.execute("DELETE FROM messages WHERE group_id=?", (gid,))
            c.execute("DELETE FROM files WHERE group_id=?", (gid,))
            c.execute("UPDATE conversation_user_state SET last_read_message_id=0,manual_unread=0,updated_at=? WHERE group_id=?",
                      (core.now(), gid))
            event_type, scope = "admin_conversation_cleared_for_all", f"admin.group.clear:{gid}"
            recipients = core.member_ids(c, gid)
            result_scope = "everyone"
        else:
            c.execute("INSERT OR IGNORE INTO message_user_hidden(message_id,user_id,hidden_at) "
                      "SELECT id,?,? FROM messages WHERE group_id=?", (user["id"], core.now(), gid))
            _ensure_conversation_state(c, gid, user["id"])
            c.execute("UPDATE conversation_user_state SET manual_unread=0,last_read_message_id=COALESCE((SELECT MAX(id) FROM messages WHERE group_id=?),0),updated_at=? "
                      "WHERE user_id=? AND group_id=?", (gid, core.now(), user["id"], gid))
            event_type, scope = "conversation_cleared_for_user", "conversation.clear"
            recipients = [user["id"]]
            result_scope = "self"
        core._audit_security_event(c, request, event_type=event_type, result="success",
                                  actor_user_id=int(user["id"]), action_scope=scope,
                                  metadata={"group_id": int(gid), "scope": result_scope},
                                  severity="high" if result_scope == "everyone" else "low")
    for file_id in files_to_remove:
        (core.FILES_DIR / file_id).unlink(missing_ok=True)
    await core.hub.send_to_users(recipients, {"type": "message_refresh", "group_id": gid})
    await core.hub.send_to_users(recipients, {"type": "groups_changed"})
    return {"ok": True, "scope": result_scope}


@router.delete("/api/groups/{gid}/local")
async def delete_conversation_for_user(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        _ensure_conversation_state(c, gid, user["id"])
        # Deleting a chat is local: hide the row and clear only this user's
        # current history, so a later new message can reopen the conversation
        # without restoring the old message timeline.
        c.execute("INSERT OR IGNORE INTO message_user_hidden(message_id,user_id,hidden_at) "
                  "SELECT id,?,? FROM messages WHERE group_id=?", (user["id"], core.now(), gid))
        c.execute("DELETE FROM message_stars WHERE user_id=? AND message_id IN (SELECT id FROM messages WHERE group_id=?)",
                  (user["id"], gid))
        c.execute("UPDATE conversation_user_state SET hidden_at=?,pinned_at=NULL,favorite=0,manual_unread=0,updated_at=? "
                  "WHERE user_id=? AND group_id=?",
                  (core.now(), core.now(), user["id"], gid))
        core._audit_security_event(c, None, event_type="conversation_hidden_for_user", result="success",
                                  actor_user_id=int(user["id"]), action_scope="conversation.delete.local",
                                  metadata={"group_id": int(gid)})
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.post("/api/groups/{gid}/exit")
async def exit_group(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        group, role = core.require_member(c, gid, user)
        if group["kind"] == "dm":
            raise core.HTTPException(400, "Direct conversations cannot be exited as groups")
        if role == "admin" and not user.get("is_admin"):
            admin_count = c.execute("SELECT COUNT(*) FROM members WHERE group_id=? AND role='admin'", (gid,)).fetchone()[0]
            if admin_count <= 1:
                raise core.HTTPException(409, "Promote another group admin before leaving this group.")
        c.execute(
            "INSERT INTO group_member_events(group_id,user_id,username_snapshot,event_type,created_at,actor_user_id,actor_username_snapshot) "
            "VALUES (?,?,?,'member_left',?,?,?)",
            (gid, user["id"], user["username"], core.now(), user["id"], user["username"]),
        )
        c.execute("DELETE FROM members WHERE group_id=? AND user_id=?", (gid, user["id"]))
        c.execute("DELETE FROM conversation_user_state WHERE group_id=? AND user_id=?", (gid, user["id"]))
        recipients = core.member_ids(c, gid)
        core._audit_security_event(c, None, event_type="group_member_left", result="success",
                                  actor_user_id=int(user["id"]), action_scope="group.member.exit",
                                  metadata={"group_id": int(gid)}, severity="low")
    await core.hub.send_to_users(recipients, {"type": "members_changed", "group_id": gid})
    await core.hub.send_to_users([user["id"]], {"type": "groups_changed"})
    return {"ok": True}


@router.get("/api/groups/{gid}/member-events")
def group_member_events(gid: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        group, role = core.require_member(c, gid, user)
        if not core.can_manage(group, role, user):
            raise core.HTTPException(403, "Only group administrators can view membership events")
        rows = c.execute(
            "SELECT id,username_snapshot,event_type,created_at,actor_username_snapshot "
            "FROM group_member_events WHERE group_id=? ORDER BY id DESC LIMIT 50", (gid,)
        ).fetchall()
    return [dict(row) for row in rows]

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
    members: list[str] = core.Field(default_factory=list)
    bio: str = core.Field(default="", max_length=30000)
    avatar_data: str | None = None

@router.get("/api/groups/{gid}/avatar")
def group_avatar(gid: int, response: core.Response, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        core.require_member(c, gid, user)
        row = c.execute("SELECT avatar_mime,avatar_blob FROM groups WHERE id=?", (gid,)).fetchone()
    if not row or not row["avatar_mime"] or not row["avatar_blob"]:
        raise core.HTTPException(404, "Group image not found")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return core.Response(content=row["avatar_blob"], media_type=row["avatar_mime"],
                         headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

@router.post("/api/groups")
async def create_group(body: GroupIn, request: core.Request, admin: dict = core.Depends(core.admin_user)):
    core._require_step_up(request, admin, "admin.group.create")
    if body.kind not in ("chat", "announcement"):
        raise core.HTTPException(422, "Kind must be chat or announcement")
    name = body.name.strip()
    bio = body.bio.strip()
    if len(core.re.findall(r"\S+", bio)) > 500:
        raise core.HTTPException(422, "Group bio must be 500 words or fewer")
    avatar_mime = avatar_blob = None
    if body.avatar_data:
        avatar_mime, avatar_blob = core.parse_profile_avatar(body.avatar_data)
        if avatar_blob and len(avatar_blob) > 5 * 1024 * 1024:
            raise core.HTTPException(413, "Group images must be 5 MB or smaller")
    with core.db() as c:
        try:
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at, bio, avatar_mime, avatar_blob) VALUES (?,?,?,?,?,?,?) RETURNING id",
                            (name, body.kind, admin["id"], core.now(), bio, avatar_mime, avatar_blob)).lastrowid
        except Exception as exc:
            if not is_database_integrity_error(exc):
                raise
            raise core.HTTPException(409, "A group with that name already exists")
        c.execute("INSERT INTO members VALUES (?,?,?)", (gid, admin["id"], "admin"))
        for uname in body.members:
            u = c.execute("SELECT id FROM users WHERE lower(username) = lower(?) AND is_active = 1", (uname.strip(),)).fetchone()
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
            gid = c.execute("INSERT INTO groups (name, kind, created_by, created_at) VALUES (?,?,?,?) RETURNING id",
                            (name, "dm", user["id"], core.now())).lastrowid
            c.execute("UPDATE groups SET disappearing_seconds=? WHERE id=?",
                      (prefs["default_disappearing_seconds"], gid))
            c.execute("INSERT INTO members VALUES (?,?,'member')", (gid, a))
            c.execute("INSERT INTO members VALUES (?,?,'member')", (gid, b))
            g = core.get_group(c, gid)
            created = True
        c.execute("UPDATE conversation_user_state SET hidden_at=NULL,updated_at=? WHERE user_id=? AND group_id=?",
                  (core.now(), user["id"], g["id"]))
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
        c.execute("INSERT INTO members (group_id,user_id,role) VALUES (?,?,?) "
            "ON CONFLICT (group_id,user_id) DO UPDATE SET role=excluded.role", (gid, uid, body.role))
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
        target = c.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
        if target and uid != user["id"]:
            c.execute(
                "INSERT INTO group_member_events(group_id,user_id,username_snapshot,event_type,created_at,actor_user_id,actor_username_snapshot) "
                "VALUES (?,?,?,'member_removed',?,?,?)",
                (gid, uid, target["username"], core.now(), user["id"], user["username"]),
            )
        ids = core.member_ids(c, gid)
        c.execute("DELETE FROM members WHERE group_id = ? AND user_id = ?", (gid, uid))
        c.execute("DELETE FROM conversation_user_state WHERE group_id=? AND user_id=?", (gid, uid))
    await core.hub.send_to_users(ids, {"type": "members_changed", "group_id": gid})
    await core.hub.send_to_users([uid], {"type": "groups_changed"})
    return {"ok": True}
