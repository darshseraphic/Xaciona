"""End-to-end checks for login, permissions, live chat and file sharing."""
import os
import tempfile

import pytest

os.environ["OFFICECHAT_DATA"] = tempfile.mkdtemp(prefix="xaciona-test-")

from fastapi.testclient import TestClient as _FastAPITestClient  # noqa: E402

from app.main import app  # noqa: E402

PW = "correct horse battery"


def _layer4_scope(method: str, path: str) -> str | None:
    method, path = method.upper(), path.split("?", 1)[0]
    exact = {
        ("POST", "/api/me/password"): "account.password.change",
        ("POST", "/api/me/delete"): "account.delete",
        ("POST", "/api/me/deactivate"): "account.deactivate",
        ("POST", "/api/me/sessions/revoke-others"): "account.sessions.revoke_others",
        ("POST", "/api/me/totp/disable"): "account.totp.disable",
        ("POST", "/api/me/totp/recovery-codes/regenerate"): "account.totp.recovery.regenerate",
        ("POST", "/api/admin/users"): "admin.account.create",
        ("POST", "/api/admin/server/settings"): "admin.server.settings.update",
        ("PATCH", "/api/admin/server/settings"): "admin.server.settings.update",
        ("POST", "/api/groups"): "admin.group.create",
    }
    if (method, path) in exact:
        return exact[(method, path)]
    import re
    patterns = (
        (r"/api/admin/join-requests/(\d+)/decision", "admin.join_request.decide"),
        (r"/api/admin/accounts/(\d+)", "admin.account.delete"),
        (r"/api/admin/users/(\d+)", "admin.account.update"),
        (r"/api/groups/(\d+)", "admin.group.delete"),
    )
    for pattern, prefix in patterns:
        match = re.fullmatch(pattern, path)
        if match and method in ({"POST"} if prefix == "admin.join_request.decide" else
                                {"DELETE"} if prefix in {"admin.account.delete", "admin.group.delete"} else {"PATCH"}):
            return f"{prefix}:{int(match.group(1))}"
    return None


def _test_totp_code(user_id: int) -> str:
    """Generate a fresh TOTP for framework tests; never used by application code."""
    from app import main as main_module
    from app.db import db
    with db() as conn:
        row = conn.execute("SELECT totp_secret_enc FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not row["totp_secret_enc"]:
            raise AssertionError("test account has no encrypted TOTP secret")
        secret = main_module._totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
        counter = main_module.now() // 30
        # The helper deliberately resets the replay counter only in the test
        # database so older integration tests can exercise unrelated actions
        # repeatedly. Dedicated Layer 4 tests verify replay rejection itself.
        conn.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter - 2, user_id))
    return main_module._totp_code(secret, counter)


class TestClient(_FastAPITestClient):
    """Test client that transparently supplies step-up grants for legacy integration cases."""
    def request(self, method, url, **kwargs):
        from urllib.parse import urlsplit
        path = urlsplit(str(url)).path
        scope = _layer4_scope(method, path)
        headers = dict(kwargs.get("headers") or {})
        if scope and not headers.get("X-Xaciona-Step-Up"):
            raw_body = kwargs.get("json") or {}
            if (path == "/api/admin/users" and isinstance(raw_body, dict)
                    and (len(str(raw_body.get("password", ""))) < 8
                         or len(str(raw_body.get("username", ""))) < 3)):
                return super().request(method, url, **kwargs)
            token = self.cookies.get("oc_session")
            if not token:
                cookie_header = next((v for k, v in headers.items() if k.lower() == "cookie"), "")
                token = next((part.split("=", 1)[1] for part in cookie_header.split(";")
                              if part.strip().startswith("oc_session=")), None)
            if token:
                from app import main as main_module
                context = main_module.auth_context_from_token(token, touch=False)
                if context:
                    user = context["user"]
                    is_admin_scope = scope.startswith("admin.")
                    if not is_admin_scope or user.get("is_admin"):
                        body = kwargs.get("json") or {}
                        if not isinstance(body, dict):
                            body = {}
                        # Preserve explicit legacy credentials in tests. For an
                        # enrolled member, a missing factor must remain missing
                        # in the dedicated verification tests below.
                        explicit_password = body.get("old_password", body.get("password"))
                        if user.get("is_admin"):
                            password = explicit_password or PW
                        else:
                            password = explicit_password or PW
                        verify_payload = {"password": password, "action_scope": scope}
                        if body.get("code"):
                            verify_payload["code"] = body["code"]
                        elif body.get("recovery_code"):
                            verify_payload["recovery_code"] = body["recovery_code"]
                        elif user.get("totp_enabled"):
                            if not user.get("is_admin") and explicit_password is not None:
                                # These legacy test calls deliberately assert
                                # that password-only verification is inadequate.
                                verify_payload["code"] = None
                            else:
                                verify_payload["code"] = _test_totp_code(int(user["id"]))
                        verify_headers = {k: v for k, v in headers.items() if k.lower() == "cookie"}
                        grant_response = super().request("POST", "/api/me/security/verify", json=verify_payload,
                                                          headers=verify_headers)
                        if grant_response.status_code != 200:
                            return grant_response
                        headers["X-Xaciona-Step-Up"] = grant_response.json()["grant"]
                        kwargs["headers"] = headers
        return super().request(method, url, **kwargs)


@pytest.fixture(autouse=True)
def isolate_rate_limit_state_between_tests():
    """Keep shared TestClient source addresses from leaking budgets between tests.

    Individual tests still exercise persistence and cooldown behavior across
    multiple requests/restarts; this teardown only prevents one unrelated test
    from consuming another test's synthetic localhost budget.
    """
    yield
    from app.db import db
    with db() as conn:
        conn.execute("DELETE FROM rate_limit_buckets")
        conn.execute("DELETE FROM security_events")


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as c:
        assert c.get("/api/setup-status").json() == {"needs_setup": True}
        r = c.post("/api/setup", json={"username": "boss", "password": PW, "display_name": "The Boss"})
        assert r.status_code == 200 and r.json()["is_admin"]
        assert c.post("/api/setup", json={"username": "x" * 5, "password": PW}).status_code == 409
        # The first administrator is enrollment-restricted until 2FA setup is
        # verified. Exercise the real enrollment API in the module fixture.
        setup = c.post("/api/me/totp/setup", json={"password": PW})
        assert setup.status_code == 200, setup.text
        from app.main import _totp_code, now
        enabled = c.post("/api/me/totp/enable", json={"code": _totp_code(setup.json()["secret"], now() // 30)})
        assert enabled.status_code == 200, enabled.text
        assert len(enabled.json()["recovery_codes"]) == 10
        yield c


def login(username, password=PW):
    c = TestClient(app)
    r = c.post("/api/login", json={"username": username, "password": password})
    # The shared test administrator now has mandatory 2FA. Complete that
    # challenge for tests exercising ordinary authenticated admin sessions.
    if username.casefold() == "boss" and r.status_code == 200 and r.json().get("requires_2fa"):
        from app import main as main_module
        with __import__("app.db", fromlist=["db"]).db() as conn:
            uid = conn.execute("SELECT id FROM users WHERE username='boss'").fetchone()[0]
        code = _test_totp_code(int(uid))
        r = c.post("/api/login/2fa", json={"code": code})
    return c, r




def test_health_probe_returns_readiness_without_exposing_details():
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "data" not in response.text.lower()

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
    responses = [login("carol", "bad-password")[1] for _ in range(6)]
    assert [response.status_code for response in responses[:5]] == [401] * 5
    assert responses[5].status_code == 429
    assert int(responses[5].headers["Retry-After"]) > 0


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
    # Public registration is a pending request until an administrator approves it.
    import base64
    username = "newperson"
    png = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" +
           b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00" +
           b"\x1f\x15\xc4\x89" + b"\x00\x00\x00\x0bIDATx\x9cc````\x00\x00\x00\x05\x00\x01" +
           b"\xa5\xf6\x1e\x00" + b"\x00\x00\x00\x00IEND\xaeB`\x82")
    data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    signup_client = TestClient(app)
    r = signup_client.post("/api/signup", json={
        "username": username, "password": PW, "confirm_password": PW,
        "display_name": "New Person", "bio": "Hello there", "avatar_data": data_url,
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["request_sent"] is True and data["status"] == "pending"
    request_token = data["request_token"]
    assert signup_client.get("/api/me").status_code == 401
    assert signup_client.post("/api/join-request/status", json={"request_token": request_token}).json()["status"] == "pending"

    requests = admin.get("/api/admin/join-requests").json()
    pending = next(item for item in requests if item["username"] == username)
    assert pending["display_name"] == "New Person" and pending["bio"] == "Hello there"
    image = admin.get(pending["avatar_url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.content == png
    approved = admin.post(f"/api/admin/join-requests/{pending['id']}/decision", json={"decision": "approve"})
    assert approved.status_code == 200 and approved.json()["decision"] == "approved"
    assert signup_client.post("/api/join-request/status", json={"request_token": request_token}).json()["status"] == "approved"

    peer_client, login_response = login(username)
    assert login_response.status_code == 200
    data = login_response.json()
    assert data["username"] == username
    assert data["display_name"] == "New Person"
    assert data["bio"] == "Hello there"
    assert data["is_admin"] is False
    assert data["avatar_url"] == f"/api/users/{data['id']}/avatar"
    image = peer_client.get(data["avatar_url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.content == png

    # Message metadata and authenticated avatar access work for both DM participants.
    from app.db import db
    from app.main import store_message
    general_id = next(g["id"] for g in peer_client.get("/api/groups").json() if g["name"] == "General")
    with db() as conn:
        store_message(conn, general_id, data["id"], "Avatar in group")
    history = peer_client.get(f"/api/groups/{general_id}/messages").json()["messages"]
    assert history[-1]["avatar_url"] == data["avatar_url"]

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

    duplicate = admin.post("/api/signup", json={
        "username": username, "password": PW, "confirm_password": PW, "display_name": "Another"
    })
    assert duplicate.status_code == 409
    too_long = admin.post("/api/signup", json={
        "username": "namecheck", "password": PW, "confirm_password": PW, "display_name": "A name that is way too long"
    })
    assert too_long.status_code == 422


def test_join_request_denials_and_resubmission(admin):
    signup_client = TestClient(app)
    response = signup_client.post("/api/signup", json={
        "username": "approvaltest", "password": PW, "confirm_password": PW,
        "display_name": "Approval Test", "bio": "waiting for approval"
    })
    assert response.status_code == 200
    token = response.json()["request_token"]
    request_item = next(item for item in admin.get("/api/admin/join-requests").json() if item["username"] == "approvaltest")

    first = admin.post(f"/api/admin/join-requests/{request_item['id']}/decision", json={"decision": "deny"})
    assert first.status_code == 200 and first.json()["denied_count"] == 1
    assert signup_client.post("/api/join-request/status", json={"request_token": token}).json()["status"] == "denied"
    assert signup_client.post("/api/join-request/resubmit", json={"request_token": token}).json()["status"] == "pending"
    request_item = next(item for item in admin.get("/api/admin/join-requests").json() if item["username"] == "approvaltest")
    second = admin.post(f"/api/admin/join-requests/{request_item['id']}/decision", json={"decision": "deny"})
    assert second.status_code == 200 and second.json()["denied_count"] == 2
    assert signup_client.post("/api/join-request/resubmit", json={"request_token": token}).json()["status"] == "pending"
    request_item = next(item for item in admin.get("/api/admin/join-requests").json() if item["username"] == "approvaltest")
    third = admin.post(f"/api/admin/join-requests/{request_item['id']}/decision", json={"decision": "deny"})
    assert third.status_code == 200 and third.json()["data_purged"] is True
    with __import__("app.db", fromlist=["db"]).db() as conn:
        row = conn.execute("SELECT password_hash,display_name,bio,avatar_blob,data_purged,denied_count FROM join_requests WHERE username=?", ("approvaltest",)).fetchone()
        assert row["password_hash"] == "" and row["display_name"] == "" and row["bio"] == "" and row["avatar_blob"] is None
        assert row["data_purged"] == 1 and row["denied_count"] == 3
    assert signup_client.post("/api/join-request/resubmit", json={"request_token": token}).status_code == 410


def test_admin_receives_live_join_request_notification(admin):
    # The existing admin session receives a live event when an unauthenticated
    # visitor submits a join request.
    cookie = f"oc_session={admin.cookies.get('oc_session')}"
    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers={"Cookie": cookie}) as admin_socket:
            response = shared.post("/api/signup", json={
                "username": "live_request", "password": PW, "confirm_password": PW,
                "display_name": "Live Request", "bio": "Approval ping"
            })
            assert response.status_code == 200
            event = _next(admin_socket, "join_request")
            assert event["request"]["username"] == "live_request"
            assert event["request"]["display_name"] == "Live Request"


def test_totp_setup_enable_login_and_replay_protection(admin):
    import time
    from app.main import _totp_code, now
    assert admin.post("/api/admin/users", json={"username": "totp_user", "password": PW}).status_code == 200
    user, logged_in = login("totp_user")
    assert logged_in.status_code == 200 and logged_in.json()["two_factor_enabled"] is False
    setup = user.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200, setup.text
    setup_data = setup.json()
    assert setup_data["period"] == 30 and setup_data["digits"] == 6
    assert setup_data["otpauth_uri"].startswith("otpauth://totp/")
    assert "<svg" in setup_data["qr_svg"]
    secret = setup_data["secret"]
    counter = now() // 30
    code = _totp_code(secret, counter)
    enabled = user.post("/api/me/totp/enable", json={"code": code})
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True
    assert user.get("/api/me").json()["two_factor_enabled"] is True

    login_client = TestClient(app)
    password_result = login_client.post("/api/login", json={"username": "totp_user", "password": PW})
    assert password_result.status_code == 200 and password_result.json()["requires_2fa"] is True
    assert login_client.get("/api/me").status_code == 401
    fresh_code = _totp_code(secret, counter + 1)
    verified = login_client.post("/api/login/2fa", json={"code": fresh_code})
    assert verified.status_code == 200 and verified.json()["two_factor_enabled"] is True
    assert login_client.get("/api/me").status_code == 200

    replay_client = TestClient(app)
    replay_client.post("/api/login", json={"username": "totp_user", "password": PW})
    replay = replay_client.post("/api/login/2fa", json={"code": fresh_code})
    assert replay.status_code == 401

    locked_client = TestClient(app)
    assert locked_client.post("/api/login", json={"username": "totp_user", "password": PW}).json()["requires_2fa"]
    # The replayed code above counts toward the account/source-wide persistent
    # budget, so four further wrong codes trigger the shared cooldown.
    for _ in range(3):
        assert locked_client.post("/api/login/2fa", json={"code": "999999"}).status_code == 401
    limited = locked_client.post("/api/login/2fa", json={"code": "999999"})
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
    assert locked_client.get("/api/me").status_code == 401

    # A fresh challenge cannot reset the persistent failure history.
    fresh_challenge = TestClient(app)
    assert fresh_challenge.post("/api/login", json={"username": "totp_user", "password": PW}).json()["requires_2fa"]
    assert fresh_challenge.post("/api/login/2fa", json={"code": "999999"}).status_code == 429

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


def test_message_reactions_stars_pins_forward_and_admin_reports(admin):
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

    assert member.post(f"/api/messages/{message_id}/reactions", json={"emoji": "👍"}).status_code == 200
    member.post(f"/api/messages/{message_id}/star", json={})
    starred = member.get("/api/me/starred").json()["messages"]
    assert any(x["id"] == message_id and x["is_starred"] for x in starred)
    assert member.post(f"/api/messages/{message_id}/pin", json={}).status_code == 403
    assert admin.post(f"/api/messages/{message_id}/pin", json={}).status_code == 200
    history = member.get(f"/api/groups/{general['id']}/messages").json()["messages"]
    found = next(x for x in history if x["id"] == message_id)
    assert found["pinned_at"] and found["reactions"][0]["emoji"] == "👍"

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


def test_grouped_image_download_zip_and_deleted_attachment_attribution(admin):
    group_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    png_a = b"\x89PNG\r\n\x1a\n" + b"x" * 40
    png_b = b"\x89PNG\r\n\x1a\n" + b"y" * 40
    created = []
    for name, payload in (("one.png", png_a), ("two.png", png_b)):
        upload = admin.post("/api/uploads", json={"group_id": group_id, "name": name, "size": len(payload)}).json()
        assert admin.put(f"/api/uploads/{upload['id']}?offset=0", content=payload).status_code == 200
        created.append(admin.post(f"/api/uploads/{upload['id']}/complete").json())
    archive = admin.get(f"/api/messages/{created[0]['id']}/download")
    assert archive.status_code == 200 and archive.headers["content-type"].startswith("application/zip")
    import zipfile
    from io import BytesIO
    with zipfile.ZipFile(BytesIO(archive.content)) as zf:
        assert set(zf.namelist()) == {"one.png", "two.png"}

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
    init_db()
    with db() as c:
        c.execute("UPDATE users SET username='boss_renamed' WHERE username='boss'")

    history = admin.get(f"/api/groups/{group_id}/messages").json()["messages"]
    deleted = next(m for m in history if m["id"] == message["id"])
    assert deleted["attachment_deletion_source"] == "user"
    assert deleted["deleted_by_username"] == "boss"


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
    alice, login_response = login("alice")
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



def test_admin_server_dashboard_and_storage_quota(admin):
    from app.db import db

    # The Server dashboard is restricted to global administrators.
    created = admin.post("/api/admin/users", json={"username": "server_reader", "password": PW})
    assert created.status_code == 200
    reader, login_response = login("server_reader")
    assert login_response.status_code == 200
    assert reader.get("/api/admin/server/dashboard").status_code == 403
    assert reader.patch("/api/admin/server/settings", json={"max_storage_gb": 2}).status_code == 403

    dashboard = admin.get("/api/admin/server/dashboard")
    assert dashboard.status_code == 200
    data = dashboard.json()
    assert data["max_storage_gb"] == 1
    assert data["reserve_gb"] == 1
    assert data["storage"]["hard_limit_bytes"] == 2 * 1024**3
    assert any(u["username"] == "server_reader" for u in data["users"])
    reader_user = next(u for u in data["users"] if u["username"] == "server_reader")
    assert "General" in reader_user["groups"]
    assert reader_user["files_uploaded"] == 0
    assert reader_user["activity"] in {"online", "offline"}
    assert data["monitor"]["available"] is True
    assert {"cpu_percent", "ram_percent", "process_memory_bytes", "network_rx_bytes_per_sec", "network_tx_bytes_per_sec", "gpu"}.issubset(data["monitor"])

    # User rows count currently stored uploads and avoid duplicate group labels
    # when a chat group has several members.
    second = admin.post("/api/admin/users", json={"username": "server_reader_two", "password": PW})
    assert second.status_code == 200
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    with db() as conn:
        conn.execute(
            "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES (?,?,?,?,?,?,?)",
            ("server-user-file", general_id, reader_user["id"], "small.bin", 12345, "application/octet-stream", 1),
        )
    try:
        refreshed = admin.get("/api/admin/server/dashboard").json()
        refreshed_reader = next(u for u in refreshed["users"] if u["username"] == "server_reader")
        assert refreshed_reader["files_uploaded"] == 1
        assert refreshed_reader["file_bytes"] == 12345
        assert refreshed_reader["groups"].count("General") == 1
    finally:
        with db() as conn:
            conn.execute("DELETE FROM files WHERE id=?", ("server-user-file",))

    # Administrators can enter large whole-GB quotas, including enterprise-scale values.
    configured = admin.patch("/api/admin/server/settings", json={"max_storage_gb": 2048})
    assert configured.status_code == 200
    assert configured.json()["max_storage_gb"] == 2048
    assert admin.get("/api/admin/server/dashboard").json()["max_storage_gb"] == 2048
    assert configured.json()["storage"]["limit_bytes"] == 2048 * 1024**3
    assert admin.patch("/api/admin/server/settings", json={"max_storage_gb": 0}).status_code == 422
    assert admin.patch("/api/admin/server/settings", json={"max_storage_gb": 1_048_577}).status_code == 422
    assert admin.patch("/api/admin/server/settings", json={"max_storage_gb": 1}).status_code == 200

    # Simulate stored data in the emergency reserve and ensure the dashboard
    # warns the administrator and rejects an upload that would exceed 1+1 GB.
    admin_user = admin.get("/api/me").json()
    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    fake_file_id = "server-quota-reserve-test"
    with db() as conn:
        conn.execute(
            "INSERT INTO files (id,group_id,uploader_id,name,size,mime,created_at) VALUES (?,?,?,?,?,?,?)",
            (fake_file_id, general_id, admin_user["id"], "quota-test.bin", 1024**3 + 10 * 1024**2,
             "application/octet-stream", 1),
        )
    try:
        snapshot = admin.get("/api/admin/server/dashboard").json()["storage"]
        assert snapshot["warning_active"] is True
        assert snapshot["reserve_used_bytes"] >= 10 * 1024**2
        rejected = admin.post("/api/uploads", json={"group_id": general_id, "name": "too-large.bin", "size": 1024**3})
        assert rejected.status_code == 507
    finally:
        with db() as conn:
            conn.execute("DELETE FROM files WHERE id=?", (fake_file_id,))


def test_upload_chunk_has_hard_actual_size_limit(admin):
    from app.config import UPLOAD_CHUNK_BYTES

    general_id = next(g["id"] for g in admin.get("/api/groups").json() if g["name"] == "General")
    started = admin.post("/api/uploads", json={
        "group_id": general_id, "name": "chunk-limit.bin", "size": UPLOAD_CHUNK_BYTES + 1,
    })
    assert started.status_code == 200
    upload_id = started.json()["id"]
    try:
        response = admin.put(f"/api/uploads/{upload_id}?offset=0", content=b"x" * (UPLOAD_CHUNK_BYTES + 1))
        assert response.status_code == 413
        assert admin.get(f"/api/uploads/{upload_id}").json()["received"] == 0
    finally:
        admin.delete(f"/api/uploads/{upload_id}")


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
            with pytest.raises(Exception):
                ws.receive_json()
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
            with pytest.raises(Exception):
                remote_ws.receive_json()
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
            with pytest.raises(Exception):
                ws.receive_json()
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
    assert admin.post("/api/admin/users", json={"username": "ws_password_rotate", "password": PW}).status_code == 200
    current, current_login = login("ws_password_rotate")
    remote, remote_login = login("ws_password_rotate")
    assert current_login.status_code == remote_login.status_code == 200
    current_cookie = {"Cookie": f"oc_session={current.cookies.get('oc_session')}"}
    remote_cookie = {"Cookie": f"oc_session={remote.cookies.get('oc_session')}"}

    with TestClient(app) as shared:
        with shared.websocket_connect("/ws", headers=current_cookie) as current_ws, \
             shared.websocket_connect("/ws", headers=remote_cookie) as remote_ws:
            _next(current_ws, "presence")
            _next(remote_ws, "presence")
            result = shared.post("/api/me/password", headers=current_cookie, json={
                "old_password": PW, "new_password": "rotated password 456",
            })
            assert result.status_code == 200, result.text
            # Both the remote sessions and every WebSocket attached to the
            # rotated current session are closed after the new cookie response.
            with pytest.raises(Exception):
                current_ws.receive_json()
            with pytest.raises(Exception):
                remote_ws.receive_json()
            assert shared.get("/api/me").status_code == 200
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
            with pytest.raises(Exception):
                ws.receive_json()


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


def test_rate_limit_token_bucket_is_atomic_persistent_and_refills(admin):
    from concurrent.futures import ThreadPoolExecutor
    from app import rate_limit
    from app.db import db

    raw_key = "198.51.100.77|layer3-atomic-test"
    scope = "test_atomic_budget"
    timestamp = 1_700_000_000

    def consume(_):
        return rate_limit.consume_request_budget(
            scope, raw_key, 5, 60, source_hint="198.51.100.77", timestamp=timestamp
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(consume, range(20)))

    assert results.count(0) == 5
    assert sum(result > 0 for result in results) == 15
    assert rate_limit.consume_request_budget(
        scope, raw_key, 5, 60, source_hint="198.51.100.77", timestamp=timestamp + 60
    ) == 0

    # The HMAC key file, bucket row and dashboard event survive service reload.
    key_path = rate_limit.KEY_PATH
    original_key = key_path.read_bytes()
    original_fingerprint = rate_limit.fingerprint(scope, raw_key)
    rate_limit._KEY = None
    rate_limit.initialize_key()
    assert rate_limit.fingerprint(scope, raw_key) == original_fingerprint

    with db() as conn:
        row = conn.execute(
            "SELECT key_hash FROM rate_limit_buckets WHERE scope=?", (scope,)
        ).fetchone()
        event = conn.execute(
            "SELECT source_hint,key_fingerprint FROM security_events WHERE scope=? ORDER BY id DESC LIMIT 1",
            (scope,),
        ).fetchone()
    assert row and row["key_hash"] == original_fingerprint
    assert raw_key not in row["key_hash"]
    assert event and event["source_hint"] == "198.51.100.0"
    assert event["key_fingerprint"] != raw_key
    assert key_path.read_bytes() == original_key


def test_rate_limit_progressive_cooldown_and_cleanup(admin):
    from app import rate_limit
    from app.db import db

    scope, raw_key = "test_progressive_failure", "account-17|source-22"
    start = 1_700_100_000
    rules = [(scope, raw_key, 3, 60)]
    assert rate_limit.record_failures(rules, timestamp=start) == 0
    assert rate_limit.record_failures(rules, timestamp=start) == 0
    assert rate_limit.record_failures(rules, timestamp=start) == 60
    assert rate_limit.check_failure_rules([(scope, raw_key)], timestamp=start + 1) == 59

    assert rate_limit.record_failures(rules, timestamp=start + 60) == 0
    assert rate_limit.record_failures(rules, timestamp=start + 60) == 0
    assert rate_limit.record_failures(rules, timestamp=start + 60) == 300
    assert rate_limit.check_failure_rules([(scope, raw_key)], timestamp=start + 61) == 299

    # Cleanup is bounded but removes expired state and keeps a live cooldown.
    with db() as conn:
        conn.execute(
            "UPDATE rate_limit_buckets SET updated_at=?,blocked_until=0 WHERE scope=?",
            (start - rate_limit.BUCKET_RETENTION_SECONDS - 10, "test_expired_bucket"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO rate_limit_buckets(scope,key_hash,tokens,updated_at,window_started_at,counter,consecutive_failures,blocked_until,penalty_level) "
            "VALUES ('test_expired_bucket','expired-hash',0,?,0,0,0,0,0)",
            (start - rate_limit.BUCKET_RETENTION_SECONDS - 10,),
        )
        conn.execute(
            "INSERT INTO security_events(created_at,scope,event_type,key_fingerprint,source_hint,retry_after,metadata_json) "
            "VALUES (?,?,?,?,?,?,?)",
            (start - rate_limit.EVENT_RETENTION_SECONDS - 10, "test_old_event", "request_throttled", "old-fingerprint", "unknown", 1, "{}"),
        )
    deleted_buckets, deleted_events = rate_limit.cleanup_rate_limit_data(timestamp=start)
    assert deleted_buckets >= 1 and deleted_events >= 1
    with db() as conn:
        assert conn.execute(
            "SELECT 1 FROM rate_limit_buckets WHERE scope='test_expired_bucket'"
        ).fetchone() is None
        live = conn.execute(
            "SELECT blocked_until FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
            (scope, rate_limit.fingerprint(scope, raw_key)),
        ).fetchone()
    assert live and live["blocked_until"] == start + 60 + 300


def test_rate_limit_key_replacement_is_detected(admin):
    from app import rate_limit

    path = rate_limit.KEY_PATH
    original = path.read_bytes()
    try:
        path.write_bytes(b"x" * 32)
        rate_limit._KEY = None
        with pytest.raises(RuntimeError, match="does not match this database"):
            rate_limit.initialize_key()
    finally:
        path.write_bytes(original)
        rate_limit._KEY = None
        rate_limit.initialize_key()


def test_login_account_failure_budget_spans_source_addresses(admin):
    assert admin.post("/api/admin/users", json={"username": "distributed_target", "password": PW}).status_code == 200
    addresses = ["198.51.100.21", "198.51.100.22", "198.51.100.23"]
    attempts = [4, 4, 2]
    failure_index = 0
    for address, count in zip(addresses, attempts):
        client = TestClient(app, client=(address, 43120))
        for _ in range(count):
            failure_index += 1
            response = client.post("/api/login", json={"username": "distributed_target", "password": "not-the-password"})
            assert response.status_code == (429 if failure_index == 10 else 401)
    other_source = TestClient(app, client=("198.51.100.24", 43120))
    wrong = other_source.post(
        "/api/login", json={"username": "distributed_target", "password": "still-wrong"}
    )
    assert wrong.status_code == 429
    assert int(wrong.headers["Retry-After"]) > 0

    # The account-wide failure signal slows incorrect attempts but does not
    # deny a legitimate user who supplies the correct password from another IP.
    valid = other_source.post(
        "/api/login", json={"username": "distributed_target", "password": PW}
    )
    assert valid.status_code == 200, valid.text


def test_signup_request_budget_and_retry_after_header(admin):
    client = TestClient(app, client=("203.0.113.40", 44100))
    for _ in range(5):
        response = client.post("/api/signup", json={})
        assert response.status_code == 422
    blocked = client.post("/api/signup", json={})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0
    assert blocked.headers.get("Cache-Control") == "no-store"


def test_join_request_resubmission_is_limited_by_token(admin):
    client = TestClient(app, client=("203.0.113.41", 44101))
    created = client.post("/api/signup", json={
        "username": "resubmit_target", "password": PW, "confirm_password": PW,
        "display_name": "Resubmit Target", "bio": "",
    })
    assert created.status_code == 200, created.text
    token = created.json()["request_token"]
    for _ in range(3):
        assert client.post("/api/join-request/resubmit", json={"request_token": token}).status_code == 200
    blocked = client.post("/api/join-request/resubmit", json={"request_token": token})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_admin_security_dashboard_is_admin_only_and_masks_sources(admin):
    from app import rate_limit
    from app.db import db

    scope, source = "dashboard_privacy_test", "198.51.100.88"
    assert rate_limit.consume_request_budget(scope, source, 1, 60, source_hint=source) == 0
    assert rate_limit.consume_request_budget(scope, source, 1, 60, source_hint=source) > 0

    assert admin.post("/api/admin/users", json={"username": "security_viewer", "password": PW}).status_code == 200
    viewer, login_response = login("security_viewer")
    assert login_response.status_code == 200
    denied = viewer.get("/api/admin/server/security")
    assert denied.status_code == 403

    response = admin.get("/api/admin/server/security")
    assert response.status_code == 200
    assert response.headers.get("Cache-Control") == "no-store"
    data = response.json()
    assert data["protection_active"] is True
    assert data["storage"] == "SQLite"
    assert scope in data["events_1h"]
    event = next(item for item in data["recent_events"] if item["scope"] == scope)
    assert event["source"] == "198.51.100.0"
    assert source not in str(event)
    assert "password" not in str(event).lower()
    assert data["policies"]["login_pair_failures"]["limit"] == 5


def test_trusted_proxy_headers_are_ignored_unless_peer_is_trusted(monkeypatch):
    from starlette.requests import Request
    from app import main

    def make_request(peer, forwarded):
        headers = [(b"x-forwarded-for", forwarded.encode("ascii"))] if forwarded else []
        return Request({
            "type": "http", "method": "GET", "path": "/", "query_string": b"",
            "headers": headers, "client": (peer, 12345), "server": ("localhost", 8484),
            "scheme": "http", "http_version": "1.1",
        })

    monkeypatch.setattr(main, "TRUSTED_PROXY_CIDRS", "")
    main._trusted_proxy_networks.cache_clear()
    assert main._request_ip(make_request("192.0.2.10", "203.0.113.7")) == "192.0.2.10"

    monkeypatch.setattr(main, "TRUSTED_PROXY_CIDRS", "10.0.0.0/24,198.51.100.0/24")
    main._trusted_proxy_networks.cache_clear()
    chain_request = make_request("10.0.0.8", "198.51.100.11,203.0.113.7")
    assert main._request_ip(chain_request) == "203.0.113.7"



def test_reauthentication_failures_are_persistent_and_rate_limited(admin):
    assert admin.post("/api/admin/users", json={"username": "reauth_user", "password": PW}).status_code == 200
    client, result = login("reauth_user")
    assert result.status_code == 200
    payload = {"old_password": "incorrect-password", "new_password": "a-new-valid-password"}
    for _ in range(5):
        assert client.post("/api/me/password", json=payload).status_code == 403
    blocked = client.post("/api/me/password", json=payload)
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_totp_account_failure_budget_spans_challenges_but_valid_code_recovers(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "totp_distributed", "password": PW}).status_code == 200
    setup_client, logged = login("totp_distributed")
    assert logged.status_code == 200
    setup = setup_client.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    counter = now() // 30
    enabled = setup_client.post("/api/me/totp/enable", json={"code": _totp_code(secret, counter)})
    assert enabled.status_code == 200

    ip_groups = [("198.51.100.51", 4), ("198.51.100.52", 4), ("198.51.100.53", 2)]
    total = 0
    for address, failures in ip_groups:
        client = TestClient(app, client=(address, 45200))
        password = client.post("/api/login", json={"username": "totp_distributed", "password": PW})
        assert password.status_code == 200 and password.json()["requires_2fa"]
        for _ in range(failures):
            total += 1
            invalid = client.post("/api/login/2fa", json={"code": "999999"})
            if total < 10:
                assert invalid.status_code == 401
            else:
                assert invalid.status_code == 429
                assert int(invalid.headers["Retry-After"]) > 0

    # The account-wide cooldown suppresses bad guesses from other IPs, but it
    # does not block the owner who can provide the valid current authenticator code.
    recovery = TestClient(app, client=("198.51.100.54", 45200))
    challenge = recovery.post("/api/login", json={"username": "totp_distributed", "password": PW})
    assert challenge.status_code == 200 and challenge.json()["requires_2fa"]
    valid = recovery.post("/api/login/2fa", json={"code": _totp_code(secret, counter + 1)})
    assert valid.status_code == 200, valid.text


def test_admin_create_user_endpoint_has_admin_operation_budget(admin):
    from app import rate_limit
    from app.db import db

    response = admin.post("/api/admin/users", json={"username": "budget_user", "password": PW})
    assert response.status_code == 200
    admin_id = admin.get("/api/me").json()["id"]
    expected = rate_limit.fingerprint("admin_sensitive_source", f"{admin_id}|testclient")
    with db() as conn:
        row = conn.execute(
            "SELECT key_hash FROM rate_limit_buckets WHERE scope='admin_sensitive_source' AND key_hash=?",
            (expected,),
        ).fetchone()
    assert row is not None


def test_setup_endpoint_has_persistent_source_budget(admin):
    client = TestClient(app, client=("203.0.113.61", 45610))
    for _ in range(5):
        # Setup has already completed in this test database. These requests
        # still consume the source budget before reaching the one-time check.
        assert client.post("/api/setup", json={"username": "alreadysetup", "password": PW}).status_code == 409
    blocked = client.post("/api/setup", json={"username": "alreadysetup", "password": PW})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_signup_streaming_body_cap_applies_without_content_length(admin, monkeypatch):
    from app import main as main_module

    monkeypatch.setattr(main_module, "MAX_SIGNUP_BODY_BYTES", 1024)
    client = TestClient(app, client=("203.0.113.62", 45611))
    response = client.post(
        "/api/signup",
        content=iter([b'{"username":"', b"x" * 2048, b'"}']),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert "too large" in response.json()["detail"].lower()


def test_individual_session_revocation_uses_sensitive_request_budget(admin):
    client = TestClient(app, client=("203.0.113.63", 45612))
    assert admin.post("/api/admin/users", json={"username": "session_budget_user", "password": PW}).status_code == 200
    login_response = client.post("/api/login", json={"username": "session_budget_user", "password": PW})
    assert login_response.status_code == 200
    for _ in range(20):
        response = client.delete("/api/me/sessions/not-a-real-session-id-123456")
        assert response.status_code == 404
    blocked = client.delete("/api/me/sessions/not-a-real-session-id-123456")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_legacy_global_admin_is_restricted_until_totp_enrollment(admin):
    """Simulate a pre-Layer-4 administrator who has never enrolled TOTP."""
    from app.db import db
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "legacy_admin_l4", "password": PW}).status_code == 200
    with db() as conn:
        uid = int(conn.execute("SELECT id FROM users WHERE username='legacy_admin_l4'").fetchone()[0])
        conn.execute("UPDATE users SET is_admin=1,totp_enabled=0,totp_secret_enc=NULL WHERE id=?", (uid,))

    client = _FastAPITestClient(app)
    login_result = client.post("/api/login", json={"username": "legacy_admin_l4", "password": PW})
    assert login_result.status_code == 200
    assert login_result.json()["is_admin"] is True
    assert login_result.json()["two_factor_enabled"] is False

    me_result = client.get("/api/me")
    assert me_result.status_code == 200
    assert set(me_result.json()) == {"id", "username", "display_name", "is_admin", "two_factor_enabled"}
    assert client.get("/api/me/security/status").json()["enrollment_required"] is True
    blocked = client.get("/api/groups")
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "ADMIN_2FA_REQUIRED"

    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass

    setup = client.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200, setup.text
    assert setup.headers.get("cache-control") == "no-store"
    secret = setup.json()["secret"]
    enabled = client.post("/api/me/totp/enable", json={"code": _totp_code(secret, now() // 30)})
    assert enabled.status_code == 200, enabled.text
    assert enabled.headers.get("cache-control") == "no-store"
    assert len(enabled.json()["recovery_codes"]) == 10
    assert client.get("/api/groups").status_code == 200


def test_admin_cannot_disable_totp_and_must_promote_only_enrolled_users(admin):
    assert admin.post("/api/me/totp/disable", json={}).status_code == 403
    direct_admin = admin.post("/api/admin/users", json={
        "username": "direct_admin_l4", "password": PW, "is_admin": True,
    })
    assert direct_admin.status_code == 422

    assert admin.post("/api/admin/users", json={"username": "promotion_l4", "password": PW}).status_code == 200
    target_id = next(u["id"] for u in admin.get("/api/admin/accounts").json()
                     if u.get("username") == "promotion_l4")
    denied = admin.patch(f"/api/admin/users/{target_id}", json={"is_admin": True})
    assert denied.status_code == 409


def test_step_up_grants_are_scope_session_bound_and_single_use(admin):
    from app.db import db
    from app.main import now

    admin_id = int(admin.get("/api/me").json()["id"])
    from app.main import _totp_code, _totp_fernet
    with db() as conn:
        row = conn.execute("SELECT totp_secret_enc FROM users WHERE id=?", (admin_id,)).fetchone()
        secret = _totp_fernet().decrypt(bytes(row["totp_secret_enc"])).decode("ascii")
        counter = now() // 30
        conn.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter - 2, admin_id))
    grant_response = admin.post("/api/me/security/verify", json={
        "password": PW, "code": _totp_code(secret, counter), "action_scope": "admin.account.create",
    })
    assert grant_response.status_code == 200, grant_response.text
    grant = grant_response.json()["grant"]

    other_session = _FastAPITestClient(app)
    admin_username = admin.get("/api/me").json()["username"]
    login_response = other_session.post("/api/login", json={"username": admin_username, "password": PW})
    assert login_response.status_code == 200 and login_response.json().get("requires_2fa") is True
    # Reset only the test DB's TOTP replay counter to exercise a second device
    # using a fresh login challenge with a controlled current code.
    with db() as conn:
        conn.execute("UPDATE users SET totp_last_counter=? WHERE id=?", (counter - 2, admin_id))
    assert other_session.post("/api/login/2fa", json={"code": _totp_code(secret, counter)}).status_code == 200
    cross_session = other_session.post("/api/admin/users", json={
        "username": "cross_session_l4", "password": PW,
    }, headers={"X-Xaciona-Step-Up": grant})
    assert cross_session.status_code == 403

    wrong_scope = admin.post("/api/groups", json={"name": "Wrong scope test"},
                             headers={"X-Xaciona-Step-Up": grant})
    assert wrong_scope.status_code == 403

    accepted = admin.post("/api/admin/users", json={"username": "grant_once_l4", "password": PW},
                          headers={"X-Xaciona-Step-Up": grant})
    assert accepted.status_code == 200, accepted.text
    replay = admin.post("/api/admin/users", json={"username": "grant_replay_l4", "password": PW},
                        headers={"X-Xaciona-Step-Up": grant})
    assert replay.status_code == 403


def test_member_recovery_code_login_is_single_use(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "recovery_once_l4", "password": PW}).status_code == 200
    member = _FastAPITestClient(app)
    assert member.post("/api/login", json={"username": "recovery_once_l4", "password": PW}).status_code == 200
    setup = member.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = member.post("/api/me/totp/enable", json={"code": _totp_code(setup.json()["secret"], now() // 30)})
    assert enabled.status_code == 200
    recovery = enabled.json()["recovery_codes"][0]
    assert enabled.headers.get("cache-control") == "no-store"
    from app.db import db
    from app.main import _recovery_code_hash
    with db() as conn:
        rows = conn.execute("SELECT code_hash FROM totp_recovery_codes WHERE user_id=(SELECT id FROM users WHERE username='recovery_once_l4')").fetchall()
        stored_hashes = {row["code_hash"] for row in rows}
        assert len(rows) == 10 and all(len(value) == 64 for value in stored_hashes)
        assert _recovery_code_hash(recovery) in stored_hashes
        assert recovery.replace("-", "").upper() not in stored_hashes
    rejected_regeneration = member.post("/api/me/security/verify", json={
        "password": PW, "recovery_code": recovery,
        "action_scope": "account.totp.recovery.regenerate",
    })
    assert rejected_regeneration.status_code == 403
    assert member.post("/api/logout").status_code == 200

    first = _FastAPITestClient(app)
    assert first.post("/api/login", json={"username": "recovery_once_l4", "password": PW}).json()["requires_2fa"]
    accepted = first.post("/api/login/2fa", json={"recovery_code": recovery})
    assert accepted.status_code == 200, accepted.text

    second = _FastAPITestClient(app)
    assert second.post("/api/login", json={"username": "recovery_once_l4", "password": PW}).json()["requires_2fa"]
    replay = second.post("/api/login/2fa", json={"recovery_code": recovery})
    assert replay.status_code == 401


def test_offline_admin_2fa_recovery_is_audited_and_keeps_admin_role(admin):
    from app.db import db
    from app.main import _recovery_code_hash
    from tools.recover_admin_2fa import confirmation_phrase, reset_admin_2fa

    assert admin.post("/api/admin/users", json={"username": "offline_recovery_l4", "password": PW}).status_code == 200
    member, login_response = login("offline_recovery_l4")
    assert login_response.status_code == 200
    with db() as conn:
        uid = int(conn.execute("SELECT id FROM users WHERE username='offline_recovery_l4'").fetchone()[0])
        conn.execute("UPDATE users SET is_admin=1,totp_enabled=1,totp_secret_enc=?,totp_pending_secret_enc=?,totp_last_counter=123 WHERE id=?",
                     (b"encrypted-test-seed", b"pending-test-seed", uid))
        conn.execute("INSERT INTO totp_recovery_codes (user_id,code_hash,created_at,used_at) VALUES (?,?,?,NULL)",
                     (uid, _recovery_code_hash("A" * 32), int(__import__("time").time())))
        conn.execute("INSERT INTO login_challenges (token_hash,user_id,created_at,expires_at,attempts) VALUES (?,?,?,?,0)",
                     ("offline-recovery-test-challenge", uid, 1, 9999999999))
        conn.execute("INSERT INTO security_verification_grants (token_hash,user_id,session_id,action_scope,issued_at,expires_at,consumed_at) VALUES (?,?,?,?,?,?,NULL)",
                     ("offline-recovery-test-grant", uid, "offline-session", "account.delete", 1, 9999999999))

    with pytest.raises(ValueError):
        reset_admin_2fa("offline_recovery_l4", "wrong phrase")

    result = reset_admin_2fa("offline_recovery_l4", confirmation_phrase("offline_recovery_l4"))
    assert result == "offline_recovery_l4"
    with db() as conn:
        row = conn.execute("SELECT is_admin,totp_enabled,totp_secret_enc,totp_pending_secret_enc,totp_last_counter FROM users WHERE id=?", (uid,)).fetchone()
        assert row["is_admin"] == 1 and row["totp_enabled"] == 0
        assert row["totp_secret_enc"] is None and row["totp_pending_secret_enc"] is None
        assert row["totp_last_counter"] == -1
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM login_challenges WHERE user_id=?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM security_verification_grants WHERE user_id=?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM totp_recovery_codes WHERE user_id=?", (uid,)).fetchone()[0] == 0
        audit = conn.execute("SELECT event_type,result,metadata_json FROM security_audit_events WHERE target_user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
        assert audit["event_type"] == "admin_2fa_offline_recovery"
        assert audit["result"] == "success"
        assert '"forced_reenrollment":true' in audit["metadata_json"]


def test_member_must_enroll_totp_before_admin_promotion(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "promote_after_2fa", "password": PW}).status_code == 200
    member = _FastAPITestClient(app)
    assert member.post("/api/login", json={"username": "promote_after_2fa", "password": PW}).status_code == 200
    setup = member.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = member.post("/api/me/totp/enable", json={
        "code": _totp_code(setup.json()["secret"], now() // 30),
    })
    assert enabled.status_code == 200
    target_id = next(u["id"] for u in admin.get("/api/admin/accounts").json()
                     if u.get("username") == "promote_after_2fa")
    promoted = admin.patch(f"/api/admin/users/{target_id}", json={"is_admin": True})
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["is_admin"] is True
    # Role changes revoke the member's existing session so the new role is
    # not carried forward under stale authorization state.
    assert member.get("/api/me").status_code == 401
    relogin = _FastAPITestClient(app)
    login_result = relogin.post("/api/login", json={"username": "promote_after_2fa", "password": PW})
    assert login_result.status_code == 200
    assert login_result.json()["requires_2fa"] is True


def test_step_up_grant_expiry_is_enforced(admin):
    from app.db import db
    from app.main import now

    admin_id = int(admin.get("/api/me").json()["id"])
    grant_response = admin.post("/api/me/security/verify", json={
        "password": PW,
        "code": _test_totp_code(admin_id),
        "action_scope": "admin.account.create",
    })
    assert grant_response.status_code == 200, grant_response.text
    grant = grant_response.json()["grant"]
    from app.security import hash_token
    with db() as conn:
        conn.execute("UPDATE security_verification_grants SET expires_at=? WHERE token_hash=?",
                     (now() - 1, hash_token(grant)))
    expired = admin.post("/api/admin/users", json={"username": "expired_grant_l4", "password": PW},
                         headers={"X-Xaciona-Step-Up": grant})
    assert expired.status_code == 403


def test_unused_recovery_code_can_authorize_eligible_step_up_once(admin):
    from app.main import _totp_code, now

    assert admin.post("/api/admin/users", json={"username": "recovery_stepup_l4", "password": PW}).status_code == 200
    member = _FastAPITestClient(app)
    assert member.post("/api/login", json={"username": "recovery_stepup_l4", "password": PW}).status_code == 200
    setup = member.post("/api/me/totp/setup", json={"password": PW})
    assert setup.status_code == 200
    enabled = member.post("/api/me/totp/enable", json={
        "code": _totp_code(setup.json()["secret"], now() // 30),
    })
    assert enabled.status_code == 200
    recovery = enabled.json()["recovery_codes"][0]
    issued = member.post("/api/me/security/verify", json={
        "password": PW,
        "recovery_code": recovery,
        "action_scope": "account.sessions.revoke_others",
    })
    assert issued.status_code == 200, issued.text
    grant = issued.json()["grant"]
    completed = member.post("/api/me/sessions/revoke-others", json={},
                             headers={"X-Xaciona-Step-Up": grant})
    assert completed.status_code == 200, completed.text
    replay = member.post("/api/me/security/verify", json={
        "password": PW,
        "recovery_code": recovery,
        "action_scope": "account.sessions.revoke_others",
    })
    assert replay.status_code == 403
