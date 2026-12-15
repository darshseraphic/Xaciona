"""Integration tests for this XACIONA subsystem."""
from __future__ import annotations

import pytest
from tests.helpers import TestClient, _FastAPITestClient, app, PW, login, _next, _test_totp_code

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



def test_rate_limit_dashboard_reports_selected_database_backend(monkeypatch):
    from types import SimpleNamespace
    from app import rate_limit

    monkeypatch.setattr(rate_limit, "get_database_backend", lambda: SimpleNamespace(name="postgresql"))
    summary = rate_limit.dashboard_summary()
    assert summary["storage"] == "PostgreSQL"

    monkeypatch.setattr(rate_limit, "get_database_backend", lambda: SimpleNamespace(name="sqlite"))
    summary = rate_limit.dashboard_summary()
    assert summary["storage"] == "SQLite"
