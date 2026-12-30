"""Integration tests for this XACIONA subsystem."""
from __future__ import annotations

import pytest
from tests.helpers import TestClient, _FastAPITestClient, app, PW, login, _next, _test_totp_code

def test_message_stars_pins_forward_and_admin_reports(admin):
    assert admin.post("/api/admin/users", json={"username": "featureuser", "password": PW}).status_code == 200
    member, login_response = login("featureuser")
    assert login_response.status_code == 200
    general = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    # Post through the same authenticated websocket path used by the browser.
    cookie = {"Cookie": f"oc_session={admin.cookies.get('oc_session')}"}
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie) as ws:
            ws.send_json({"type": "send", "group_id": general["id"], "body": "Feature test message"})
            msg = _next(ws, "message")["message"]
            ws.send_json({"type": "send", "group_id": general["id"], "body": "A reply", "reply_to_id": msg["id"]})
            reply = _next(ws, "message")["message"]
    message_id = msg["id"]
    assert reply["reply_to_id"] == message_id

    member.post(f"/api/messages/{message_id}/star", json={})
    starred = member.get("/api/me/starred").json()["messages"]
    assert any(x["id"] == message_id and x["is_starred"] for x in starred)
    assert member.post(f"/api/messages/{message_id}/pin", json={}).status_code == 403
    assert admin.post(f"/api/messages/{message_id}/pin", json={}).status_code == 200
    history = member.get(f"/api/groups/{general['id']}/messages").json()["messages"]
    found = next(x for x in history if x["id"] == message_id)
    assert found["pinned_at"] and found["reactions"] == []

    # A moderator's report replaces the content immediately with the specified attribution.
    # Admin report is tested against a non-admin sender to ensure the immediate path.
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers={"Cookie": f"oc_session={member.cookies.get('oc_session')}"}) as ws:
            ws.send_json({"type": "send", "group_id": general["id"], "body": "Needs moderation"})
            other = _next(ws, "message")["message"]
    result = admin.post(f"/api/messages/{other['id']}/report", json={}).json()
    assert result["status"] == "moderated" and result["label"] == "Reported by @boss"
    latest = admin.get(f"/api/groups/{general['id']}/messages").json()["messages"]
    assert next(x for x in latest if x["id"] == other["id"])["moderation_label"] == "Reported by @boss"

    target = admin.post("/api/groups", json={"name": "Forward destination", "kind": "chat", "members": ["featureuser"]}).json()
    forwarded = member.post(f"/api/groups/{target['id']}/messages/forward", json={"message_id": message_id})
    assert forwarded.status_code == 200 and forwarded.json()["forwarded_from_id"] == message_id


def test_community_report_threshold_is_sixty_percent(admin):
    for username in ("postowner", "reportone", "reporttwo"):
        assert admin.post("/api/admin/users", json={"username": username, "password": PW}).status_code == 200
    group = admin.post("/api/groups", json={"name": "Report threshold", "kind": "chat",
                                            "members": ["postowner", "reportone", "reporttwo"]}).json()
    owner, owner_login = login("postowner")
    first, first_login = login("reportone")
    second, second_login = login("reporttwo")
    assert owner_login.status_code == first_login.status_code == second_login.status_code == 200
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers={"Cookie": f"oc_session={owner.cookies.get('oc_session')}"}) as ws:
            ws.send_json({"type": "send", "group_id": group["id"], "body": "Review this please"})
            message = _next(ws, "message")["message"]
    first_result = first.post(f"/api/messages/{message['id']}/report", json={}).json()
    assert first_result["status"] == "recorded" and first_result["threshold"] == 2
    second_result = second.post(f"/api/messages/{message['id']}/report", json={}).json()
    assert second_result["status"] == "moderated"
    current = first.get(f"/api/groups/{group['id']}/messages").json()["messages"]
    changed = next(x for x in current if x["id"] == message["id"])
    assert changed["moderation_label"] == "Mass report take placed"
    assert changed["body"] == ""


def test_grouped_media_download_zip_and_deleted_attachment_attribution(admin):
    group_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    png_a = b"\x89PNG\r\n\x1a\n" + b"x" * 40
    png_b = b"\x89PNG\r\n\x1a\n" + b"y" * 40
    video = b"\x00\x00\x00\x18ftypmp42" + b"z" * 40
    created = []
    for name, payload in (("one.png", png_a), ("two.png", png_b), ("three.mp4", video)):
        upload = admin.post("/api/uploads", json={"group_id": group_id, "name": name, "size": len(payload)}).json()
        assert admin.put(f"/api/uploads/{upload['id']}?offset=0", content=payload).status_code == 200
        created.append(admin.post(f"/api/uploads/{upload['id']}/complete").json())
    archive = admin.get(f"/api/messages/{created[0]['id']}/download")
    assert archive.status_code == 200 and archive.headers["content-type"].startswith("application/zip")
    import zipfile
    from io import BytesIO
    with zipfile.ZipFile(BytesIO(archive.content)) as zf:
        assert set(zf.namelist()) == {"one.png", "two.png", "three.mp4"}

    assert admin.post("/api/admin/users", json={"username": "media_owner", "password": PW}).status_code == 200
    owner, owner_login = login("media_owner")
    assert owner_login.status_code == 200
    single = owner.post("/api/uploads", json={"group_id": group_id, "name": "remove.png", "size": len(png_a)}).json()
    owner.put(f"/api/uploads/{single['id']}?offset=0", content=png_a)
    message = owner.post(f"/api/uploads/{single['id']}/complete").json()
    assert admin.delete(f"/api/messages/{message['id']}/attachment").status_code == 200
    history = admin.get(f"/api/groups/{group_id}/messages").json()["messages"]
    deleted = next(m for m in history if m["id"] == message["id"])
    assert deleted["attachment_deleted"] is True
    assert deleted["deleted_by_username"] == "boss"
    assert deleted["attachment_deletion_source"] == "user"
    assert deleted["attachment_deleted_at"] is not None


def test_missing_attachment_is_not_attributed_to_the_sender_or_guessed_user(admin):
    from app.config import FILES_DIR

    group_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    payload = b"\x89PNG\r\n\x1a\n" + b"missing-blob" * 8
    upload = admin.post("/api/uploads", json={"group_id": group_id, "name": "server-gone.png", "size": len(payload)}).json()
    assert admin.put(f"/api/uploads/{upload['id']}?offset=0", content=payload).status_code == 200
    message = admin.post(f"/api/uploads/{upload['id']}/complete").json()

    # Simulate an out-of-band deletion of the physical blob while the database
    # still contains its file record. XACIONA must not claim that the sender or
    # any other user deleted it.
    (FILES_DIR / message["file"]["id"]).unlink()
    history = admin.get(f"/api/groups/{group_id}/messages").json()["messages"]
    missing = next(m for m in history if m["id"] == message["id"])
    assert missing["attachment_deleted"] is True
    assert missing["attachment_deletion_source"] == "server_missing"
    assert missing["deleted_by_username"] is None

    # Even when the user opens the app's delete action after the blob has
    # already vanished, the click itself must not be recorded as the actor.
    second_upload = admin.post("/api/uploads", json={"group_id": group_id, "name": "already-gone.png", "size": len(payload)}).json()
    assert admin.put(f"/api/uploads/{second_upload['id']}?offset=0", content=payload).status_code == 200
    second_message = admin.post(f"/api/uploads/{second_upload['id']}/complete").json()
    (FILES_DIR / second_message["file"]["id"]).unlink()
    assert admin.delete(f"/api/messages/{second_message['id']}/attachment").status_code == 200
    history = admin.get(f"/api/groups/{group_id}/messages").json()["messages"]
    click_after_loss = next(m for m in history if m["id"] == second_message["id"])
    assert click_after_loss["attachment_deletion_source"] == "server_missing"
    assert click_after_loss["deleted_by_username"] is None


def test_legacy_attachment_attribution_migrates_and_survives_username_change(admin):
    from app.db import db, init_db

    group_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    payload = b"\x89PNG\r\n\x1a\n" + b"migration" * 8
    upload = admin.post("/api/uploads", json={"group_id": group_id, "name": "legacy.png", "size": len(payload)}).json()
    assert admin.put(f"/api/uploads/{upload['id']}?offset=0", content=payload).status_code == 200
    message = admin.post(f"/api/uploads/{upload['id']}/complete").json()
    assert admin.delete(f"/api/messages/{message['id']}/attachment").status_code == 200

    # Emulate a database written by the prior schema, where only
    # deleted_by_user_id existed. Re-running init_db applies the forward-only
    # migration and snapshots the actor username.
    with db() as c:
        c.execute(
            "UPDATE messages SET attachment_deleted_by_user_id=NULL, "
            "attachment_deleted_by_username=NULL, attachment_deleted_at=NULL, "
            "attachment_deletion_source=NULL WHERE id=?", (message["id"],))
        # A pre-ledger installation has no migration history; dropping only
        # this metadata table accurately models that legacy database state.
        c.execute("DROP TABLE IF EXISTS xaciona_schema_migrations")
    init_db()
    with db() as c:
        c.execute("UPDATE users SET username='boss_renamed' WHERE username='boss'")

    # The rename is part of this historical-attribution test, not shared state
    # for later modules. Restore the session-scoped test admin even if an
    # assertion fails so poll/account tests continue to see the stable fixture.
    try:
        history = admin.get(f"/api/groups/{group_id}/messages").json()["messages"]
        deleted = next(m for m in history if m["id"] == message["id"])
        assert deleted["attachment_deletion_source"] == "user"
        assert deleted["deleted_by_username"] == "boss"
    finally:
        with db() as c:
            c.execute("UPDATE users SET username='boss' WHERE username='boss_renamed'")


def test_message_delete_permissions_and_actor_attribution(admin):
    for username in ("msgowner", "msgviewer"):
        assert admin.post("/api/admin/users", json={"username": username, "password": PW}).status_code == 200
    owner, owner_login = login("msgowner")
    viewer, viewer_login = login("msgviewer")
    assert owner_login.status_code == viewer_login.status_code == 200
    group = admin.post("/api/groups", json={
        "name": "Message deletion permissions", "kind": "chat", "members": ["msgowner", "msgviewer"]
    }).json()

    def post_as_owner(text):
        with TestClient(app) as shared:
            with shared.websocket_connect("/ws", headers={
                "Cookie": f"oc_session={owner.cookies.get('oc_session')}"
            }) as ws:
                ws.send_json({"type": "send", "group_id": group["id"], "body": text})
                return _next(ws, "message")["message"]

    # Legacy per-viewer hide rows from older builds no longer hide messages.
    protected_message = post_as_owner("Only the sender or an admin may delete this")
    from app.db import db
    with db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO message_user_deletions (message_id,user_id,deleted_at) VALUES (?,?,?)",
            (protected_message["id"], viewer.get("/api/me").json()["id"], 1)
        )

    # A regular member cannot delete another member's message, even from their
    # own view. The message remains visible to both participants.
    denied = viewer.delete(f"/api/messages/{protected_message['id']}")
    assert denied.status_code == 403
    viewer_history = viewer.get(f"/api/groups/{group['id']}/messages").json()["messages"]
    owner_history = owner.get(f"/api/groups/{group['id']}/messages").json()["messages"]
    assert any(m["id"] == protected_message["id"] and m["body"] == "Only the sender or an admin may delete this" for m in viewer_history)
    assert any(m["id"] == protected_message["id"] for m in owner_history)

    # The message sender can delete their own message for everyone.
    own_message = post_as_owner("Remove this for everyone")
    result = owner.delete(f"/api/messages/{own_message['id']}")
    assert result.status_code == 200 and result.json()["scope"] == "everyone"
    everyone_history = admin.get(f"/api/groups/{group['id']}/messages").json()["messages"]
    tombstone = next(m for m in everyone_history if m["id"] == own_message["id"])
    assert tombstone["message_deleted"] is True
    assert tombstone["body"] == ""
    assert tombstone["message_deleted_by_username"] == "msgowner"

    # A global administrator can delete another member's message for everyone.
    admin_target = post_as_owner("Admin will remove this")
    result = admin.delete(f"/api/messages/{admin_target['id']}")
    assert result.status_code == 200 and result.json()["scope"] == "everyone"
    viewer_history = viewer.get(f"/api/groups/{group['id']}/messages").json()["messages"]
    admin_tombstone = next(m for m in viewer_history if m["id"] == admin_target["id"])
    assert admin_tombstone["message_deleted"] is True
    admin_username = admin.get("/api/me").json()["username"]
    assert admin_tombstone["message_deleted_by_username"] == admin_username
    assert admin_tombstone["message_deleted_by_user_id"] != admin_tombstone["user_id"]
    viewer_group_after = next(g for g in viewer.get("/api/groups").json() if g["id"] == group["id"])
    assert viewer_group_after["last_message"] == f"Deleted by @{admin_username}"


def test_regular_user_cannot_delete_other_users_attachment(admin):
    import base64
    assert admin.post("/api/admin/users", json={"username": "attachment_owner", "password": PW}).status_code == 200
    assert admin.post("/api/admin/users", json={"username": "attachment_viewer", "password": PW}).status_code == 200
    owner, _ = login("attachment_owner")
    viewer, _ = login("attachment_viewer")
    group = admin.post("/api/groups", json={
        "name": "Attachment delete permissions", "kind": "chat", "members": ["attachment_owner", "attachment_viewer"]
    }).json()
    png = b"\x89PNG\r\n\x1a\n" + b"attachment-payload"
    uploaded = owner.post("/api/uploads", json={"group_id": group["id"], "name": "private.png", "size": len(png)})
    assert uploaded.status_code == 200, uploaded.text
    assert owner.put(f"/api/uploads/{uploaded.json()['id']}?offset=0", content=png).status_code == 200
    completed = owner.post(f"/api/uploads/{uploaded.json()['id']}/complete")
    assert completed.status_code == 200, completed.text
    message = completed.json()
    denied = viewer.delete(f"/api/messages/{message['id']}/attachment")
    assert denied.status_code == 403
    history = viewer.get(f"/api/groups/{group['id']}/messages").json()["messages"]
    preserved = next(item for item in history if item["id"] == message["id"])
    assert preserved["file"]["name"] == "private.png"


def test_plain_text_messages_never_receive_deleted_media_placeholder(admin):
    group_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers={
            "Cookie": f"oc_session={admin.cookies.get('oc_session')}"
        }) as ws:
            ws.send_json({"type": "send", "group_id": group_id, "body": "This is only text"})
            message = _next(ws, "message")["message"]
    history = admin.get(f"/api/groups/{group_id}/messages").json()["messages"]
    text_message = next(m for m in history if m["id"] == message["id"])
    assert text_message["attachment_deleted"] is False
    assert text_message["attachment_name"] is None
    assert text_message["attachment_deletion_source"] is None


def test_moderated_message_notice_cannot_be_deleted_again(admin):
    """Moderation notices remain visible and are not eligible for another delete."""
    general = next(g for g in admin.get("/api/groups").json() if g["name"] == "General")
    assert admin.post("/api/admin/users", json={"username": "notice_member", "password": PW}).status_code == 200
    alice, login_response = login("notice_member")
    assert login_response.status_code == 200
    cookie = {"Cookie": f"oc_session={alice.cookies.get('oc_session')}"}
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie) as ws:
            ws.send_json({"type": "send", "group_id": general["id"], "body": "moderation notice test"})
            event = _next(ws, "message")
    message_id = event["message"]["id"]

    report = admin.post(f"/api/messages/{message_id}/report", json={})
    assert report.status_code == 200
    assert report.json()["status"] == "moderated"
    assert report.json()["label"].startswith("Reported by @")

    hidden = admin.delete(f"/api/messages/{message_id}")
    assert hidden.status_code == 409
    history = admin.get(f"/api/groups/{general['id']}/messages").json()
    visible_notice = next(message for message in history["messages"] if message["id"] == message_id)
    assert visible_notice["moderation_label"].startswith("Reported by @")




def test_user_directory_marks_direct_chats_unavailable_when_either_side_blocks(admin):
    assert admin.post("/api/admin/users", json={"username": "chat_block_state", "password": PW}).status_code == 200
    member, login_response = login("chat_block_state")
    assert login_response.status_code == 200
    admin_id = admin.get("/api/me").json()["id"]

    # Unblocked accounts are eligible to start a direct chat.
    before = member.get("/api/users").json()
    admin_entry = next(user for user in before if user["id"] == admin_id)
    assert admin_entry["can_start_chat"] is True

    # A block in either direction marks the pair as unavailable for both users.
    assert member.post("/api/me/blocked", json={"user_id": admin_id}).status_code == 200
    after_member = member.get("/api/users").json()
    after_admin = admin.get("/api/users").json()
    assert next(user for user in after_member if user["id"] == admin_id)["can_start_chat"] is False
    assert next(user for user in after_admin if user["id"] == member.get("/api/me").json()["id"])["can_start_chat"] is False

    # The API still remains authoritative if a client bypasses the disabled button.
    denied = admin.post("/api/dm", json={"user_id": member.get("/api/me").json()["id"]})
    assert denied.status_code == 403
