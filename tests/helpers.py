"""Shared integration-test helpers for XACIONA."""
from __future__ import annotations

from fastapi.testclient import TestClient as _BaseFastAPITestClient
from weakref import WeakSet

from app.main import app

PW = "correct horse battery"

_TEST_SESSION_CSRF: dict[str, str] = {}
_ACTIVE_TEST_CLIENTS = WeakSet()

def test_client_snapshot():
    return set(_ACTIVE_TEST_CLIENTS)

def close_test_clients_since(snapshot) -> None:
    for client in list(_ACTIVE_TEST_CLIENTS):
        if client not in snapshot:
            try:
                client.close()
            except Exception:
                pass


def _parse_cookie_header(headers: dict) -> dict[str, str]:
    raw = next((value for key, value in headers.items() if key.lower() == "cookie"), "")
    parsed: dict[str, str] = {}
    for item in raw.split(";"):
        if "=" in item:
            name, value = item.strip().split("=", 1)
            parsed[name] = value
    return parsed


class _FastAPITestClient(_BaseFastAPITestClient):
    """Browser-like client: supplies same-origin and session CSRF headers."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _ACTIVE_TEST_CLIENTS.add(self)

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            _ACTIVE_TEST_CLIENTS.discard(self)

    def close(self):
        try:
            return super().close()
        finally:
            _ACTIVE_TEST_CLIENTS.discard(self)
    def _security_headers(self, method: str, url, headers: dict) -> dict:
        from urllib.parse import urlsplit
        headers = dict(headers or {})
        method = method.upper()
        if method not in {"GET", "HEAD", "OPTIONS"}:
            headers.setdefault("Origin", "http://testserver")
        path = urlsplit(str(url)).path
        if path == "/api/setup" and not any(k.lower() == "x-xaciona-setup-token" for k in headers):
            import os
            secret = os.environ.get("XACIONA_SETUP_TOKEN", "")
            if secret:
                headers["X-Xaciona-Setup-Token"] = secret
        if method not in {"GET", "HEAD", "OPTIONS"}:
            cookies = _parse_cookie_header(headers)
            session_token = cookies.get("oc_session") or self.cookies.get("oc_session")
            csrf = cookies.get("oc_csrf") or self.cookies.get("oc_csrf")
            if session_token and not csrf:
                csrf = _TEST_SESSION_CSRF.get(session_token)
                if csrf and any(k.lower() == "cookie" for k in headers):
                    original = next((v for k, v in headers.items() if k.lower() == "cookie"), "")
                    headers = {k: v for k, v in headers.items() if k.lower() != "cookie"}
                    headers["Cookie"] = (original + "; " if original else "") + f"oc_csrf={csrf}"
            if csrf and not any(k.lower() == "x-xaciona-csrf" for k in headers):
                headers["X-Xaciona-CSRF"] = csrf
        return headers

    def _remember_security_cookies(self) -> None:
        session_token = self.cookies.get("oc_session")
        csrf = self.cookies.get("oc_csrf")
        if session_token and csrf:
            _TEST_SESSION_CSRF[session_token] = csrf

    def request(self, method, url, **kwargs):
        kwargs["headers"] = self._security_headers(method, url, kwargs.get("headers") or {})
        response = super().request(method, url, **kwargs)
        self._remember_security_cookies()
        return response

    def websocket_connect(self, url, subprotocols=None, **kwargs):
        headers = dict(kwargs.get("headers") or {})
        headers.setdefault("Origin", "http://testserver")
        cookies = _parse_cookie_header(headers)
        session_token = cookies.get("oc_session") or self.cookies.get("oc_session")
        csrf = cookies.get("oc_csrf") or self.cookies.get("oc_csrf")
        if session_token and not csrf:
            csrf = _TEST_SESSION_CSRF.get(session_token)
            if csrf:
                original = next((v for k, v in headers.items() if k.lower() == "cookie"), "")
                headers = {k: v for k, v in headers.items() if k.lower() != "cookie"}
                headers["Cookie"] = (original + "; " if original else "") + f"oc_csrf={csrf}"
        kwargs["headers"] = headers
        return super().websocket_connect(url, subprotocols=subprotocols, **kwargs)


def _layer4_scope(method: str, path: str) -> str | None:
    method, path = method.upper(), path.split("?", 1)[0]
    exact = {
        ("POST", "/api/me/password"): "account.password.change.v2",
        ("POST", "/api/me/delete"): "account.delete.v2",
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
        (r"/api/admin/accounts/(\d+)", "admin.account.delete.v2"),
        (r"/api/admin/users/(\d+)", "admin.account.update"),
        (r"/api/groups/(\d+)", "admin.group.delete"),
    )
    for pattern, prefix in patterns:
        match = re.fullmatch(pattern, path)
        if match and method in ({"POST"} if prefix == "admin.join_request.decide" else
                                {"DELETE"} if prefix in {"admin.account.delete.v2", "admin.group.delete"} else {"PATCH"}):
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
                        password = explicit_password or PW
                        if ((scope in {"account.password.change.v2", "account.delete.v2"}
                             or scope.startswith("admin.account.delete.v2:"))
                                and not user.get("totp_enabled") and password == PW):
                            # Legacy integration scenarios predate mandatory TOTP
                            # for these personal actions. Enroll their fixture user
                            # in the test harness, never in production code.
                            setup = self.post("/api/me/totp/setup", json={"password": PW})
                            if setup.status_code == 200:
                                from app.main import _totp_code, now
                                secret = setup.json()["secret"]
                                enabled = self.post("/api/me/totp/enable", json={
                                    "code": _totp_code(secret, now() // 30),
                                })
                                if enabled.status_code == 200:
                                    user["totp_enabled"] = True
                                    self._xaciona_recovery_codes = enabled.json().get("recovery_codes", [])
                                    token = self.cookies.get("oc_session") or token
                        verify_payload = {"password": password, "action_scope": scope}
                        if body.get("code"):
                            verify_payload["code"] = body["code"]
                        elif body.get("recovery_code"):
                            verify_payload["recovery_code"] = body["recovery_code"]
                        elif user.get("totp_enabled"):
                            if scope == "account.delete.v2" or scope.startswith("admin.account.delete.v2:"):
                                from app.db import db as test_db
                                from app.main import _generate_recovery_codes
                                with test_db() as conn:
                                    test_codes = _generate_recovery_codes(conn, int(user["id"]))
                                verify_payload["code"] = _test_totp_code(int(user["id"]))
                                verify_payload["recovery_code"] = test_codes[0]
                            elif (not user.get("is_admin") and explicit_password is not None
                                  and scope not in {"account.password.change.v2", "account.delete.v2"} and not scope.startswith("admin.account.delete.v2:")):
                                # Legacy account-operation checks can still
                                # assert that password-only input is inadequate.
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


def _next(ws, *types):
    """Read events until one of the wanted types arrives (presence updates are skipped)."""
    while True:
        ev = ws.receive_json()
        if ev["type"] in types:
            return ev


