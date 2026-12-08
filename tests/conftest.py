"""Shared fixtures and isolated test database setup."""
from __future__ import annotations

import os
import tempfile
import pytest

os.environ["XACIONACHAT_DATA"] = tempfile.mkdtemp(prefix="xaciona-test-")
os.environ["XACIONA_ALLOWED_HOSTS"] = "localhost,127.0.0.1,::1,xaciona.local,testserver"
os.environ["XACIONA_SETUP_TOKEN"] = "test-only-xaciona-bootstrap-secret-32-bytes-minimum"
os.environ["XACIONA_SETUP_ALLOW_REMOTE"] = "true"
os.environ["XACIONA_DISABLE_BACKGROUND_MAINTENANCE"] = "true"

from app.db import db, init_db
from tests.helpers import TestClient, app, PW, test_client_snapshot, close_test_clients_since


@pytest.fixture(scope="session", autouse=True)
def initialize_test_database():
    # Keep unit-only modules independent of the administrator fixture while
    # preserving the same non-destructive schema migrations as app startup.
    init_db()


@pytest.fixture(autouse=True)
def isolate_rate_limit_state_between_tests():
    clients_before = test_client_snapshot()
    try:
        yield
    finally:
        close_test_clients_since(clients_before)
        with db() as conn:
            conn.execute("DELETE FROM rate_limit_buckets")
            conn.execute("DELETE FROM security_events")


@pytest.fixture(scope="session")
def admin():
    # The TestClient context runs the FastAPI lifespan so schema migrations,
    # runtime semaphores and shutdown cleanup match a real server process.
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
        assert len(enabled.json()["recovery_codes"]) == 12
        yield client
