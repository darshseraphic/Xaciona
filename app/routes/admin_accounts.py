from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

@router.get("/api/admin/join-requests")
def admin_join_requests(admin: dict = core.Depends(core.admin_user)):
    with core.db() as c:
        rows = c.execute("SELECT id,username,display_name,bio,avatar_mime,denied_count,created_at "
                         "FROM join_requests WHERE status='pending' AND data_purged=0 ORDER BY created_at ASC").fetchall()
        return [{"id": r["id"], "username": r["username"], "display_name": r["display_name"],
                 "bio": r["bio"], "avatar_url": f"/api/admin/join-requests/{r['id']}/avatar" if r["avatar_mime"] else None,
                 "denied_count": r["denied_count"], "created_at": r["created_at"]} for r in rows]

@router.get("/api/admin/accounts")
def admin_accounts(response: core.Response, admin: dict = core.Depends(core.admin_user)):
    """Return the server account directory for administrators only."""
    with core.db() as c:
        accounts = core._admin_user_overview(c)
    response.headers["Cache-Control"] = "no-store"
    return accounts

class AdminDeleteAccountIn(core.BaseModel):
    confirmation: str
    password: str | None = None
    code: str | None = None

@router.delete("/api/admin/accounts/{uid}")
async def admin_delete_account(uid: int, body: AdminDeleteAccountIn, request: core.Request, response: core.Response,
                               admin: dict = core.Depends(core.admin_user)):
    """Permanently erase one account and its account-owned server data."""
    if uid == admin["id"]:
        raise core.HTTPException(400, "You cannot delete the account you are currently using")
    core._require_step_up(request, admin, f"admin.account.delete.v2:{uid}")

    file_ids_to_remove: set[str] = set()
    temp_upload_ids: set[str] = set()
    affected_user_ids: set[int] = set()
    affected_group_ids: set[int] = set()
    group_recipients: dict[int, set[int]] = {}
    surviving_shared_group_ids: set[int] = set()
    removed_username = ""
    result = {}
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        admin_row = c.execute("SELECT is_admin,is_active,totp_enabled FROM users WHERE id=?", (admin["id"],)).fetchone()
        if not admin_row or not admin_row["is_admin"] or not admin_row["is_active"] or not admin_row["totp_enabled"]:
            raise core.HTTPException(403, "Administrator access is no longer available")

        target = c.execute(
            "SELECT id,username,is_admin,is_active FROM users WHERE id=?", (uid,)
        ).fetchone()
        if not target:
            raise core.HTTPException(404, "Account not found")
        removed_username = target["username"]
        expected_confirmation = f"DELETE @{removed_username}"
        if body.confirmation != expected_confirmation:
            raise core.HTTPException(422, f'Type "{expected_confirmation}" exactly to confirm permanent deletion')
        if target["is_admin"] and target["is_active"]:
            active_admins = c.execute(
                "SELECT COUNT(*) FROM users WHERE is_admin=1 AND is_active=1"
            ).fetchone()[0]
            if active_admins <= 1:
                raise core.HTTPException(409, "The last active administrator account cannot be deleted")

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
            stamp = core.now()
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
                    "ORDER BY u.is_admin DESC,u.id ASC LIMIT 1", (gid,)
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

        # The final PostgreSQL deletion crosses a least-privilege boundary:
        # migration 0006 owns both registration-residue cleanup and user-row
        # deletion in one SECURITY DEFINER function. Keep the audit event in
        # this transaction and before the function removes its target row.
        if core.get_database_backend().name == "postgresql":
            core._audit_security_event(
                c, request, event_type="admin_account_deleted", result="success",
                actor_user_id=int(admin["id"]), target_user_id=int(uid),
                action_scope=f"admin.account.delete.v2:{uid}",
                metadata={"username": removed_username},
            )
            delete_status = str(c.execute(
                "SELECT xaciona.pg9_admin_delete_account(?,?) AS status",
                (int(admin["id"]), int(uid)),
            ).fetchone()["status"])
            if delete_status == "last_active_admin":
                raise core.HTTPException(
                    409, "The last active administrator account cannot be deleted"
                )
            if delete_status == "not_found":
                raise core.HTTPException(404, "Account not found")
            if delete_status != "deleted":
                raise RuntimeError(
                    f"Unexpected PostgreSQL administrator account deletion result: {delete_status!r}"
                )
        else:
            # SQLite keeps its existing direct-SQL cleanup behavior.
            c.execute("DELETE FROM join_requests WHERE lower(username)=lower(?)", (removed_username,))
            core._audit_security_event(
                c, request, event_type="admin_account_deleted", result="success",
                actor_user_id=int(admin["id"]), target_user_id=int(uid),
                action_scope=f"admin.account.delete.v2:{uid}",
                metadata={"username": removed_username},
            )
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
            (core.FILES_DIR / file_id).unlink(missing_ok=True)
        except OSError:
            pass
    for upload_id in temp_upload_ids:
        try:
            (core.TMP_DIR / upload_id).unlink(missing_ok=True)
        except OSError:
            pass

    await core.hub.kick_user(uid)
    await core.hub.send_to_all({"type": "users_changed"})
    if affected_user_ids:
        await core.hub.send_to_users(affected_user_ids, {"type": "groups_changed"})
    for gid in surviving_shared_group_ids:
        recipients = group_recipients.get(gid, set())
        if recipients:
            await core.hub.send_to_users(recipients, {"type": "message_refresh", "group_id": gid})
    await core.hub.broadcast_presence()
    response.headers["Cache-Control"] = "no-store"
    return result

@router.get("/api/users")
def list_users(user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        rows = c.execute("SELECT * FROM users ORDER BY display_name COLLATE NOCASE").fetchall()
        blocked_ids = {
            int(row["peer_id"])
            for row in c.execute(
                "SELECT CASE WHEN blocker_id=? THEN blocked_id ELSE blocker_id END AS peer_id "
                "FROM blocked_users WHERE blocker_id=? OR blocked_id=?",
                (user["id"], user["id"], user["id"]),
            ).fetchall()
        }
        out = []
        for r in rows:
            d = core.public_user_for(c, r, user["id"])
            if user["is_admin"]:
                d["is_active"] = bool(r["is_active"])
            elif not r["is_active"]:
                continue
            d["can_start_chat"] = bool(
                r["is_active"] and r["id"] != user["id"] and r["id"] not in blocked_ids
            )
            out.append(d)
        return out

class NewUserIn(core.BaseModel):
    username: str
    password: str
    display_name: str = ""
    is_admin: bool = False

@router.post("/api/admin/users")
async def admin_create_user(body: NewUserIn, request: core.Request, admin: dict = core.Depends(core.admin_user)):
    # Reject malformed input before step-up verification; no state is changed.
    core.check_username(body.username)
    core.check_password(body.password)
    if body.is_admin:
        raise core.HTTPException(422, "Create the account as a member first. It must enable two-factor authentication before promotion.")
    core._require_step_up(request, admin, "admin.account.create")
    with core.db() as c:
        uid = core.create_user(
            c,
            body.username,
            body.password,
            body.display_name,
            body.is_admin,
            actor_user_id=int(admin["id"]),
        )
        row = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        user_payload = core.public_user_for(c, row, admin["id"])
        general = c.execute("SELECT id FROM groups WHERE name = 'General'").fetchone()
        core._audit_security_event(c, request, event_type="admin_account_created", result="success",
                              actor_user_id=int(admin["id"]), target_user_id=int(uid),
                              action_scope="admin.account.create", metadata={"username": body.username})
    await core.hub.send_to_all({"type": "users_changed"})
    if general:
        await core.hub.send_to_users([uid], {"type": "groups_changed"})
    return {**user_payload, "is_active": True}

class AdminResetPasswordIn(core.BaseModel):
    new_password: str = core.Field(min_length=8, max_length=256)
    code: str = core.Field(min_length=6, max_length=6)


@router.post("/api/admin/accounts/{uid}/password")
async def admin_reset_account_password(uid: int, body: AdminResetPasswordIn, request: core.Request,
                                       response: core.Response,
                                       admin: dict = core.Depends(core.admin_user)):
    """Reset another account's password using the administrator's fresh TOTP only."""
    if uid == int(admin["id"]):
        raise core.HTTPException(400, "Use Account settings to change your own password")
    core.check_password(body.new_password)
    rules = core._check_reauth_allowed(request, int(admin["id"]))
    failure = None
    target_username = None
    revoked_count = 0
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        fresh_admin = c.execute(
            "SELECT id,is_admin,is_active,totp_enabled,totp_secret_enc,totp_last_counter "
            "FROM users WHERE id=?", (admin["id"],)
        ).fetchone()
        if (not fresh_admin or not fresh_admin["is_admin"] or not fresh_admin["is_active"]
                or not core._user_totp_ready(fresh_admin)):
            raise core.HTTPException(403, "A fully enrolled administrator account is required")
        target = c.execute("SELECT id,username FROM users WHERE id=?", (uid,)).fetchone()
        if not target:
            raise core.HTTPException(404, "Account not found")
        try:
            secret = core._totp_fernet().decrypt(bytes(fresh_admin["totp_secret_enc"])).decode("ascii")
            counter = core._verify_totp(secret, body.code, last_counter=fresh_admin["totp_last_counter"])
        except Exception:
            counter = None
        if counter is None:
            failure = "Enter a current, unused six-digit administrator authenticator code"
            core._audit_security_event(c, request, event_type="admin_account_password_reset", result="failure",
                                  actor_user_id=int(admin["id"]), target_user_id=uid,
                                  action_scope=f"admin.account.password_reset:{uid}",
                                  metadata={"factor": "totp"})
        else:
            target_username = target["username"]
            revoked_count = int(c.execute(
                "SELECT COUNT(*) FROM sessions WHERE user_id=?", (uid,)
            ).fetchone()[0])
            new_password_hash = core.hash_password(body.new_password)
            if core.get_database_backend().name == "postgresql":
                changed = bool(c.execute(
                    "SELECT xaciona.pg9_admin_reset_account_password(?,?,?)",
                    (int(admin["id"]), int(uid), new_password_hash),
                ).fetchone()[0])
                if not changed:
                    raise core.HTTPException(404, "Account not found")
            else:
                c.execute(
                    "UPDATE users SET password_hash=? WHERE id=?",
                    (new_password_hash, uid),
                )
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            c.execute("DELETE FROM login_challenges WHERE user_id=?", (uid,))
            c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (uid,))
            c.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter, admin["id"]))
            core._audit_security_event(c, request, event_type="admin_account_password_reset", result="success",
                                  actor_user_id=int(admin["id"]), target_user_id=uid,
                                  action_scope=f"admin.account.password_reset:{uid}",
                                  metadata={"factor": "totp", "sessions_revoked": revoked_count})
    if failure:
        core._record_failed_verification(rules, request, int(admin["id"]))
        raise core.HTTPException(403, failure)
    core._clear_failed_verification(rules)
    await core.hub.kick(uid)
    await core.hub.send_to_all({"type": "users_changed"})
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "username": target_username, "sessions_revoked": revoked_count}


class UserPatch(core.BaseModel):
    password: str | None = None
    is_active: bool | None = None
    is_admin: bool | None = None
    display_name: str | None = None

@router.patch("/api/admin/users/{uid}")
async def admin_patch_user(uid: int, body: UserPatch, request: core.Request, admin: dict = core.Depends(core.admin_user)):
    if body.password is not None:
        raise core.HTTPException(400, "Use the authenticator-verified Change password action")
    core._require_step_up(request, admin, f"admin.account.update:{uid}")
    with core.db() as c:
        target = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not target:
            raise core.HTTPException(404, "User not found")
        if uid == admin["id"] and (body.is_active is False or body.is_admin is False):
            raise core.HTTPException(400, "You can't deactivate or demote yourself")
        if body.is_admin is True and not (target["totp_enabled"] and target["totp_secret_enc"]):
            raise core.HTTPException(409, "This account must enable two-factor authentication before it can become an administrator.")
        display_name_update = (
            body.display_name.strip()[:60]
            if body.display_name is not None and body.display_name.strip()
            else None
        )
        role_changed = body.is_admin is not None and bool(target["is_admin"]) != bool(body.is_admin)

        if core.get_database_backend().name == "postgresql":
            outcome = str(c.execute(
                "SELECT xaciona.pg9_admin_update_account(?,?,?,?,?)",
                (
                    int(admin["id"]),
                    int(uid),
                    display_name_update,
                    int(body.is_admin) if body.is_admin is not None else None,
                    int(body.is_active) if body.is_active is not None else None,
                ),
            ).fetchone()[0])

            if outcome == "not_found":
                raise core.HTTPException(404, "User not found")
            if outcome == "target_totp_required":
                raise core.HTTPException(
                    409,
                    "This account must enable two-factor authentication before it can become an administrator.",
                )
            if outcome == "last_active_admin":
                raise core.HTTPException(
                    409,
                    "Add another administrator before deactivating or demoting the only admin account",
                )
            if outcome == "self_demotion_or_deactivation_forbidden":
                raise core.HTTPException(400, "You can't deactivate or demote yourself")
            if outcome != "updated":
                raise RuntimeError(f"Unexpected PostgreSQL administrator-update result: {outcome!r}")

        else:
            if display_name_update is not None:
                c.execute(
                    "UPDATE users SET display_name = ? WHERE id = ?",
                    (display_name_update, uid),
                )
            if body.is_admin is not None:
                c.execute(
                    "UPDATE users SET is_admin = ? WHERE id = ?",
                    (int(body.is_admin), uid),
                )
            if body.is_active is not None:
                c.execute(
                    "UPDATE users SET is_active = ?, deactivated_until=NULL WHERE id = ?",
                    (int(body.is_active), uid),
                )

        if role_changed:
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            c.execute("DELETE FROM login_challenges WHERE user_id=?", (uid,))
            c.execute("DELETE FROM security_verification_grants WHERE user_id=?", (uid,))
            core._audit_security_event(c, request, event_type="administrator_role_changed", result="success",
                                  actor_user_id=int(admin["id"]), target_user_id=int(uid),
                                  metadata={"is_admin": bool(body.is_admin)})

        if body.is_active is False:
            c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            c.execute("DELETE FROM login_challenges WHERE user_id = ?", (uid,))
            c.execute("DELETE FROM security_verification_grants WHERE user_id = ?", (uid,))
        row = c.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        user_payload = core.public_user_for(c, row, admin["id"])
        core._audit_security_event(c, request, event_type="admin_account_updated", result="success",
                              actor_user_id=int(admin["id"]), target_user_id=int(uid),
                              action_scope=f"admin.account.update:{uid}",
                              metadata={"active_changed": body.is_active is not None,
                                        "is_active": bool(row["is_active"]),
                                        "role_changed": role_changed,
                                        "is_admin": bool(row["is_admin"])})
    if body.is_active is False or role_changed:
        await core.hub.kick(uid)
    await core.hub.send_to_all({"type": "users_changed"})
    return {**user_payload, "is_active": bool(row["is_active"])}
