from __future__ import annotations

from .database.errors import is_database_integrity_error

from . import main as core

def check_username(name: str) -> str:
    name = name.strip()
    if not core.USERNAME_RE.match(name):
        raise core.HTTPException(422, "Username must be 3-32 characters: letters, numbers, dot, dash or underscore")
    return name

def check_password(pw: str) -> str:
    if len(pw) < core.MIN_PASSWORD_CHARS:
        raise core.HTTPException(422, f"Password must be at least {core.MIN_PASSWORD_CHARS} characters")
    return pw

def create_user(
    c, username, password, display_name, is_admin=False, *, actor_user_id: int | None = None
) -> int:
    username = check_username(username)
    check_password(password)
    password_hash = core.hash_password(password)
    display_name = (display_name or username).strip()[:60] or username
    created_at = core.now()

    try:
        if core.get_database_backend().name == "postgresql":
            # Browser first-admin bootstrap is separately prohibited on PostgreSQL.
            # Normal administrator-created members use the narrow SECURITY DEFINER
            # function instead of direct INSERT privilege on xaciona.users.
            if is_admin or actor_user_id is None:
                raise core.HTTPException(
                    503,
                    "PostgreSQL account provisioning requires the controlled administrator workflow.",
                )

            created = c.execute(
                "SELECT xaciona.pg9_create_member_for_admin(?,?,?,?,?,?,?,?)",
                (
                    int(actor_user_id),
                    username,
                    display_name,
                    password_hash,
                    created_at,
                    "",
                    None,
                    None,
                ),
            ).fetchone()
            if not created:
                raise RuntimeError("The PostgreSQL administrator-create function returned no account ID.")
            uid = int(created[0])
        else:
            cur = c.execute(
                "INSERT INTO users (username, display_name, password_hash, is_admin, created_at) "
                "VALUES (?,?,?,?,?) RETURNING id",
                (username, display_name, password_hash, int(is_admin), created_at),
            )
            uid = cur.lastrowid

    except Exception as exc:
        if not is_database_integrity_error(exc):
            raise
        raise core.HTTPException(409, "That username is already taken") from exc

    c.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (uid,))
    general = c.execute("SELECT id FROM groups WHERE name = 'General' AND kind = 'chat'").fetchone()
    if general:
        c.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (general["id"], uid, "member"))
    return uid

def get_group(c, gid: int):
    g = c.execute("SELECT * FROM groups WHERE id = ?", (gid,)).fetchone()
    if not g:
        raise core.HTTPException(404, "Group not found")
    return g

def role_of(c, gid: int, uid: int) -> str | None:
    r = c.execute("SELECT role FROM members WHERE group_id = ? AND user_id = ?", (gid, uid)).fetchone()
    return r["role"] if r else None

def require_member(c, gid: int, user: dict):
    g = get_group(c, gid)
    role = role_of(c, gid, user["id"])
    if role is None:
        raise core.HTTPException(404, "Group not found")      # don't reveal private groups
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
    avatar_url = f"/api/groups/{g['id']}/avatar" if g["kind"] != "dm" and g["avatar_mime"] else None
    return {"id": g["id"], "name": g["name"], "title": title, "kind": g["kind"], "role": role,
            "other_id": other_id, "can_post": can_post(g, role, user), "can_manage": can_manage(g, role, user),
            "bio": g["bio"] if "bio" in g.keys() else "", "avatar_url": avatar_url,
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
        and (core.FILES_DIR / r["file_id"]).is_file()
    )
    if file_available:
        file = {"id": r["file_id"], "name": r["file_name"], "size": r["file_size"],
                "mime": r["file_mime"], "image": r["file_mime"] in core.INLINE_IMAGE_TYPES}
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
            "reactions": [], "my_reactions": [], "poll": None, "is_starred": False}

def viewer_message_dict(r, viewer_id: int) -> dict:
    data = message_dict(r)
    with core.db() as c:
        if not core.can_view_user_field(c, r["user_id"], viewer_id, "avatar_visibility"):
            data["avatar_url"] = None
        if not core.can_view_user_field(c, r["user_id"], viewer_id, "about_visibility"):
            data["bio"] = ""
        # Polls are returned with per-option totals and the current viewer's
        # selection. Deleted or moderated messages never expose interactive polls.
        if not data["message_deleted"] and not data["moderation_label"]:
            poll_row = c.execute(
                "SELECT id, question, allow_multiple, anonymous_vote FROM polls WHERE message_id=?",
                (r["id"],),
            ).fetchone()
            if poll_row:
                option_rows = c.execute(
                    "SELECT po.id, po.label, po.position, "
                    "COUNT(DISTINCT pv.user_id) AS votes, "
                    "MAX(CASE WHEN pv.user_id=? THEN 1 ELSE 0 END) AS mine "
                    "FROM poll_options po LEFT JOIN poll_votes pv ON pv.option_id=po.id AND pv.poll_id=po.poll_id "
                    "WHERE po.poll_id=? GROUP BY po.id ORDER BY po.position, po.id",
                    (viewer_id, poll_row["id"]),
                ).fetchall()
                total_voters = c.execute(
                    "SELECT COUNT(DISTINCT user_id) FROM poll_votes WHERE poll_id=?",
                    (poll_row["id"],),
                ).fetchone()[0]
                data["poll"] = {
                    "id": poll_row["id"],
                    "question": poll_row["question"],
                    "allow_multiple": bool(poll_row["allow_multiple"]),
                    "anonymous_vote": bool(poll_row["anonymous_vote"]),
                    "total_voters": total_voters,
                    "options": [{
                        "id": option["id"], "label": option["label"],
                        "votes": option["votes"], "mine": bool(option["mine"]),
                    } for option in option_rows],
                }
        data["is_starred"] = bool(c.execute(
            "SELECT 1 FROM message_stars WHERE message_id=? AND user_id=?", (r["id"], viewer_id)).fetchone())
    return data

def store_message(c, gid: int, uid: int, body: str, file_id: str | None = None,
                  reply_to_id: int | None = None, forwarded_from_id: int | None = None) -> dict:
    created = core.now()
    # Serialize message writes within one conversation on PostgreSQL. Updating
    # and inserting member state rows in different orders otherwise deadlocks
    # when several senders post concurrently. Key-share FK checks remain compatible.
    lock = " FOR NO KEY UPDATE" if core.get_database_backend().name == "postgresql" else ""
    group = c.execute("SELECT kind, disappearing_seconds FROM groups WHERE id=?" + lock, (gid,)).fetchone()
    duration = group["disappearing_seconds"] if group and group["kind"] == "dm" else 0
    expires = created + duration if duration else None
    file_row = c.execute("SELECT name,mime FROM files WHERE id=?", (file_id,)).fetchone() if file_id else None
    cur = c.execute(
        "INSERT INTO messages (group_id,user_id,body,file_id,created_at,expires_at,reply_to_id,forwarded_from_id,attachment_name,attachment_mime) "
        "VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING id",
        (gid, uid, body, file_id, created, expires, reply_to_id, forwarded_from_id,
         file_row["name"] if file_row else None, file_row["mime"] if file_row else None))
    row = c.execute(MESSAGE_SQL + "WHERE m.id = ?", (cur.lastrowid,)).fetchone()
    # A fresh incoming message restores a conversation that the recipient had
    # locally hidden; archived conversations stay archived and show an unread
    # badge in the archive instead of unexpectedly returning to the main list.
    c.execute("UPDATE conversation_user_state SET hidden_at=NULL,updated_at=? WHERE group_id=? AND user_id<>?",
              (created, gid, uid))
    c.execute(
        "INSERT OR IGNORE INTO conversation_user_state(user_id,group_id,last_read_message_id,updated_at) "
        "SELECT user_id,?, ?, ? FROM members WHERE group_id=?",
        (gid, int(cur.lastrowid) - 1, created, gid),
    )
    return message_dict(row)

def _message_for_member(c, message_id: int, user: dict):
    row = c.execute(MESSAGE_SQL + "WHERE m.id=?", (message_id,)).fetchone()
    if not row or (row["expires_at"] is not None and row["expires_at"] <= core.now()):
        raise core.HTTPException(404, "Message not found")
    group, role = require_member(c, row["group_id"], user)
    hidden = c.execute("SELECT hidden_at FROM conversation_user_state WHERE user_id=? AND group_id=?",
                       (user["id"], row["group_id"])).fetchone()
    if hidden and hidden["hidden_at"] is not None:
        raise core.HTTPException(404, "Conversation not found")
    locally_deleted = c.execute(
        "SELECT 1 FROM message_user_hidden WHERE message_id=? AND user_id=?",
        (message_id, user["id"]),
    ).fetchone()
    if locally_deleted:
        raise core.HTTPException(404, "Message not found")
    if group["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in member_ids(c, group["id"]) if peer_id != user["id"]):
        raise core.HTTPException(404, "Message not found")
    return row, group, role

def _discard_file_if_unused(c, file_id: str | None) -> None:
    if not file_id:
        return
    if c.execute("SELECT 1 FROM messages WHERE file_id=? LIMIT 1", (file_id,)).fetchone():
        return
    c.execute("DELETE FROM files WHERE id=?", (file_id,))
    (core.FILES_DIR / file_id).unlink(missing_ok=True)
