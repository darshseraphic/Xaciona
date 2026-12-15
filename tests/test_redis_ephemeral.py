from __future__ import annotations

import pytest

from app import redis_ephemeral as redis_store


def test_redis_url_requires_dedicated_acl_user_and_password():
    with pytest.raises(RuntimeError, match="dedicated ACL"):
        redis_store._validate_url("redis://default:secret@127.0.0.1:6379/0")
    with pytest.raises(RuntimeError, match="username and password"):
        redis_store._validate_url("redis://127.0.0.1:6379/0")


def test_non_loopback_redis_requires_tls():
    with pytest.raises(RuntimeError, match="must use rediss"):
        redis_store._validate_url("redis://xaciona:secret@redis.internal:6379/0")
    redis_store._validate_url("rediss://xaciona:secret@redis.internal:6379/0")


def test_local_redis_url_is_allowed_with_acl_identity():
    redis_store._validate_url("redis://xaciona:secret@127.0.0.1:6379/0")
    redis_store._validate_url("redis://xaciona:secret@localhost:6379/0")


class FakeRedis:
    def __init__(self):
        self.calls = []
        self.responses = [0, 60, 60, 1]

    def eval(self, *args):
        self.calls.append(("eval", args))
        script = str(args[0])
        if "user_id" in script and "expires_at" in script:
            return 1
        if "HINCRBY" in script:
            return 1
        return self.responses.pop(0)

    def delete(self, key):
        self.calls.append(("delete", key))
        return 1

    def hget(self, key, field):
        self.calls.append(("hget", key, field))
        return {"user_id": "42", "expires_at": "1900000000"}.get(field)


@pytest.fixture
def fake_redis(monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(redis_store, "_CLIENT", client)
    monkeypatch.setattr(redis_store, "_AVAILABLE", True)
    monkeypatch.setattr(redis_store, "_PREFIX", "xaciona-test")
    yield client
    monkeypatch.setattr(redis_store, "_CLIENT", None)
    monkeypatch.setattr(redis_store, "_AVAILABLE", False)


def test_redis_keys_are_namespaced_and_use_supplied_fingerprints(fake_redis):
    assert redis_store.consume_request_budget("a" * 64, 30, 300, 1000) == 0
    assert redis_store.record_failure("b" * 64, 5, 600, 1000) == 60
    assert redis_store.check_failure("b" * 64, 1000) == 60
    assert redis_store.clear_failure("b" * 64) is True
    for _, args in [call for call in fake_redis.calls if call[0] == "eval"]:
        key = args[2]
        assert key.startswith("xaciona-test:")
        assert "192.0.2.1" not in key
        assert "username" not in key


def test_login_challenge_cache_stores_only_user_and_expiry_metadata(fake_redis):
    assert redis_store.cache_login_challenge("c" * 64, 42, 1900000000, 1899999700) is True
    assert redis_store.get_login_challenge("c" * 64) == (42, 1900000000)
    assert redis_store.record_login_challenge_attempt("c" * 64) == 1
    assert redis_store.clear_login_challenge("c" * 64) is True
    assert all("opaque-fingerprint" not in str(call) for call in fake_redis.calls)


def test_redis_unavailable_returns_none_for_database_fallback(monkeypatch):
    monkeypatch.setattr(redis_store, "_CLIENT", None)
    monkeypatch.setattr(redis_store, "_AVAILABLE", False)
    assert redis_store.record_failure("d" * 64, 5, 600, 1000) is None
    assert redis_store.check_failure("d" * 64, 1000) is None
    assert redis_store.record_login_challenge_attempt("d" * 64) is None


def test_redis_rejects_non_hmac_fingerprints():
    with pytest.raises(ValueError, match="SHA-256 HMAC"):
        redis_store.record_failure("raw-user-name", 5, 600, 1000)


def test_redis_tls_verification_cannot_be_disabled_in_query_parameters():
    with pytest.raises(RuntimeError, match="certificate verification cannot be disabled"):
        redis_store._validate_url(
            "rediss://xaciona:secret@redis.internal:6379/0?ssl_cert_reqs=none"
        )
    with pytest.raises(RuntimeError, match="hostname verification cannot be disabled"):
        redis_store._validate_url(
            "rediss://xaciona:secret@redis.internal:6379/0?ssl_check_hostname=false"
        )
    with pytest.raises(RuntimeError, match="certificate verification cannot be disabled"):
        redis_store._validate_url(
            "rediss://xaciona:secret@redis.internal:6379/0?ssl%5Fcert%5Freqs=none"
        )


def test_redis_url_rejects_malformed_port_and_fragment():
    with pytest.raises(RuntimeError, match="invalid host or port"):
        redis_store._validate_url("rediss://xaciona:secret@redis.internal:99999/0")
    with pytest.raises(RuntimeError, match="must not contain a fragment"):
        redis_store._validate_url("redis://xaciona:secret@127.0.0.1:6379/0#fragment")


class BrokenRedis:
    def eval(self, *args):
        raise OSError("do not disclose connection secrets")


def test_redis_runtime_failure_opens_database_fallback_circuit(monkeypatch):
    pool = type("Pool", (), {"disconnect": lambda self: None})()
    monkeypatch.setattr(redis_store, "_CLIENT", BrokenRedis())
    monkeypatch.setattr(redis_store, "_POOL", pool)
    monkeypatch.setattr(redis_store, "_AVAILABLE", True)
    assert redis_store.record_failure("e" * 64, 5, 600, 1000) is None
    assert redis_store.status()["available"] is False
    # Subsequent operations immediately use the database fallback and do not
    # keep attempting the failed Redis socket.
    assert redis_store.record_failure("e" * 64, 5, 600, 1000) is None
    assert redis_store._CLIENT is None
    assert redis_store._POOL is None
