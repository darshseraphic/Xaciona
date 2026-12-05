"""Shared integration-test helpers for XACIONA."""
from __future__ import annotations

from fastapi.testclient import TestClient as _FastAPITestClient

from app.main import app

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


