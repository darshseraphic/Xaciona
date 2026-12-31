"""Integration tests for this XACIONA subsystem."""
from __future__ import annotations

import pytest
from tests.helpers import TestClient, _FastAPITestClient, app, PW, login, _next, _test_totp_code


def _expect_policy_close(socket):
    from starlette.websockets import WebSocketDisconnect
    # A presence update queued before revocation may already be in transit.
    # No chat message may be delivered while waiting for the policy close.
    with pytest.raises(WebSocketDisconnect) as closed:
        while True:
            assert socket.receive_json()["type"] == "presence"
    assert closed.value.code == 1008


def test_active_sessions_are_owner_scoped_and_revocable(admin):
    created = admin.post("/api/admin/users", json={"username": "session_owner", "password": PW})
    assert created.status_code == 200
    first, first_login = login("session_owner")
    second, second_login = login("session_owner")
    assert first_login.status_code == second_login.status_code == 200

    rows = first.get("/api/me/sessions")
    assert rows.status_code == 200
    sessions = rows.json()
    assert len(sessions) == 2
    assert sum(bool(item["is_current"]) for item in sessions) == 1
    assert all("token_hash" not in item and "user_agent" not in item for item in sessions)
    assert all(item["session_id"] and item["device"] for item in sessions)
    assert rows.headers["cache-control"] == "no-store"

    # A session identifier belonging to a different account is deliberately
    # indistinguishable from an unknown identifier.
    foreign = admin.get("/api/me/sessions").json()[0]
    assert first.delete(f"/api/me/sessions/{foreign['session_id']}").status_code == 404

    remote = next(item for item in sessions if not item["is_current"])
    revoke = first.delete(f"/api/me/sessions/{remote['session_id']}")
    assert revoke.status_code == 200 and revoke.json()["is_current"] is False
    assert second.get("/api/me").status_code == 401
    assert first.get("/api/me").status_code == 200
    assert len(first.get("/api/me/sessions").json()) == 1


def test_revoke_other_sessions_requires_password_and_preserves_current(admin):
    assert admin.post("/api/admin/users", json={"username": "revoke_owner", "password": PW}).status_code == 200
    current, current_login = login("revoke_owner")
    remote, remote_login = login("revoke_owner")
    assert current_login.status_code == remote_login.status_code == 200
    assert current.post("/api/me/sessions/revoke-others", json={"password": "incorrect password"}).status_code == 403
    result = current.post("/api/me/sessions/revoke-others", json={"password": PW})
    assert result.status_code == 200, result.text
    assert result.json()["revoked_count"] == 1
    assert current.get("/api/me").status_code == 200
    assert remote.get("/api/me").status_code == 401
    sessions = current.get("/api/me/sessions").json()
    assert len(sessions) == 1 and sessions[0]["is_current"] is True


def test_password_change_rotates_current_session_and_revokes_others(admin):
    assert admin.post("/api/admin/users", json={"username": "rotate_owner", "password": PW}).status_code == 200
    current, current_login = login("rotate_owner")
    remote, remote_login = login("rotate_owner")
    assert current_login.status_code == remote_login.status_code == 200
    old_cookie = current.cookies.get("oc_session")
    result = current.post("/api/me/password", json={"old_password": PW, "new_password": "new strong password 123"})
    assert result.status_code == 200, result.text
    assert result.json()["session_rotated"] is True
    assert current.cookies.get("oc_session") != old_cookie
    assert current.get("/api/me").status_code == 200
    assert remote.get("/api/me").status_code == 401
    sessions = current.get("/api/me/sessions").json()
    assert len(sessions) == 1 and sessions[0]["is_current"] is True


def test_logout_revokes_websocket_session_immediately(admin):
    assert admin.post("/api/admin/users", json={"username": "ws_revoke_owner", "password": PW}).status_code == 200
    signed_in, login_response = login("ws_revoke_owner")
    assert login_response.status_code == 200
    cookie = {"Cookie": f"oc_session={signed_in.cookies.get('oc_session')}"}
    # Use one TestClient for the socket and HTTP logout so the in-memory ASGI
    # connection shares its event loop with the revocation call.
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie) as ws:
            ws.send_json({"type": "ping"})
            assert _next(ws, "pong")["type"] == "pong"
            signed_out = shared.post("/api/logout", headers=cookie)
            assert signed_out.status_code == 200
            _expect_policy_close(ws)
        assert shared.get("/api/me", headers=cookie).status_code == 401


def test_legacy_sessions_migrate_without_revoking_tokens(tmp_path, monkeypatch):
    import sqlite3
    import app.db as db_module

    legacy = db_module.SCHEMA.replace(
        """CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  session_id TEXT,
  last_seen_at INTEGER NOT NULL DEFAULT 0,
  user_agent TEXT NOT NULL DEFAULT '',
  ip_address TEXT NOT NULL DEFAULT ''
);""",
        """CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);""",
    )
    db_path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(legacy)
    conn.execute(
        "INSERT INTO users(username,display_name,password_hash,created_at) VALUES (?,?,?,?)",
        ("legacy_user", "Legacy User", "not-a-real-hash", 100),
    )
    conn.execute("INSERT INTO sessions(token_hash,user_id,created_at,expires_at) VALUES (?,?,?,?)",
                 ("preserved-token-hash", 1, 1000, 9999999999))
    conn.commit()
    conn.close()

    monkeypatch.setattr(db_module, "DB_PATH", db_path)
    monkeypatch.setattr(db_module, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(db_module, "FILES_DIR", tmp_path / "data" / "files")
    monkeypatch.setattr(db_module, "TMP_DIR", tmp_path / "data" / "tmp")
    db_module.init_db()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    migrated = conn.execute("SELECT * FROM sessions WHERE token_hash=?", ("preserved-token-hash",)).fetchone()
    conn.close()
    assert migrated is not None
    assert migrated["expires_at"] == 9999999999
    assert migrated["session_id"] and migrated["last_seen_at"] == 1000
    assert migrated["user_agent"] == "" and migrated["ip_address"] == ""


def test_revoking_one_session_closes_only_its_websocket(admin):
    from app.main import hub

    assert admin.post("/api/admin/users", json={"username": "ws_multi_device", "password": PW}).status_code == 200
    first, first_login = login("ws_multi_device")
    second, second_login = login("ws_multi_device")
    assert first_login.status_code == second_login.status_code == 200
    first_cookie = {"Cookie": f"oc_session={first.cookies.get('oc_session')}"}
    second_cookie = {"Cookie": f"oc_session={second.cookies.get('oc_session')}"}
    sessions = first.get("/api/me/sessions").json()
    remote = next(item for item in sessions if not item["is_current"])
    user_id = first.get("/api/me").json()["id"]

    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=first_cookie) as current_ws, \
             shared.websocket_connect("/ws", headers=second_cookie) as remote_ws:
            current_ws.send_json({"type": "ping"})
            remote_ws.send_json({"type": "ping"})
            assert _next(current_ws, "pong")["type"] == "pong"
            assert _next(remote_ws, "pong")["type"] == "pong"
            response = shared.delete(f"/api/me/sessions/{remote['session_id']}", headers=first_cookie)
            assert response.status_code == 200
            _expect_policy_close(remote_ws)
            # The remaining browser is still authenticated and keeps the
            # account online after the other session is revoked.
            current_ws.send_json({"type": "ping"})
            assert _next(current_ws, "pong")["type"] == "pong"
            assert user_id in hub.online_ids()
            assert shared.get("/api/me", headers=first_cookie).status_code == 200


def test_revoked_or_expired_session_cannot_use_websocket(admin):
    from app.db import db
    from app.main import now

    assert admin.post("/api/admin/users", json={"username": "ws_expiry_user", "password": PW}).status_code == 200
    client, logged_in = login("ws_expiry_user")
    assert logged_in.status_code == 200
    cookie = {"Cookie": f"oc_session={client.cookies.get('oc_session')}"}
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie) as ws:
            # Consume the initial online-presence update before changing expiry.
            _next(ws, "presence")
            with db() as conn:
                conn.execute("UPDATE sessions SET expires_at=? WHERE token_hash=(SELECT token_hash FROM sessions WHERE user_id=(SELECT id FROM users WHERE username='ws_expiry_user'))",
                             (now() - 1,))
            ws.send_json({"type": "ping"})
            _expect_policy_close(ws)
        assert shared.get("/api/me", headers=cookie).status_code == 401


def test_revoke_other_sessions_requires_fresh_totp_when_enabled(admin, monkeypatch):
    from app import main as main_module

    simulated_time = [int(main_module.now() // 30 * 30)]
    monkeypatch.setattr(main_module, "now", lambda: simulated_time[0])
    assert admin.post("/api/admin/users", json={"username": "totp_session_owner", "password": PW}).status_code == 200
    current, login_response = login("totp_session_owner")
    assert login_response.status_code == 200
    setup = current.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    base_counter = simulated_time[0] // 30
    code = main_module._totp_code(secret, base_counter)
    assert current.post("/api/me/totp/enable", json={"code": code}).status_code == 200
    remote, remote_login = login("totp_session_owner")
    assert remote_login.status_code == 200
    assert remote_login.json()["requires_2fa"] is True
    remote_code = main_module._totp_code(secret, base_counter + 1)
    assert remote.post("/api/login/2fa", json={"code": remote_code}).status_code == 200

    assert current.post("/api/me/sessions/revoke-others", json={"password": PW}).status_code == 403
    # The code used to complete the other device's login cannot be replayed.
    assert current.post("/api/me/sessions/revoke-others", json={"password": PW, "code": remote_code}).status_code == 403
    simulated_time[0] += 30
    fresh_code = main_module._totp_code(secret, simulated_time[0] // 30 + 1)
    result = current.post("/api/me/sessions/revoke-others", json={"password": PW, "code": fresh_code})
    assert result.status_code == 200, result.text
    assert result.json()["revoked_count"] == 1
    assert current.get("/api/me").status_code == 200
    assert remote.get("/api/me").status_code == 401


def test_password_rotation_closes_all_pre_rotation_websockets(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "ws_password_rotate", "password": PW}).status_code == 200
    current, current_login = login("ws_password_rotate")
    assert current_login.status_code == 200
    setup = current.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = current.post("/api/me/totp/enable", json={
        "code": _totp_code(setup.json()["secret"], now() // 30),
    })
    assert enabled.status_code == 200

    remote = TestClient(app)
    remote_login = remote.post("/api/login", json={"username": "ws_password_rotate", "password": PW})
    assert remote_login.status_code == 200 and remote_login.json().get("requires_2fa")
    remote_auth = remote.post("/api/login/2fa", json={"code": _test_totp_code(
        int(current.get("/api/me").json()["id"]))})
    assert remote_auth.status_code == 200
    current_cookie = {"Cookie": f"oc_session={current.cookies.get('oc_session')}"}
    remote_cookie = {"Cookie": f"oc_session={remote.cookies.get('oc_session')}"}

    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=current_cookie) as current_ws, \
             shared.websocket_connect("/ws", headers=remote_cookie) as remote_ws:
            _next(current_ws, "presence")
            _next(remote_ws, "presence")
            result = current.post("/api/me/password", json={
                "old_password": PW, "new_password": "rotated password 456",
            })
            assert result.status_code == 200, result.text
            for socket in (current_ws, remote_ws):
                _expect_policy_close(socket)
            assert current.get("/api/me").status_code == 200
            assert remote.get("/api/me").status_code == 401


def test_expired_session_rows_are_removed_by_cleanup(admin):
    from app.db import db
    from app.main import cleanup_expired_sessions, now

    assert admin.post("/api/admin/users", json={"username": "expired_session_cleanup", "password": PW}).status_code == 200
    client, logged_in = login("expired_session_cleanup")
    assert logged_in.status_code == 200
    token_hash = __import__("app.security", fromlist=["hash_token"]).hash_token(client.cookies.get("oc_session"))
    with db() as conn:
        conn.execute("UPDATE sessions SET expires_at=? WHERE token_hash=?", (now() - 1, token_hash))
    assert cleanup_expired_sessions() == 1
    assert client.get("/api/me").status_code == 401


def test_idle_websocket_revalidates_without_client_ping(admin, monkeypatch):
    from app import main as main_module
    from app.db import db

    monkeypatch.setattr(main_module, "WS_SESSION_REVALIDATE_SECONDS", 0.05)
    assert admin.post("/api/admin/users", json={"username": "ws_idle_revoke", "password": PW}).status_code == 200
    client, logged_in = login("ws_idle_revoke")
    assert logged_in.status_code == 200
    cookie = {"Cookie": f"oc_session={client.cookies.get('oc_session')}"}

    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=cookie) as ws:
            _next(ws, "presence")
            with db() as conn:
                conn.execute(
                    "DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username='ws_idle_revoke')"
                )
            # No ping or message is sent. The server-side timeout must still
            # notice that the session row disappeared and close this socket.
            _expect_policy_close(ws)


def test_admin_manage_accounts_and_permanently_purge_user_data(admin):
    """Admin account directory is private; deleting an account purges its content safely."""
    import uuid
    from app.config import FILES_DIR, TMP_DIR
    from app.db import db
    from app.main import store_message

    assert admin.post("/api/admin/users", json={"username": "purge_target", "password": PW}).status_code == 200
    assert admin.post("/api/admin/users", json={"username": "purge_peer", "password": PW}).status_code == 200
    target_client, target_login = login("purge_target")
    peer_client, peer_login = login("purge_peer")
    assert target_login.status_code == 200 and peer_login.status_code == 200
    target_id = target_login.json()["id"]
    peer_id = peer_login.json()["id"]
    general = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    dm = target_client.post("/api/dm", json={"user_id": peer_id}).json()

    file_id = uuid.uuid4().hex
    file_blob = b"purge-target-media"
    (FILES_DIR / file_id).write_bytes(file_blob)
    upload_id = uuid.uuid4().hex
    (TMP_DIR / upload_id).write_bytes(b"unfinished-upload")
    with db() as conn:
        conn.execute(
            "INSERT INTO files(id,group_id,uploader_id,name,size,mime,created_at) VALUES(?,?,?,?,?,?,?)",
            (file_id, general, target_id, "target.txt", len(file_blob), "text/plain", 1700000000),
        )
        own_message = store_message(conn, general, target_id, "Target's group message", file_id)
        peer_attachment_message = store_message(conn, general, peer_id, "Peer text must remain", file_id)
        dm_own = store_message(conn, dm["id"], target_id, "Target DM history")
        dm_peer = store_message(conn, dm["id"], peer_id, "Peer DM history must be erased with this DM")
        conn.execute("INSERT INTO message_reactions(message_id,user_id,emoji,created_at) VALUES(?,?,?,?)",
                     (peer_attachment_message["id"], target_id, "x", 1700000001))
        conn.execute("INSERT INTO message_stars(message_id,user_id,created_at) VALUES(?,?,?)",
                     (peer_attachment_message["id"], target_id, 1700000001))
        conn.execute("INSERT INTO message_reports(message_id,user_id,created_at) VALUES(?,?,?)",
                     (peer_attachment_message["id"], target_id, 1700000001))
        conn.execute("INSERT INTO uploads(id,user_id,group_id,name,size,received,created_at) VALUES(?,?,?,?,?,?,?)",
                     (upload_id, target_id, general, "unfinished.bin", 16, 2, 1700000000))

    directory = admin.get("/api/admin/accounts")
    assert directory.status_code == 200
    row = next(item for item in directory.json() if item["id"] == target_id)
    assert row["username"] == "purge_target"
    assert row["files_uploaded"] == 1 and row["messages_authored"] == 2
    assert row["activity"] in {"online", "offline"}
    assert target_client.get("/api/admin/accounts").status_code == 403
    assert target_client.request("DELETE", f"/api/admin/accounts/{target_id}", json={
        "confirmation": "DELETE @purge_target", "password": PW,
    }).status_code == 403

    self_id = admin.get("/api/me").json()["id"]
    self_delete = admin.request("DELETE", f"/api/admin/accounts/{self_id}", json={
        "confirmation": "DELETE @boss", "password": PW,
    })
    assert self_delete.status_code == 400

    bad_confirm = admin.request("DELETE", f"/api/admin/accounts/{target_id}", json={
        "confirmation": "DELETE", "password": PW,
    })
    assert bad_confirm.status_code == 422
    assert admin.get(f"/api/users").status_code == 200

    response = admin.request("DELETE", f"/api/admin/accounts/{target_id}", json={
        "confirmation": "DELETE @purge_target", "password": PW,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["username"] == "purge_target"
    assert result["files_deleted"] >= 1
    assert result["messages_deleted"] >= 3
    assert result["direct_conversations_deleted"] == 1

    with db() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE id=?", (target_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM sessions WHERE user_id=?", (target_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM messages WHERE user_id=?", (target_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM files WHERE uploader_id=?", (target_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM uploads WHERE user_id=?", (target_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM members WHERE user_id=?", (target_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM groups WHERE id=?", (dm["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM messages WHERE id=?", (dm_peer["id"],)).fetchone() is None
        retained = conn.execute("SELECT body,file_id,attachment_name,attachment_mime,attachment_deletion_source "
                                 "FROM messages WHERE id=?", (peer_attachment_message["id"],)).fetchone()
        assert retained and retained["body"] == "Peer text must remain" and retained["file_id"] is None
        assert retained["attachment_name"] == "target.txt"
        assert retained["attachment_deletion_source"] == "server_missing"
        assert conn.execute("SELECT 1 FROM message_reactions WHERE message_id=? AND user_id=?",
                            (peer_attachment_message["id"], target_id)).fetchone() is None
        assert conn.execute("SELECT 1 FROM message_stars WHERE message_id=? AND user_id=?",
                            (peer_attachment_message["id"], target_id)).fetchone() is None
        assert conn.execute("SELECT 1 FROM message_reports WHERE message_id=? AND user_id=?",
                            (peer_attachment_message["id"], target_id)).fetchone() is None

    assert not (FILES_DIR / file_id).exists()
    assert not (TMP_DIR / upload_id).exists()
    assert target_client.get("/api/me").status_code == 401
    peer_groups = peer_client.get("/api/groups").json()
    assert all(group["id"] != dm["id"] for group in peer_groups)
    peer_history = peer_client.get(f"/api/groups/{general}/messages").json()["messages"]
    retained_message = next(message for message in peer_history if message["id"] == peer_attachment_message["id"])
    assert retained_message["body"] == "Peer text must remain"
    assert retained_message["attachment_deleted"] is True
    assert retained_message["attachment_deletion_source"] == "server_missing"
    assert all(message["id"] != own_message["id"] for message in peer_history)
    assert all(item["username"] != "purge_target" for item in admin.get("/api/admin/accounts").json())


