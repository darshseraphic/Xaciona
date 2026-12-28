from __future__ import annotations

from ..database.errors import is_database_integrity_error

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

@router.get("/api/admin/join-requests/{request_id}/avatar")
def admin_join_request_avatar(request_id: int, admin: dict = core.Depends(core.admin_user)):
    with core.db() as c:
        row = c.execute("SELECT avatar_mime,avatar_blob FROM join_requests WHERE id=? AND status='pending' AND data_purged=0",
                        (request_id,)).fetchone()
    if not row or not row["avatar_mime"] or not row["avatar_blob"]:
        raise core.HTTPException(404, "Profile picture not found")
    return core.Response(content=row["avatar_blob"], media_type=row["avatar_mime"],
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

class JoinDecisionIn(core.BaseModel):
    decision: str

@router.post("/api/admin/join-requests/{request_id}/decision")
async def admin_decide_join_request(request_id: int, body: JoinDecisionIn, request: core.Request,
                                    admin: dict = core.Depends(core.admin_user)):
    if body.decision not in {"approve", "deny"}:
        raise core.HTTPException(422, "Choose approve or deny")
    core._require_step_up(request, admin, f"admin.join_request.decide:{request_id}")
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM join_requests WHERE id=? AND status='pending' AND data_purged=0",
                        (request_id,)).fetchone()
        if not row:
            raise core.HTTPException(404, "This join request is no longer pending")
        if body.decision == "approve":
            try:
                if core.get_database_backend().name == "postgresql":
                    # PostgreSQL intentionally withholds direct INSERT on users
                    # from xaciona_app. Reuse the narrow PG-9 SECURITY DEFINER
                    # entry point and pass through the already-hashed join
                    # request password; never hash that hash a second time.
                    created = c.execute(
                        "SELECT xaciona.pg9_create_member_for_admin(?,?,?,?,?,?,?,?)",
                        (
                            int(admin["id"]),
                            row["username"],
                            row["display_name"],
                            row["password_hash"],
                            core.now(),
                            row["bio"],
                            row["avatar_mime"],
                            row["avatar_blob"],
                        ),
                    ).fetchone()
                    if not created:
                        raise RuntimeError("The PostgreSQL administrator-create function returned no account ID.")
                    new_uid = int(created[0])
                else:
                    # Preserve the existing SQLite approval path.
                    cur = c.execute(
                        "INSERT INTO users (username,display_name,bio,avatar_mime,avatar_blob,password_hash,is_admin,is_active,created_at) "
                        "VALUES (?,?,?,?,?,?,0,1,?) RETURNING id",
                        (row["username"], row["display_name"], row["bio"], row["avatar_mime"], row["avatar_blob"],
                         row["password_hash"], core.now()))
                    new_uid = int(cur.lastrowid)
            except Exception as exc:
                if not is_database_integrity_error(exc):
                    raise
                raise core.HTTPException(
                    409,
                    "That username was registered by another route before this request was approved",
                ) from exc
            c.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (new_uid,))
            general = c.execute("SELECT id FROM groups WHERE name='General' AND kind='chat'").fetchone()
            if general:
                c.execute("INSERT OR IGNORE INTO members (group_id,user_id,role) VALUES (?,?,?)",
                          (general["id"], new_uid, "member"))
            denied_count = row["denied_count"]
            c.execute("UPDATE join_requests SET status='approved',password_hash='',display_name='',bio='',"
                      "avatar_mime=NULL,avatar_blob=NULL,data_purged=1,updated_at=? WHERE id=?", (core.now(), request_id))
            result = {"decision": "approved", "username": row["username"], "denied_count": denied_count}
        else:
            denied_count = int(row["denied_count"]) + 1
            if denied_count >= 3:
                # Keep only a minimal status tombstone; submitted profile and credential data is erased.
                c.execute("UPDATE join_requests SET status='denied',denied_count=?,password_hash='',display_name='',bio='',"
                          "avatar_mime=NULL,avatar_blob=NULL,data_purged=1,updated_at=? WHERE id=?",
                          (denied_count, core.now(), request_id))
            else:
                c.execute("UPDATE join_requests SET status='denied',denied_count=?,updated_at=? WHERE id=?",
                          (denied_count, core.now(), request_id))
            result = {"decision": "denied", "username": row["username"], "denied_count": denied_count,
                      "data_purged": denied_count >= 3}
        core._audit_security_event(c, request, event_type=f"admin_join_request_{body.decision}d", result="success",
                              actor_user_id=int(admin["id"]),
                              target_user_id=(new_uid if body.decision == "approve" else None),
                              action_scope=f"admin.join_request.decide:{request_id}",
                              metadata={"request_id": request_id, "username": row["username"]})
    await core.hub.send_to_users(core._online_admin_ids(), {"type": "join_requests_changed"})
    if body.decision == "approve":
        await core.hub.send_to_all({"type": "users_changed"})
    return result
