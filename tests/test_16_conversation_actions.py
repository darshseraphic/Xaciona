"""Regression tests for per-user conversation actions and mobile navigation."""
from __future__ import annotations

import re
import uuid

from app.db import db
from tests.helpers import TestClient, app, login, PW


def _new_member(admin, prefix: str = "chat_action"):
    username = f"{prefix}_{uuid.uuid4().hex[:9]}"
    created = admin.post("/api/admin/users", json={"username": username, "password": PW})
    assert created.status_code == 200, created.text
    client, response = login(username)
    assert response.status_code == 200, response.text
    return username, client, int(created.json()["id"])


def _create_group(admin_id: int, member_ids: list[int], name_prefix: str = "Actions") -> int:
    name = f"{name_prefix} {uuid.uuid4().hex[:8]}"
    with db() as conn:
        group_id = conn.execute(
            "INSERT INTO groups(name,kind,created_by,created_at) VALUES(?,?,?,?)",
            (name, "chat", admin_id, 1_800_000_000),
        ).lastrowid
        conn.execute("INSERT INTO members(group_id,user_id,role) VALUES(?,?, 'admin')", (group_id, admin_id))
        for uid in member_ids:
            conn.execute("INSERT OR IGNORE INTO members(group_id,user_id,role) VALUES(?,?, 'member')", (group_id, uid))
    return int(group_id)


def _insert_message(group_id: int, sender_id: int, body: str = "action test message") -> int:
    with db() as conn:
        return int(conn.execute(
            "INSERT INTO messages(group_id,user_id,body,created_at) VALUES(?,?,?,?)",
            (group_id, sender_id, body, 1_800_000_100),
        ).lastrowid)


def test_archive_favorite_unread_and_archive_badge_are_per_user(admin):
    admin_user = admin.get("/api/me").json()
    username, member, member_id = _new_member(admin, "archive_member")
    groups = member.get("/api/groups").json()
    general_id = next(row["id"] for row in groups if row["name"] == "General")

    assert member.post(f"/api/groups/{general_id}/archive").status_code == 200
    active_ids = {row["id"] for row in member.get("/api/groups").json()}
    archived = member.get("/api/groups?archived=true").json()
    assert general_id not in active_ids
    assert any(row["id"] == general_id and row["archived"] for row in archived)

    # Archiving is user-specific; it does not hide the conversation for the admin.
    assert any(row["id"] == general_id for row in admin.get("/api/groups").json())

    assert member.post(f"/api/groups/{general_id}/favorite").status_code == 200
    assert any(row["id"] == general_id and row["is_favorite"] for row in member.get("/api/groups?archived=true").json())

    # Seed a read marker, then create an incoming message while the chat is archived.
    assert member.post(f"/api/groups/{general_id}/read").status_code == 200
    _insert_message(general_id, int(admin_user["id"]), "unread archived notification")
    assert member.post(f"/api/groups/{general_id}/unread").status_code == 200
    archived_row = next(row for row in member.get("/api/groups?archived=true").json() if row["id"] == general_id)
    assert archived_row["unread_count"] >= 1

    assert member.delete(f"/api/groups/{general_id}/archive").status_code == 200
    assert any(row["id"] == general_id for row in member.get("/api/groups").json())
    member.close()


def test_pin_limit_is_four_and_unpin_frees_a_slot(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    _username, member, member_id = _new_member(admin, "pin_member")
    group_ids = [_create_group(admin_id, [member_id], "Pin cap") for _ in range(5)]
    try:
        member.get("/api/groups").raise_for_status()
        for gid in group_ids[:4]:
            response = member.post(f"/api/groups/{gid}/pin")
            assert response.status_code == 200, response.text
        assert member.post(f"/api/groups/{group_ids[4]}/pin").status_code == 409
        assert member.delete(f"/api/groups/{group_ids[0]}/pin").status_code == 200
        assert member.post(f"/api/groups/{group_ids[4]}/pin").status_code == 200
        pinned = [row for row in member.get("/api/groups").json() if row.get("pinned_at")]
        assert len(pinned) == 4
    finally:
        with db() as conn:
            conn.execute("DELETE FROM groups WHERE id IN ({})".format(",".join("?" for _ in group_ids)), group_ids)
        member.close()


def test_mark_unread_and_read_toggle_conversation_state(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    _username, member, member_id = _new_member(admin, "unread_member")
    gid = _create_group(admin_id, [member_id], "Unread")
    try:
        member.get("/api/groups").raise_for_status()
        _insert_message(gid, admin_id)
        assert member.post(f"/api/groups/{gid}/unread").status_code == 200
        row = next(row for row in member.get("/api/groups").json() if row["id"] == gid)
        assert row["unread_count"] >= 1
        assert member.post(f"/api/groups/{gid}/read").status_code == 200
        row = next(row for row in member.get("/api/groups").json() if row["id"] == gid)
        assert row["unread_count"] == 0
    finally:
        with db() as conn:
            conn.execute("DELETE FROM groups WHERE id=?", (gid,))
        member.close()


def test_clear_chat_is_local_for_member_and_preserves_other_members_history(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    _username, member, member_id = _new_member(admin, "clear_member")
    groups = member.get("/api/groups").json()
    gid = next(row["id"] for row in groups if row["name"] == "General")
    message_id = _insert_message(gid, admin_id, "should clear only for one member")
    try:
        response = member.post(f"/api/groups/{gid}/clear", json={})
        assert response.status_code == 200, response.text
        assert response.json()["scope"] == "self"
        member_ids = {row["id"] for row in member.get(f"/api/groups/{gid}/messages").json()["messages"]}
        admin_ids = {row["id"] for row in admin.get(f"/api/groups/{gid}/messages").json()["messages"]}
        assert message_id not in member_ids
        assert message_id in admin_ids
    finally:
        with db() as conn:
            conn.execute("DELETE FROM messages WHERE id=?", (message_id,))
        member.close()


def test_delete_chat_is_local_and_removes_history_from_that_user_only(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    _username, member, member_id = _new_member(admin, "delete_member")
    groups = member.get("/api/groups").json()
    gid = next(row["id"] for row in groups if row["name"] == "General")
    message_id = _insert_message(gid, admin_id, "locally hidden message")
    try:
        response = member.delete(f"/api/groups/{gid}/local")
        assert response.status_code == 200, response.text
        assert all(row["id"] != gid for row in member.get("/api/groups").json())
        assert member.get(f"/api/groups/{gid}/messages").status_code == 404
        other_history = admin.get(f"/api/groups/{gid}/messages")
        assert other_history.status_code == 200
        assert message_id in {row["id"] for row in other_history.json()["messages"]}
    finally:
        with db() as conn:
            conn.execute("DELETE FROM messages WHERE id=?", (message_id,))
        member.close()


def test_exit_group_is_hidden_from_members_and_visible_only_to_group_admins(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    _username, leaver, leaver_id = _new_member(admin, "leaver")
    _other_username, ordinary_member, other_id = _new_member(admin, "remaining")
    gid = _create_group(admin_id, [leaver_id, other_id], "Exit visibility")
    try:
        assert any(row["id"] == gid for row in leaver.get("/api/groups").json())
        response = leaver.post(f"/api/groups/{gid}/exit", json={})
        assert response.status_code == 200, response.text
        assert all(row["id"] != gid for row in leaver.get("/api/groups").json())
        events = admin.get(f"/api/groups/{gid}/member-events")
        assert events.status_code == 200, events.text
        assert any(row["event_type"] == "member_left" and row["username_snapshot"] == _username for row in events.json())
        assert ordinary_member.get(f"/api/groups/{gid}/member-events").status_code == 403
        assert any(row["id"] == gid for row in ordinary_member.get("/api/groups").json())
    finally:
        with db() as conn:
            conn.execute("DELETE FROM groups WHERE id=?", (gid,))
        leaver.close()
        ordinary_member.close()


def test_global_admin_clear_requires_step_up_verification(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    gid = _create_group(admin_id, [], "Admin clear").__int__()
    message_id = _insert_message(gid, admin_id, "must survive failed step-up")
    try:
        response = admin.post(f"/api/groups/{gid}/clear", json={})
        assert response.status_code == 403
        with db() as conn:
            assert conn.execute("SELECT 1 FROM messages WHERE id=?", (message_id,)).fetchone()
    finally:
        with db() as conn:
            conn.execute("DELETE FROM groups WHERE id=?", (gid,))


def test_mobile_bottom_navigation_uses_five_equal_columns_and_chat_actions_are_wired():
    with TestClient(app) as client:
        page = client.get("/").text
        shell = client.get("/static/app-shell.js?v=chat-actions-2026-12-06-r6").text
        responsive = client.get("/static/style-workspace-responsive.css?v=media-capsule-filters-2026-12-06-r1").text
    assert "grid-template-columns: repeat(5, minmax(0, 1fr))" in responsive
    assert ".app > .app-nav { display: none !important; }" in responsive
    assert ".app > .app-mobile-nav {" in responsive
    assert 'class: "app-mobile-nav"' in shell
    assert all(f'id: "mnav-{name}"' in shell for name in ("messages", "calls", "groups", "media", "profile"))
    assert 'id: "nav-archive"' in shell and "archive-unread-indicator" in shell
    assert "oncontextmenu" in shell and "onpointerdown" in shell
    for label in ("Archive chat", "Pin chat", "Unpin chat", "Mark as unread", "Add to favourites", "Clear chat", "Delete chat", "Exit group"):
        assert label in shell
    # The responsive stylesheet version is cache-busted independently of the
    # feature name; assert that the homepage links a versioned asset instead of
    # pinning the test to an obsolete query-string value.
    assert re.search(
        r'<link\b[^>]*href="/static/style-workspace-responsive\.css\?v=[^"]+"[^>]*>',
        page,
    )


def test_group_admin_can_clear_for_everyone_only_after_password_step_up(admin):
    admin_id = int(admin.get("/api/me").json()["id"])
    _admin_username, group_admin, group_admin_id = _new_member(admin, "group_admin")
    _member_username, other_member, other_member_id = _new_member(admin, "clear_target")
    gid = _create_group(admin_id, [group_admin_id, other_member_id], "Group admin clear")
    message_id = _insert_message(gid, admin_id, "group admin global clear target")
    try:
        with db() as conn:
            conn.execute("UPDATE members SET role='admin' WHERE group_id=? AND user_id=?", (gid, group_admin_id))
        scope = f"admin.group.clear:{gid}"
        # The group admin must not get a grant for a different group or without membership.
        denied_scope = group_admin.post("/api/me/security/verify", json={
            "password": PW, "action_scope": f"admin.group.clear:{gid + 9999}"
        })
        assert denied_scope.status_code == 400
        grant_response = group_admin.post("/api/me/security/verify", json={"password": PW, "action_scope": scope})
        assert grant_response.status_code == 200, grant_response.text
        grant = grant_response.json()["grant"]
        blocked_without_grant = group_admin.post(f"/api/groups/{gid}/clear", json={})
        assert blocked_without_grant.status_code == 403
        cleared = group_admin.post(f"/api/groups/{gid}/clear", json={}, headers={"X-Xaciona-Step-Up": grant})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["scope"] == "everyone"
        assert other_member.get(f"/api/groups/{gid}/messages").json()["messages"] == []
        assert group_admin.get(f"/api/groups/{gid}/messages").json()["messages"] == []
        with db() as conn:
            assert conn.execute("SELECT 1 FROM messages WHERE id=?", (message_id,)).fetchone() is None
    finally:
        with db() as conn:
            conn.execute("DELETE FROM groups WHERE id=?", (gid,))
        group_admin.close()
        other_member.close()
