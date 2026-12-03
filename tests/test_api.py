"""End-to-end checks for login, permissions, live chat and file sharing."""
import os
import tempfile

import pytest

os.environ["OFFICECHAT_DATA"] = tempfile.mkdtemp(prefix="xaciona-test-")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

PW = "correct horse battery"


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as c:
        assert c.get("/api/setup-status").json() == {"needs_setup": True}
        r = c.post("/api/setup", json={"username": "boss", "password": PW, "display_name": "The Boss"})
        assert r.status_code == 200 and r.json()["is_admin"]
        assert c.post("/api/setup", json={"username": "x" * 5, "password": PW}).status_code == 409
        yield c


def login(username, password=PW):
    c = TestClient(app)
    r = c.post("/api/login", json={"username": username, "password": password})
    return c, r


def test_users_groups_and_roles(admin):
    for name in ("alice", "bob"):
        assert admin.post("/api/admin/users", json={"username": name, "password": PW}).status_code == 200
    assert admin.post("/api/admin/users", json={"username": "alice", "password": PW}).status_code == 409
    assert admin.post("/api/admin/users", json={"username": "short", "password": "123"}).status_code == 422

    alice, r = login("alice")
    assert r.status_code == 200
    assert alice.post("/api/admin/users", json={"username": "evil", "password": PW}).status_code == 403
    assert alice.post("/api/groups", json={"name": "Nope"}).status_code == 403

    # everyone starts in General
    assert [g["name"] for g in alice.get("/api/groups").json()] == ["General"]

    # announcement channel: alice is a reader, boss is the only poster
    g = admin.post("/api/groups", json={"name": "Notices", "kind": "announcement", "members": ["alice"]}).json()
    assert g["can_post"] is True
    alice_groups = {x["name"]: x for x in alice.get("/api/groups").json()}
    assert alice_groups["Notices"]["can_post"] is False

    # bob isn't a member: the group must look like it doesn't exist
    bob, _ = login("bob")
    assert bob.get(f"/api/groups/{g['id']}/messages").status_code == 404
    assert bob.get(f"/api/groups/{g['id']}/members").status_code == 404


def test_login_failures_and_lockout(admin):
    c, r = login("alice", "wrong password")
    assert r.status_code == 401
    c, r = login("nobody", "whatever12")
    assert r.status_code == 401
    codes = [login("carol", "bad-password")[1].status_code for _ in range(6)]
    assert codes[-1] == 429


def _next(ws, *types):
    """Read events until one of the wanted types arrives (presence updates are skipped)."""
    while True:
        ev = ws.receive_json()
        if ev["type"] in types:
            return ev


def test_live_chat_permissions(admin):
    groups = {x["name"]: x for x in admin.get("/api/groups").json()}
    general, notices = groups["General"]["id"], groups["Notices"]["id"]
    alice, _ = login("alice")
    boss, _ = login("boss")
    cookie = lambda c: {"Cookie": f"oc_session={c.cookies.get('oc_session')}"}

    # One client for both sockets, like a real server where all sockets share one event loop.
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie(alice)) as a_ws, \
             shared.websocket_connect("/ws", headers=cookie(boss)) as b_ws:
            a_ws.send_json({"type": "send", "group_id": general, "body": "hello team"})
            assert _next(b_ws, "message")["message"]["body"] == "hello team"
            assert _next(a_ws, "message")["message"]["body"] == "hello team"   # sender sees her own message too

            a_ws.send_json({"type": "send", "group_id": notices, "body": "I should not be able to post"})
            ev = _next(a_ws, "error", "message")
            assert ev["type"] == "error" and "admins" in ev["message"]

            b_ws.send_json({"type": "send", "group_id": notices, "body": "Office closed Friday"})
            assert _next(a_ws, "message")["message"]["body"] == "Office closed Friday"

        # Sidebar summaries expose the most recent message for each conversation.
        summaries = {g["id"]: g for g in admin.get("/api/groups").json()}
        assert summaries[notices]["last_message"] == "Office closed Friday"

        # a browser without a session can't connect at all
        with pytest.raises(Exception):
            with shared.websocket_connect("/ws"):
                pass

    hist = alice.get(f"/api/groups/{general}/messages").json()
    assert [m["body"] for m in hist["messages"]] == ["hello team"]


def test_resumable_upload_and_download(admin):
    general = admin.get("/api/groups").json()[0]["id"]
    payload = os.urandom(300_000)
    up = admin.post("/api/uploads", json={"group_id": general, "name": "../../report.bin", "size": len(payload)}).json()
    r = admin.put(f"/api/uploads/{up['id']}?offset=0", content=payload[:100_000])
    assert r.json()["received"] == 100_000
    # wrong offset -> server tells the client where to resume
    r = admin.put(f"/api/uploads/{up['id']}?offset=0", content=payload[:10])
    assert r.status_code == 409 and r.json()["received"] == 100_000
    assert admin.get(f"/api/uploads/{up['id']}").json()["received"] == 100_000
    assert admin.post(f"/api/uploads/{up['id']}/complete").status_code == 409   # not finished
    admin.put(f"/api/uploads/{up['id']}?offset=100000", content=payload[100_000:])
    msg = admin.post(f"/api/uploads/{up['id']}/complete").json()
    assert msg["file"]["name"] == "report.bin"                                  # path stripped

    d = admin.get(f"/api/files/{msg['file']['id']}")
    assert d.content == payload and "attachment" in d.headers["content-disposition"]
    assert admin.get(f"/api/files/{msg['file']['id']}", headers={"Range": "bytes=0-9"}).content == payload[:10]

    alice, _ = login("alice")
    assert alice.get(f"/api/files/{msg['file']['id']}").status_code == 200      # alice is in General
    notices = [g for g in admin.get("/api/groups").json() if g["name"] == "Notices"][0]["id"]
    bob, _ = login("bob")
    up2 = admin.post("/api/uploads", json={"group_id": notices, "name": "n.txt", "size": 1}).json()
    admin.put(f"/api/uploads/{up2['id']}?offset=0", content=b"x")
    m2 = admin.post(f"/api/uploads/{up2['id']}/complete").json()
    assert bob.get(f"/api/files/{m2['file']['id']}").status_code == 404         # bob isn't in Notices
    assert alice.post("/api/uploads", json={"group_id": notices, "name": "a", "size": 1}).status_code == 403


def test_dm_and_deactivate(admin):
    users = {u["username"]: u["id"] for u in admin.get("/api/users").json()}
    alice, _ = login("alice")
    dm = alice.post("/api/dm", json={"user_id": users["bob"]}).json()
    assert dm["kind"] == "dm" and dm["title"] == "bob"
    assert alice.post("/api/dm", json={"user_id": users["bob"]}).json()["id"] == dm["id"]
    bob, _ = login("bob")
    assert any(g["id"] == dm["id"] for g in bob.get("/api/groups").json())

    assert admin.patch(f"/api/admin/users/{users['bob']}", json={"is_active": False}).status_code == 200
    assert bob.get("/api/me").status_code == 401
    assert login("bob")[1].status_code == 401
    assert admin.patch(f"/api/admin/users/{users['boss']}", json={"is_active": False}).status_code == 400


def test_cross_origin_write_blocked(admin):
    r = admin.post("/api/logout", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert admin.get("/api/me").status_code == 200


def test_profile_avatar_limit_accepts_more_than_one_megabyte():
    # The server must allow the new 30 MB profile-image limit (rather than the old 1 MB cap).
    import base64
    from app.main import parse_profile_avatar

    raw = b"\x89PNG\r\n\x1a\n" + (b"x" * (1024 * 1024 + 32))
    data_url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    mime, stored = parse_profile_avatar(data_url)
    assert mime == "image/png"
    assert stored == raw


def test_public_signup_profile_and_avatar(admin):
    # Standard public registration stores the display profile and never grants admin.
    import base64
    username = "newperson"
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" +
           b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00" +
           b"\x1f\x15\xc4\x89" + b"\x00\x00\x00\x0bIDATx\x9cc````\x00\x00\x00\x05\x00\x01" +
           b"\xa5\xf6\x1e\x00" + b"\x00\x00\x00\x00IEND\xaeB`\x82")
    data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    r = admin.post("/api/signup", json={
        "username": username, "password": PW, "confirm_password": PW,
        "display_name": "New Person", "bio": "Hello there", "avatar_data": data_url,
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["username"] == username
    assert data["display_name"] == "New Person"
    assert data["bio"] == "Hello there"
    assert data["is_admin"] is False
    assert data["avatar_url"] == f"/api/users/{data['id']}/avatar"
    image = admin.get(data["avatar_url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.content == png

    # Message payloads in both DM and group conversations include the sender's
    # profile image URL, so the chat UI can render the avatar beside each row.
    from app.db import db
    from app.main import store_message
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    with db() as conn:
        store_message(conn, general_id, data["id"], "Avatar in group")
    history = admin.get(f"/api/groups/{general_id}/messages").json()["messages"]
    assert history[-1]["avatar_url"] == data["avatar_url"]

    # Regression: a DM recipient and the sender must both receive a usable
    # avatar URL in message history, and both authenticated sessions can fetch it.
    peer_client = admin  # /api/signup above signed this client in as the new user
    boss_client, boss_login = login("boss")
    assert boss_login.status_code == 200
    dm = boss_client.post("/api/dm", json={"user_id": data["id"]}).json()
    assert dm["kind"] == "dm"
    with db() as conn:
        store_message(conn, dm["id"], data["id"], "Avatar visible in the DM")
    for participant in (boss_client, peer_client):
        dm_history = participant.get(f"/api/groups/{dm['id']}/messages").json()["messages"]
        assert dm_history[-1]["avatar_url"] == data["avatar_url"]
        avatar_response = participant.get(dm_history[-1]["avatar_url"])
        assert avatar_response.status_code == 200
        assert avatar_response.content == png
        assert avatar_response.headers["cache-control"] == "private, no-store"

    # Realtime DM events must carry the exact same avatar metadata as history.
    cookie = lambda client: {"Cookie": f"oc_session={client.cookies.get('oc_session')}"}
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie(boss_client)) as recipient_ws, \
             shared.websocket_connect("/ws", headers=cookie(peer_client)) as sender_ws:
            sender_ws.send_json({"type": "send", "group_id": dm["id"], "body": "Realtime avatar check"})
            event = _next(recipient_ws, "message")
            assert event["message"]["avatar_url"] == data["avatar_url"]

    duplicate = admin.post("/api/signup", json={
        "username": username, "password": PW, "confirm_password": PW, "display_name": "Another"
    })
    assert duplicate.status_code == 409
    too_long = admin.post("/api/signup", json={
        "username": "namecheck", "password": PW, "confirm_password": PW, "display_name": "A name that is way too long"
    })
    assert too_long.status_code == 422


def test_profile_privacy_activity_username_cooldown_and_blocking(admin):
    boss, _ = login("boss")
    for name in ("privacy_a", "privacy_b", "privacy_c"):
        response = boss.post("/api/admin/users", json={"username": name, "password": PW, "display_name": name.title()})
        assert response.status_code == 200, response.text
    a, _ = login("privacy_a")
    b, _ = login("privacy_b")
    c, _ = login("privacy_c")
    ids = {u["username"]: u["id"] for u in boss.get("/api/users").json()}

    # A direct chat makes the two people contacts for privacy purposes.
    assert a.post("/api/dm", json={"user_id": ids["privacy_b"]}).status_code == 200
    assert a.patch("/api/me/profile", json={"display_name": "Privacy A", "bio": "Just for contacts", "username": "privacy_a_new"}).status_code == 200
    settings = a.get("/api/me/settings").json()
    assert settings["profile"]["username"] == "privacy_a_new"
    assert settings["username_change_after"] is not None
    assert a.patch("/api/me/profile", json={"username": "privacy_a_again"}).status_code == 429

    assert a.patch("/api/me/privacy", json={
        "about_visibility": "contacts", "activity_visibility": "nobody", "show_activity": True
    }).status_code == 200
    b_users = {u["id"]: u for u in b.get("/api/users").json()}
    c_users = {u["id"]: u for u in c.get("/api/users").json()}
    assert b_users[ids["privacy_a"]]["bio"] == "Just for contacts"
    assert c_users[ids["privacy_a"]]["bio"] == ""

    from app.main import visible_online_ids
    assert ids["privacy_a"] not in visible_online_ids(ids["privacy_b"], [ids["privacy_a"], ids["privacy_b"]])
    assert a.patch("/api/me/privacy", json={"show_activity": False}).status_code == 200
    assert visible_online_ids(ids["privacy_a"], [ids["privacy_a"], ids["privacy_b"]]) == []

    assert a.post("/api/me/blocked", json={"user_id": ids["privacy_b"]}).status_code == 200
    assert a.get("/api/me/blocked").json()[0]["id"] == ids["privacy_b"]
    assert b.post("/api/dm", json={"user_id": ids["privacy_a"]}).status_code == 403
    assert a.delete(f"/api/me/blocked/{ids['privacy_b']}").status_code == 200
    assert a.post("/api/dm", json={"user_id": ids["privacy_b"]}).status_code == 200


def test_avatar_privacy_and_contacts_except(admin):
    import base64
    boss, _ = login("boss")
    for name in ("profile_owner", "profile_contact", "profile_other"):
        assert boss.post("/api/admin/users", json={"username": name, "password": PW, "display_name": name}).status_code == 200
    owner, _ = login("profile_owner")
    contact, _ = login("profile_contact")
    other, _ = login("profile_other")
    ids = {u["username"]: u["id"] for u in boss.get("/api/users").json()}
    assert owner.post("/api/dm", json={"user_id": ids["profile_contact"]}).status_code == 200
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" +
           b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00" +
           b"\x1f\x15\xc4\x89" + b"\x00\x00\x00\x0bIDATx\x9cc````\x00\x00\x00\x05\x00\x01" +
           b"\xa5\xf6\x1e\x00" + b"\x00\x00\x00\x00IEND\xaeB`\x82")
    data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    updated = owner.patch("/api/me/profile", json={"avatar_data": data_url, "bio": "hello contacts"})
    assert updated.status_code == 200, updated.text
    avatar_url = updated.json()["avatar_url"]
    assert avatar_url

    assert owner.patch("/api/me/privacy", json={"avatar_visibility": "nobody", "about_visibility": "except",
                                                   "exceptions": {"about_visibility": [ids["profile_contact"]]}}).status_code == 200
    assert owner.get(avatar_url).status_code == 200
    assert contact.get(avatar_url).status_code == 404
    assert other.get(avatar_url).status_code == 404
    contact_rows = {u["id"]: u for u in contact.get("/api/users").json()}
    other_rows = {u["id"]: u for u in other.get("/api/users").json()}
    assert contact_rows[ids["profile_owner"]]["bio"] == ""
    assert other_rows[ids["profile_owner"]]["bio"] == ""

    assert owner.patch("/api/me/privacy", json={"avatar_visibility": "contacts", "about_visibility": "contacts"}).status_code == 200
    assert contact.get(avatar_url).status_code == 200
    assert other.get(avatar_url).status_code == 404
    contact_rows = {u["id"]: u for u in contact.get("/api/users").json()}
    assert contact_rows[ids["profile_owner"]]["bio"] == "hello contacts"


def test_disappearing_message_default_applies_to_new_dms_and_both_participants(admin):
    from app.db import db
    from app.main import now, store_message

    boss, boss_login = login("boss")
    assert boss_login.status_code == 200
    for name in ("timer_a", "timer_b", "timer_c"):
        assert boss.post("/api/admin/users", json={"username": name, "password": PW}).status_code == 200
    a, _ = login("timer_a")
    b, _ = login("timer_b")
    c, _ = login("timer_c")
    ids = {u["username"]: u["id"] for u in boss.get("/api/users").json()}

    # A DM that already exists must keep its original Off value when the default changes.
    existing = a.post("/api/dm", json={"user_id": ids["timer_b"]}).json()
    assert existing["disappearing_seconds"] == 0
    with db() as conn:
        permanent = store_message(conn, existing["id"], ids["timer_a"], "This one stays")
    assert permanent["expires_at"] is None
    assert a.patch("/api/me/privacy", json={"default_disappearing_seconds": 86400}).status_code == 200
    assert a.get("/api/me/settings").json()["privacy"]["default_disappearing_seconds"] == 86400
    assert a.patch("/api/me/privacy", json={"default_disappearing_seconds": 123}).status_code == 422
    assert a.post("/api/dm", json={"user_id": ids["timer_b"]}).json()["disappearing_seconds"] == 0

    # A newly-created DM takes the opener's default; the peer does not need to opt in.
    new_dm = a.post("/api/dm", json={"user_id": ids["timer_c"]}).json()
    assert new_dm["disappearing_seconds"] == 86400
    with db() as conn:
        sent = store_message(conn, new_dm["id"], ids["timer_a"], "This disappears for both people")
    assert sent["expires_at"] is not None
    assert abs(sent["expires_at"] - (now() + 86400)) <= 1
    peer_history = c.get(f"/api/groups/{new_dm['id']}/messages").json()["messages"]
    assert peer_history[-1]["body"] == "This disappears for both people"
    # Expiry removes it from both users' visible history without deleting the database row.
    with db() as conn:
        conn.execute("UPDATE messages SET expires_at=? WHERE id=?", (now() - 1, sent["id"]))
        assert conn.execute("SELECT 1 FROM messages WHERE id=?", (sent["id"],)).fetchone()
    assert a.get(f"/api/groups/{new_dm['id']}/messages").json()["messages"] == []
    assert c.get(f"/api/groups/{new_dm['id']}/messages").json()["messages"] == []


def test_account_delete_and_timed_deactivation(admin):
    from app.db import db
    from app.main import now

    boss, boss_login = login("boss")
    assert boss_login.status_code == 200
    assert boss.post("/api/admin/users", json={"username": "delete_target", "password": PW}).status_code == 200
    deleter, _ = login("delete_target")
    assert deleter.post("/api/me/delete", json={"password": PW, "confirmation": "no"}).status_code == 422
    assert deleter.post("/api/me/delete", json={"password": "wrong password", "confirmation": "DELETE"}).status_code == 403
    deleted = deleter.post("/api/me/delete", json={"password": PW, "confirmation": "DELETE"})
    assert deleted.status_code == 200, deleted.text
    assert deleter.get("/api/me").status_code == 401
    assert login("delete_target")[1].status_code == 401

    assert boss.post("/api/admin/users", json={"username": "pause_target", "password": PW}).status_code == 200
    paused, _ = login("pause_target")
    result = paused.post("/api/me/deactivate", json={"period": "7_days", "password": PW})
    assert result.status_code == 200, result.text
    assert paused.get("/api/me").status_code == 401
    assert login("pause_target")[1].status_code == 403
    with db() as conn:
        uid = conn.execute("SELECT id FROM users WHERE username='pause_target'").fetchone()[0]
        conn.execute("UPDATE users SET deactivated_until=? WHERE id=?", (now() - 1, uid))
    reactivated, login_result = login("pause_target")
    assert login_result.status_code == 200
    assert reactivated.get("/api/me").status_code == 200

    assert boss.post("/api/admin/users", json={"username": "custom_pause", "password": PW}).status_code == 200
    custom_client, _ = login("custom_pause")
    custom_until = now() + 3 * 86400
    custom = custom_client.post("/api/me/deactivate", json={
        "period": "custom", "custom_until": custom_until, "password": PW,
    })
    assert custom.status_code == 200, custom.text
    assert custom.json()["deactivated_until"] == custom_until
