from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

@router.get("/api/groups/{gid}/messages")
def history(gid: int, before: int | None = None, limit: int = 50, user: dict = core.Depends(core.current_user)):
    limit = max(1, min(limit, 200))
    core.cleanup_expired_messages()
    with core.db() as c:
        group, _role = core.require_member(c, gid, user)
        if group["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in core.member_ids(c, gid) if peer_id != user["id"]):
            raise core.HTTPException(404, "Conversation not found")
        rows = c.execute(
            core.MESSAGE_SQL + "WHERE m.group_id = ? AND m.id < ? "
            "AND (m.expires_at IS NULL OR m.expires_at > ?) "
            "ORDER BY m.id DESC LIMIT ?",
            (gid, before or 2**62, core.now(), limit)
        ).fetchall()
    return {"messages": [core.viewer_message_dict(r, user["id"]) for r in reversed(rows)], "has_more": len(rows) == limit}

class ReactionIn(core.BaseModel):
    emoji: str = core.Field(min_length=1, max_length=16)

class ForwardIn(core.BaseModel):
    message_id: int

@router.post("/api/messages/{message_id}/reactions")
async def add_message_reaction(message_id: int, body: ReactionIn, user: dict = core.Depends(core.current_user)):
    emoji = body.emoji.strip()
    if not emoji or any(ch.isspace() for ch in emoji):
        raise core.HTTPException(422, "Choose a single emoji")
    with core.db() as c:
        row, group, _role = core._message_for_member(c, message_id, user)
        if row["moderation_label"] or row["message_deleted_at"]:
            raise core.HTTPException(409, "This message is no longer available for reactions")
        c.execute("INSERT OR IGNORE INTO message_reactions (message_id,user_id,emoji,created_at) VALUES (?,?,?,?)",
                  (message_id, user["id"], emoji, core.now()))
        ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}

@router.delete("/api/messages/{message_id}/reactions")
async def remove_message_reaction(message_id: int, emoji: str, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        row, group, _role = core._message_for_member(c, message_id, user)
        c.execute("DELETE FROM message_reactions WHERE message_id=? AND user_id=? AND emoji=?",
                  (message_id, user["id"], emoji))
        ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}

@router.post("/api/messages/{message_id}/pin")
async def pin_message(message_id: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        row, group, role = core._message_for_member(c, message_id, user)
        if not core.can_manage(group, role, user):
            raise core.HTTPException(403, "Only a group admin can pin messages")
        c.execute("UPDATE messages SET pinned_at=?,pinned_by_id=? WHERE id=?", (core.now(), user["id"], message_id))
        ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}

@router.delete("/api/messages/{message_id}/pin")
async def unpin_message(message_id: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        row, group, role = core._message_for_member(c, message_id, user)
        if not core.can_manage(group, role, user):
            raise core.HTTPException(403, "Only a group admin can unpin messages")
        c.execute("UPDATE messages SET pinned_at=NULL,pinned_by_id=NULL WHERE id=?", (message_id,))
        ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}

@router.post("/api/messages/{message_id}/star")
def star_message(message_id: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        _row, _group, _role = core._message_for_member(c, message_id, user)
        c.execute("INSERT OR IGNORE INTO message_stars (message_id,user_id,created_at) VALUES (?,?,?)",
                  (message_id, user["id"], core.now()))
    return {"ok": True}

@router.delete("/api/messages/{message_id}/star")
def unstar_message(message_id: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        _row, _group, _role = core._message_for_member(c, message_id, user)
        c.execute("DELETE FROM message_stars WHERE message_id=? AND user_id=?", (message_id, user["id"]))
    return {"ok": True}

@router.get("/api/me/starred")
def starred_messages(user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        rows = c.execute(
            core.MESSAGE_SQL + "JOIN message_stars ms ON ms.message_id=m.id "
            "JOIN groups g ON g.id=m.group_id WHERE ms.user_id=? "
            "AND (m.expires_at IS NULL OR m.expires_at>?) "
            "ORDER BY ms.created_at DESC LIMIT 200",
            (user["id"], core.now())).fetchall()
        result = []
        for row in rows:
            role = core.role_of(c, row["group_id"], user["id"])
            if role is None:
                continue
            grp = c.execute("SELECT name,kind FROM groups WHERE id=?", (row["group_id"],)).fetchone()
            if not grp or (grp["kind"] == "dm" and any(
                core.is_blocked_between(c, user["id"], peer_id)
                for peer_id in core.member_ids(c, row["group_id"]) if peer_id != user["id"])):
                continue
            item = core.viewer_message_dict(row, user["id"])
            item["group_title"] = grp["name"]
            result.append(item)
    return {"messages": result}

@router.post("/api/messages/{message_id}/report")
async def report_message(message_id: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        row, group, role = core._message_for_member(c, message_id, user)
        if row["user_id"] == user["id"]:
            raise core.HTTPException(400, "You can't report your own message")
        if row["message_deleted_at"]:
            raise core.HTTPException(409, "This message has already been deleted")
        if row["moderation_label"]:
            return {"status": "already_moderated", "label": row["moderation_label"]}
        c.execute("INSERT OR IGNORE INTO message_reports (message_id,user_id,created_at) VALUES (?,?,?)",
                  (message_id, user["id"], core.now()))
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
            core._discard_file_if_unused(c, file_id)
        ids = core.member_ids(c, group["id"])
    if moderated:
        await core.hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"status": "moderated" if moderated else "recorded", "count": reporter_count,
            "threshold": threshold, "label": label if moderated else None}

@router.delete("/api/messages/{message_id}")
async def delete_message(message_id: int, user: dict = core.Depends(core.current_user)):
    """Delete a user's own message, or let an administrator delete another member's message."""
    with core.db() as c:
        row, group, role = core._message_for_member(c, message_id, user)
        # Tombstones and moderation notices are retained as conversation context;
        # they are not eligible for another deletion action.
        if row["message_deleted_at"] or row["moderation_label"]:
            raise core.HTTPException(409, "This message has already been deleted or moderated")

        is_owner = int(row["user_id"]) == int(user["id"])
        is_admin_actor = bool(user.get("is_admin")) or core.can_manage(group, role, user)
        if not is_owner and not is_admin_actor:
            raise core.HTTPException(403, "Only the sender or an administrator can delete this message")

        file_id = row["file_id"]
        c.execute(
            "UPDATE messages SET body='',file_id=NULL,attachment_name=NULL,attachment_mime=NULL, "
            "attachment_deleted_by_user_id=NULL,attachment_deleted_by_username=NULL, "
            "attachment_deleted_at=NULL,attachment_deletion_source=NULL, "
            "message_deleted_at=?,message_deleted_by_user_id=?,message_deleted_by_username=?, "
            "pinned_at=NULL,pinned_by_id=NULL WHERE id=?",
            (core.now(), user["id"], user["username"], message_id)
        )
        c.execute("DELETE FROM message_reactions WHERE message_id=?", (message_id,))
        c.execute("DELETE FROM message_user_deletions WHERE message_id=?", (message_id,))
        core._discard_file_if_unused(c, file_id)
        notify_ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(notify_ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True, "scope": "everyone", "deleted_by": user["username"]}

@router.delete("/api/messages/{message_id}/attachment")
async def delete_message_attachment(message_id: int, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        row, group, role = core._message_for_member(c, message_id, user)
        if row["user_id"] != user["id"] and not (bool(user.get("is_admin")) or core.can_manage(group, role, user)):
            raise core.HTTPException(403, "Only the sender or an administrator can delete this attachment")
        if not row["file_id"]:
            raise core.HTTPException(404, "Attachment not found")
        file_id = row["file_id"]
        if (core.FILES_DIR / file_id).is_file():
            # The application is removing an existing blob, so attribution is
            # appropriate and the username snapshot is retained permanently.
            c.execute(
                "UPDATE messages SET file_id=NULL,deleted_by_user_id=?, "
                "attachment_deleted_by_user_id=?,attachment_deleted_by_username=?, "
                "attachment_deleted_at=?,attachment_deletion_source='user' WHERE id=?",
                (user["id"], user["id"], user["username"], core.now(), message_id))
        else:
            # If the blob vanished outside the application before the request,
            # do not attribute that earlier loss to the user who clicked Delete.
            c.execute(
                "UPDATE messages SET file_id=NULL,deleted_by_user_id=NULL, "
                "attachment_deleted_by_user_id=NULL,attachment_deleted_by_username=NULL, "
                "attachment_deleted_at=?,attachment_deletion_source='server_missing' WHERE id=?",
                (core.now(), message_id))
        core._discard_file_if_unused(c, file_id)
        ids = core.member_ids(c, group["id"])
    await core.hub.send_to_users(ids, {"type": "message_refresh", "group_id": group["id"]})
    return {"ok": True}

@router.post("/api/groups/{gid}/messages/forward")
async def forward_message(gid: int, body: ForwardIn, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        source, _sg, _sr = core._message_for_member(c, body.message_id, user)
        target_group, target_role = core.require_member(c, gid, user)
        if target_group["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                                  for peer_id in core.member_ids(c, gid) if peer_id != user["id"]):
            raise core.HTTPException(404, "Conversation not found")
        if not core.can_post(target_group, target_role, user):
            raise core.HTTPException(403, "You can't forward messages into this conversation")
        if source["moderation_label"] or source["message_deleted_at"]:
            raise core.HTTPException(409, "This message is no longer available to forward")
        new_file_id = None
        if source["file_id"]:
            old_file = c.execute("SELECT * FROM files WHERE id=?", (source["file_id"],)).fetchone()
            if not old_file or not (core.FILES_DIR / old_file["id"]).exists():
                raise core.HTTPException(404, "The original attachment is no longer available")
            new_file_id = core.uuid.uuid4().hex
            core.shutil.copyfile(core.FILES_DIR / old_file["id"], core.FILES_DIR / new_file_id)
            c.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?)",
                      (new_file_id, gid, user["id"], old_file["name"], old_file["size"], old_file["mime"], core.now()))
        copied = core.store_message(c, gid, user["id"], source["body"], new_file_id, forwarded_from_id=source["id"])
        recipients = core.member_ids(c, gid)
    copied["bio"] = ""
    await core.hub.send_to_users(recipients, {"type": "message", "message": copied})
    return copied
