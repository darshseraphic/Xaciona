"""Host allowlisting, strict Origin validation, and session CSRF coverage."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient as RawTestClient

from app.main import app
from app.db import db
from tests.helpers import TestClient, login, PW, _next
from app.chat_services import create_user


def test_host_allowlist_accepts_test_host_and_rejects_unlisted_host():
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        rejected = client.get("/healthz", headers={"Host": "attacker.example"})
        assert rejected.status_code == 400
        assert rejected.text == "Invalid host header"


def test_host_allowlist_applies_to_static_and_api_routes():
    with TestClient(app) as client:
        assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
        assert client.get("/api/setup-status", headers={"Host": "evil.example"}).status_code == 400


def test_duplicate_host_headers_are_rejected():
    # Use the unwrapped client so duplicate raw ASGI headers are preserved.
    with RawTestClient(app) as client:
        response = client.get("/healthz", headers=[("host", "testserver"), ("host", "evil.example")])
    assert response.status_code == 400


def test_unauthenticated_unsafe_requests_require_a_same_origin_header():
    with TestClient(app) as client:
        foreign = client.post("/api/login", headers={"Origin": "https://evil.example"}, json={
            "username": "nobody", "password": "wrong-password",
        })
        assert foreign.status_code == 403
        assert foreign.json()["code"] == "ORIGIN_CHECK_FAILED"

        null_origin = client.post("/api/login", headers={"Origin": "null"}, json={
            "username": "nobody", "password": "wrong-password",
        })
        assert null_origin.status_code == 403

        referer = client.post("/api/login", headers={"Referer": "http://testserver/login"}, json={
            "username": "nobody", "password": "wrong-password",
        })
        assert referer.status_code == 401

    with RawTestClient(app) as client:
        missing = client.post("/api/login", json={"username": "nobody", "password": "wrong-password"})
        assert missing.status_code == 403
        assert missing.json()["code"] == "ORIGIN_REQUIRED"


@contextmanager
def _login_layer5_test_user(username: str):
    with db() as conn:
        conn.execute("DELETE FROM users WHERE username=?", (username,))
        create_user(conn, username, PW, "Layer 5 Test User", is_admin=False)
    client, response = login(username)
    assert response.status_code == 200, response.text
    try:
        yield client
    finally:
        client.close()


def test_authenticated_writes_require_matching_session_csrf_cookie_and_header(admin):
    with _login_layer5_test_user("layer5_csrf_user") as client:
        csrf = client.cookies.get("oc_csrf")
        session_token = client.cookies.get("oc_session")
        assert csrf and session_token
        with db() as conn:
            row = conn.execute("SELECT csrf_token_hash FROM sessions WHERE token_hash=?",
                               (__import__("app.main", fromlist=["hash_token"]).hash_token(session_token),)).fetchone()
        assert row and row["csrf_token_hash"] == hashlib.sha256(csrf.encode()).hexdigest()

        missing_header = client.post("/api/logout", headers={"X-Xaciona-CSRF": ""})
        assert missing_header.status_code == 403
        assert missing_header.json()["code"] == "CSRF_TOKEN_INVALID"

        mismatch = client.post("/api/logout", headers={"X-Xaciona-CSRF": "not-the-cookie-token"})
        assert mismatch.status_code == 403

        foreign_origin = client.post("/api/logout", headers={"Origin": "https://evil.example"})
        assert foreign_origin.status_code == 403
        assert foreign_origin.json()["code"] == "ORIGIN_CHECK_FAILED"

        # A non-browser client may omit Origin only when it explicitly carries the
        # current same-session CSRF cookie and matching custom header.
        with RawTestClient(app) as raw:
            raw.cookies.set("oc_session", session_token)
            raw.cookies.set("oc_csrf", csrf)
            permitted = raw.post("/api/me/totp/setup", json={"password": PW}, headers={"X-Xaciona-CSRF": csrf})
            # A successful response proves the non-browser client passed
            # session-bound CSRF validation without an Origin header.
            assert permitted.status_code == 200, permitted.text

        assert client.post("/api/logout").status_code == 200
        assert client.cookies.get("oc_session") is None
        assert client.cookies.get("oc_csrf") is None


def test_legacy_session_can_initialize_csrf_verifier_once(admin):
    with _login_layer5_test_user("layer5_legacy_csrf") as client:
        session_token = client.cookies.get("oc_session")
        from app.main import hash_token
        with db() as conn:
            conn.execute("UPDATE sessions SET csrf_token_hash=NULL WHERE token_hash=?", (hash_token(session_token),))
        client.cookies.delete("oc_csrf")

        initialized = client.get("/api/me/security/csrf")
        assert initialized.status_code == 200, initialized.text
        new_cookie = client.cookies.get("oc_csrf")
        assert new_cookie
        with db() as conn:
            row = conn.execute("SELECT csrf_token_hash FROM sessions WHERE token_hash=?", (hash_token(session_token),)).fetchone()
        assert row["csrf_token_hash"] == hashlib.sha256(new_cookie.encode()).hexdigest()

        # Once initialized, a missing cookie cannot silently rotate the verifier.
        client.cookies.delete("oc_csrf")
        rejected = client.get("/api/me/security/csrf")
        assert rejected.status_code == 409


def test_websocket_requires_same_origin_and_session_csrf(admin):
    with _login_layer5_test_user("layer5_websocket_csrf") as client:
        with pytest.raises(Exception):
            with client.websocket_connect("/ws", headers={"Origin": "null"}):
                pass

        # The test client supplies the browser's valid Origin and CSRF cookie by default.
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "ping"})
            assert _next(ws, "pong")["type"] == "pong"


def test_password_change_rotates_the_session_csrf_token(admin):
    with _login_layer5_test_user("layer5_csrf_rotation") as client:
        old_session = client.cookies.get("oc_session")
        old_csrf = client.cookies.get("oc_csrf")
        assert old_session and old_csrf

        changed = client.post("/api/me/password", json={"new_password": "new secure horse battery"})
        assert changed.status_code == 200, changed.text
        new_session = client.cookies.get("oc_session")
        new_csrf = client.cookies.get("oc_csrf")
        assert new_session and new_csrf
        assert new_session != old_session
        assert new_csrf != old_csrf

        with RawTestClient(app) as raw:
            raw.cookies.set("oc_session", new_session)
            raw.cookies.set("oc_csrf", old_csrf)
            stale = raw.post("/api/me/totp/setup", json={"password": "new secure horse battery"},
                             headers={"X-Xaciona-CSRF": old_csrf})
        assert stale.status_code == 403
        assert stale.json()["code"] == "CSRF_TOKEN_INVALID"


def test_host_allowlist_configuration_rejects_global_wildcard_and_ports():
    from app.request_security import configured_allowed_hosts, host_allowed

    assert configured_allowed_hosts("chat.company.example,[::1]") == ("chat.company.example", "::1")
    with pytest.raises(ValueError):
        configured_allowed_hosts("*")
    with pytest.raises(ValueError):
        configured_allowed_hosts("chat.company.example:443")

    ipv6_scope = {
        "type": "http",
        "headers": [(b"host", b"[::1]:8484")],
    }
    assert host_allowed(ipv6_scope, ("::1",))
