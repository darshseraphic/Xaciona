"""Shared fixtures and isolated test database setup."""
from __future__ import annotations

import os
import tempfile
import pytest

os.environ["OFFICECHAT_DATA"] = tempfile.mkdtemp(prefix="xaciona-test-")

from app.db import db
from tests.helpers import TestClient, app, PW


@pytest.fixture(autouse=True)
def isolate_rate_limit_state_between_tests():
    yield
    with db() as conn:
        conn.execute("DELETE FROM rate_limit_buckets")
        conn.execute("DELETE FROM security_events")


@pytest.fixture(scope="session")
def admin():
    with TestClient(app) as client:
        assert client.get("/api/setup-status").json() == {"needs_setup": True}
        response = client.post("/api/setup", json={"username": "boss", "password": PW, "display_name": "The Boss"})
        assert response.status_code == 200 and response.json()["is_admin"]
        assert client.post("/api/setup", json={"username": "xxxxx", "password": PW}).status_code == 409
        setup = client.post("/api/me/totp/setup", json={"password": PW})
        assert setup.status_code == 200, setup.text
        from app.main import _totp_code, now
        enabled = client.post("/api/me/totp/enable", json={"code": _totp_code(setup.json()["secret"], now() // 30)})
        assert enabled.status_code == 200, enabled.text
        assert len(enabled.json()["recovery_codes"]) == 10
        yield client
