"""First-run bootstrap authorization and one-way setup-state tests."""
from __future__ import annotations

import os

from tests.helpers import TestClient

from app import db as db_module
from app import rate_limit as rate_limit_module
from app import main as core
from app.main import app


def test_api_first_run_setup_requires_one_time_secret_and_never_reopens(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    files_dir = data_dir / "files"
    uploads_dir = data_dir / "uploads_tmp"
    db_path = data_dir / "officechat.db"
    monkeypatch.setattr(db_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(db_module, "FILES_DIR", files_dir)
    monkeypatch.setattr(db_module, "TMP_DIR", uploads_dir)
    monkeypatch.setattr(db_module, "DB_PATH", db_path)
    monkeypatch.setattr(core, "DATA_DIR", data_dir)
    monkeypatch.setattr(core, "DB_PATH", db_path)
    monkeypatch.setattr(rate_limit_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(rate_limit_module, "KEY_PATH", data_dir / "rate_limit.key")
    monkeypatch.setattr(rate_limit_module, "_KEY", None)
    secret = "test-layer5-bootstrap-secret-32-bytes-minimum-value"
    monkeypatch.setenv("XACIONA_SETUP_TOKEN", secret)
    monkeypatch.setenv("XACIONA_SETUP_ALLOW_REMOTE", "true")

    with TestClient(app) as client:
        # Simulate the PostgreSQL PG-3.3 schema baseline, which creates the
        # security_state table but intentionally does not import SQLite seed rows.
        with db_module.db() as conn:
            conn.execute("DELETE FROM security_state WHERE key='bootstrap_completed'")

        assert client.get("/api/setup-status").json() == {"needs_setup": True}
        with db_module.db() as conn:
            bootstrap_state = conn.execute(
                "SELECT value FROM security_state WHERE key='bootstrap_completed'"
            ).fetchone()
        assert bootstrap_state and bootstrap_state["value"] == "0"

        missing = client.post("/api/setup", headers={"X-Xaciona-Setup-Token": ""}, json={
            "username": "firstadmin", "password": "correct horse battery", "display_name": "First Admin",
        })
        assert missing.status_code == 403

        wrong = client.post("/api/setup", headers={"X-Xaciona-Setup-Token": "wrong-token-value"}, json={
            "username": "firstadmin", "password": "correct horse battery", "display_name": "First Admin",
        })
        assert wrong.status_code == 403

        # A valid secret does not authorize remote API bootstrap unless the
        # operator has explicitly enabled the remote setup switch.
        monkeypatch.setenv("XACIONA_SETUP_ALLOW_REMOTE", "false")
        with db_module.db() as conn:
            conn.execute("DELETE FROM rate_limit_buckets WHERE scope='setup_source'")
        remote_blocked = client.post("/api/setup", headers={"X-Xaciona-Setup-Token": secret}, json={
            "username": "firstadmin", "password": "correct horse battery", "display_name": "First Admin",
        })
        assert remote_blocked.status_code == 403
        monkeypatch.setenv("XACIONA_SETUP_ALLOW_REMOTE", "true")
        with db_module.db() as conn:
            conn.execute("DELETE FROM rate_limit_buckets WHERE scope='setup_source'")

        created = client.post("/api/setup", headers={"X-Xaciona-Setup-Token": secret}, json={
            "username": "firstadmin", "password": "correct horse battery", "display_name": "First Admin",
        })
        assert created.status_code == 200, created.text
        assert created.json()["is_admin"] is True
        assert client.get("/api/setup-status").json() == {"needs_setup": False}
        with db_module.db() as conn:
            bootstrap_state = conn.execute(
                "SELECT value FROM security_state WHERE key='bootstrap_completed'"
            ).fetchone()
        assert bootstrap_state and bootstrap_state["value"] == "1"
        assert client.cookies.get("oc_session")
        assert client.cookies.get("oc_csrf")

        duplicate = client.post("/api/setup", headers={"X-Xaciona-Setup-Token": secret}, json={
            "username": "secondadmin", "password": "correct horse battery", "display_name": "Second Admin",
        })
        assert duplicate.status_code == 409

        # Removing every account manually must not reset the installation marker.
        with db_module.db() as conn:
            conn.execute("DELETE FROM users")
        assert client.get("/api/setup-status").json() == {"needs_setup": False}
        still_closed = client.post("/api/setup", headers={"X-Xaciona-Setup-Token": secret}, json={
            "username": "thirdadmin", "password": "correct horse battery", "display_name": "Third Admin",
        })
        assert still_closed.status_code == 409


def test_short_setup_token_fails_closed_and_loopback_policy_is_explicit(monkeypatch):
    from app.request_security import configured_setup_token, setup_request_is_loopback
    from starlette.requests import Request
    monkeypatch.setenv("XACIONA_SETUP_TOKEN", "too-short")
    try:
        configured_setup_token()
    except RuntimeError as exc:
        assert "at least 32 bytes" in str(exc)
    else:
        raise AssertionError("short setup tokens must be rejected")

    def request_for(peer):
        return Request({"type": "http", "method": "POST", "path": "/api/setup",
                        "headers": [], "query_string": b"", "server": ("testserver", 80),
                        "client": (peer, 12345), "scheme": "http"})
    assert setup_request_is_loopback(request_for("127.0.0.1"))
    assert setup_request_is_loopback(request_for("::1"))
    assert not setup_request_is_loopback(request_for("192.0.2.10"))
    assert not setup_request_is_loopback(request_for("testclient"))
