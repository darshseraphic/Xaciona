"""Optional Redis service for disposable authentication counters/challenge cache.

PostgreSQL remains authoritative for durable rate-limit state, account records,
TOTP secrets, session/revocation records and audit history. Redis only supplies a
short-lived, cross-worker secondary guard/cache. Every operation is best-effort:
if Redis is unavailable, the existing database-backed controls continue to run.

Configure explicitly with XACIONA_REDIS_ENABLED=1 and XACIONA_REDIS_URL. The
URL must identify a dedicated ACL user; non-loopback connections require TLS.
No URL, password, token, raw account identifier or raw IP is logged or stored
in Redis keys.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import threading
import time
from urllib.parse import parse_qsl, urlsplit
from typing import Any

log = logging.getLogger("xaciona.security.redis")

_CLIENT: Any | None = None
_POOL: Any | None = None
_LOCK = threading.RLock()
_ENABLED = False
_AVAILABLE = False
_PREFIX = "xaciona"
_MAX_CONNECTIONS = 16
_CONNECT_TIMEOUT = 1.0
_SOCKET_TIMEOUT = 1.0
_KEY_RETENTION_SECONDS = 7 * 86400
_WS_RECONNECT_AFTER = 0.0

# All keys are supplied through KEYS; scripts never construct untrusted keys.
_REQUEST_BUDGET_LUA = r"""
local limit = tonumber(ARGV[1])
local period = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local tokens = tonumber(redis.call('HGET', KEYS[1], 'tokens') or limit)
local updated = tonumber(redis.call('HGET', KEYS[1], 'updated_at') or now)
local elapsed = math.max(0, now - updated)
local refill = limit / period
 tokens = math.min(limit, math.max(0, tokens + elapsed * refill))
local retry = 0
if tokens >= 1 then
  tokens = tokens - 1
else
  retry = math.max(1, math.floor((1 - tokens) / refill) + 1)
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated_at', math.max(updated, now))
redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[4]) * 1000)
return retry
"""

_FAILURE_RECORD_LUA = r"""
local now = tonumber(ARGV[1])
local threshold = tonumber(ARGV[2])
local window = tonumber(ARGV[3])
local steps = {60, 300, 900, 3600}
local blocked_until = tonumber(redis.call('HGET', KEYS[1], 'blocked_until') or '0')
if blocked_until > now then return blocked_until - now end
local started = tonumber(redis.call('HGET', KEYS[1], 'window_started_at') or '0')
local counter = tonumber(redis.call('HGET', KEYS[1], 'counter') or '0')
local penalty = tonumber(redis.call('HGET', KEYS[1], 'penalty_level') or '0')
if started == 0 or now < started or (now - started) >= window then
  started = now
  counter = 0
end
counter = counter + 1
blocked_until = 0
local retry = 0
if counter >= threshold then
  local index = math.min(penalty, #steps - 1) + 1
  local cooldown = steps[index]
  blocked_until = now + cooldown
  penalty = math.min(penalty + 1, #steps - 1)
  counter = 0
  started = now
  retry = cooldown
end
redis.call('HSET', KEYS[1], 'window_started_at', started, 'counter', counter,
           'blocked_until', blocked_until, 'penalty_level', penalty)
redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[4]) * 1000)
return retry
"""

_FAILURE_CHECK_LUA = r"""
local now = tonumber(ARGV[1])
local blocked_until = tonumber(redis.call('HGET', KEYS[1], 'blocked_until') or '0')
return math.max(0, blocked_until - now)
"""

_CHALLENGE_CACHE_LUA = r"""
redis.call('HSET', KEYS[1], 'user_id', ARGV[1], 'expires_at', ARGV[2], 'attempts', 0)
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""

_CHALLENGE_ATTEMPT_LUA = r"""
if redis.call('EXISTS', KEYS[1]) == 0 then return -1 end
return redis.call('HINCRBY', KEYS[1], 'attempts', 1)
"""

# Both sorted sets share a Redis cluster hash tag. Redis time avoids clock
# differences between workers. Expired leases are removed on every operation.
_WS_LEASE_LUA = r"""
local now = tonumber(redis.call('TIME')[1])
local operation, lease = ARGV[1], ARGV[2]
local ttl = tonumber(ARGV[3])
for i=1,2 do redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now) end
if operation == 'release' then
  for i=1,2 do redis.call('ZREM', KEYS[i], lease) end
  return 1
end
if operation == 'renew' then
  for i=1,2 do if not redis.call('ZSCORE', KEYS[i], lease) then return 0 end end
elseif operation == 'acquire' then
  if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[4]) or
     redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[5]) then return 0 end
else return 0 end
for i=1,2 do
  redis.call('ZADD', KEYS[i], now + ttl, lease)
  redis.call('EXPIRE', KEYS[i], ttl * 2)
end
return 1
"""


def _enabled_from_environment() -> bool:
    value = os.environ.get("XACIONA_REDIS_ENABLED", "0").strip().casefold()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"", "0", "false", "no", "off"}:
        return False
    raise RuntimeError("XACIONA_REDIS_ENABLED must be a boolean value.")


def _validate_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
        # Accessing .port validates malformed/out-of-range ports. Do not include
        # parser exception text in errors because it may echo connection details.
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError("XACIONA_REDIS_URL contains an invalid host or port.") from exc
    if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
        raise RuntimeError("XACIONA_REDIS_URL must be a redis:// or rediss:// URL.")
    if not parsed.username or not parsed.password or parsed.username.casefold() == "default":
        raise RuntimeError("Redis must use a dedicated ACL username and password, not the default user.")
    if parsed.fragment:
        raise RuntimeError("XACIONA_REDIS_URL must not contain a fragment.")
    if port is not None and not 1 <= port <= 65535:
        raise RuntimeError("XACIONA_REDIS_URL contains an invalid port.")
    try:
        address = ipaddress.ip_address(parsed.hostname)
        is_loopback = address.is_loopback
    except ValueError:
        is_loopback = parsed.hostname.casefold() == "localhost"
    if parsed.scheme == "redis" and not is_loopback:
        raise RuntimeError("Non-loopback Redis connections must use rediss:// TLS.")

    # parse_qsl decodes percent-escaped parameter names/values. This prevents
    # encoded ssl_cert_reqs/ssl_check_hostname options from bypassing the TLS
    # verification policy before redis-py parses the same URL.
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        normalized_key = key.casefold()
        normalized_value = value.casefold()
        if normalized_key == "ssl_cert_reqs" and normalized_value not in {"required", "2"}:
            raise RuntimeError("Redis TLS certificate verification cannot be disabled.")
        if normalized_key == "ssl_check_hostname" and normalized_value not in {"true", "1"}:
            raise RuntimeError("Redis TLS hostname verification cannot be disabled.")


def initialize() -> bool:
    """Initialize optional Redis. DB-backed controls remain available on outage."""
    global _CLIENT, _POOL, _ENABLED, _AVAILABLE, _PREFIX, _MAX_CONNECTIONS
    global _CONNECT_TIMEOUT, _SOCKET_TIMEOUT
    with _LOCK:
        _ENABLED = _enabled_from_environment()
        if not _ENABLED:
            close()
            return False
        if _CLIENT is not None or _POOL is not None:
            close()
        url = os.environ.get("XACIONA_REDIS_URL", "")
        if not url:
            raise RuntimeError("XACIONA_REDIS_ENABLED is set, but XACIONA_REDIS_URL is missing.")
        _validate_url(url)
        try:
            _MAX_CONNECTIONS = min(64, max(2, int(os.environ.get("XACIONA_REDIS_MAX_CONNECTIONS", "16"))))
            _CONNECT_TIMEOUT = min(5.0, max(0.2, float(os.environ.get("XACIONA_REDIS_CONNECT_TIMEOUT", "1.0"))))
            _SOCKET_TIMEOUT = min(5.0, max(0.2, float(os.environ.get("XACIONA_REDIS_SOCKET_TIMEOUT", "1.0"))))
        except ValueError as exc:
            raise RuntimeError("Redis timeout/connection settings are invalid.") from exc
        prefix = os.environ.get("XACIONA_REDIS_KEY_PREFIX", "xaciona").strip()
        if not prefix or len(prefix) > 32 or not prefix.replace("_", "").replace("-", "").isalnum():
            raise RuntimeError("XACIONA_REDIS_KEY_PREFIX must be a short alphanumeric prefix.")
        _PREFIX = prefix
        try:
            import redis
        except ImportError as exc:
            raise RuntimeError("Redis is enabled but redis-py is not installed; install requirements-redis.txt.") from exc
        try:
            connection_options = {
                "decode_responses": True,
                "max_connections": _MAX_CONNECTIONS,
                "socket_connect_timeout": _CONNECT_TIMEOUT,
                "socket_timeout": _SOCKET_TIMEOUT,
                "health_check_interval": 30,
                "protocol": 2,
            }
            if urlsplit(url).scheme == "rediss":
                import ssl
                connection_options["ssl_cert_reqs"] = ssl.CERT_REQUIRED
                connection_options["ssl_check_hostname"] = True
            _POOL = redis.ConnectionPool.from_url(url, **connection_options)
            _CLIENT = redis.Redis(connection_pool=_POOL)
            _CLIENT.ping()
            _AVAILABLE = True
            log.info("Redis ephemeral authentication service initialized (key prefix=%s).", _PREFIX)
            return True
        except Exception as exc:
            _AVAILABLE = False
            _CLIENT = None
            if _POOL is not None:
                try:
                    _POOL.disconnect()
                except Exception:
                    pass
            _POOL = None
            log.warning(
                "Redis ephemeral authentication service is unavailable (%s); persistent database protections remain active.",
                type(exc).__name__,
            )
            return False


def close() -> None:
    global _CLIENT, _POOL, _AVAILABLE
    with _LOCK:
        client, pool = _CLIENT, _POOL
        _CLIENT = None
        _POOL = None
        _AVAILABLE = False
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if pool is not None:
            try:
                pool.disconnect()
            except Exception:
                pass


def status() -> dict[str, Any]:
    return {"enabled": bool(_ENABLED), "available": bool(_AVAILABLE), "authoritative": False}


def _key(namespace: str, fingerprint: str) -> str:
    if (not namespace.replace("_", "").isalnum() or len(fingerprint) != 64
            or any(character not in "0123456789abcdef" for character in fingerprint)):
        raise ValueError("Redis keys require an allowlisted namespace and a SHA-256 HMAC fingerprint.")
    return f"{_PREFIX}:{namespace}:{fingerprint}"


def _disable_after_error(client: Any, exc: Exception) -> None:
    """Open the DB-fallback circuit after a Redis runtime failure.

    Disabling the failed pool avoids turning a Redis outage into repeated
    per-request socket timeouts/log noise. Redis is reinitialized on the next
    application startup; persistent database controls remain active meanwhile.
    """
    global _CLIENT, _POOL, _AVAILABLE
    pool = None
    disabled = False
    with _LOCK:
        if _CLIENT is client:
            pool = _POOL
            _CLIENT = None
            _POOL = None
            _AVAILABLE = False
            disabled = True
    if not disabled:
        return
    if pool is not None:
        try:
            pool.disconnect()
        except Exception:
            pass
    log.warning(
        "Redis ephemeral service was disabled after an operation failure (%s); "
        "database-backed authentication protections remain active. Restart "
        "the application after Redis is restored to re-enable it.",
        type(exc).__name__,
    )


def _call(method: str, *args: Any) -> Any | None:
    client = _CLIENT if _AVAILABLE else None
    if client is None:
        return None
    try:
        return getattr(client, method)(*args)
    except Exception as exc:
        # Do not log connection details from Redis exceptions.
        _disable_after_error(client, exc)
        return None


def websocket_lease(operation: str, user_hash: str, session_hash: str, lease: str,
                    user_limit: int, session_limit: int) -> bool:
    """Atomically acquire, renew or release a shared WebSocket connection slot.

    Redis failure denies admission or renewal. Existing leases expire after
    60 seconds if a worker dies. Hashes are HMAC fingerprints, never cookies.
    """
    global _WS_RECONNECT_AFTER
    # The opt-in delivery service reconnects after outages. Shared admission
    # remains fail-closed until the verified Redis connection is restored.
    if (os.environ.get("XACIONA_WS_PUBSUB", "0").strip().lower() in {"1", "true", "yes", "on"}
            and _ENABLED and not _AVAILABLE):
        with _LOCK:
            if not _AVAILABLE and time.monotonic() >= _WS_RECONNECT_AFTER:
                _WS_RECONNECT_AFTER = time.monotonic() + 5
                initialize()
    if operation not in {"acquire", "renew", "release"}:
        raise ValueError("Invalid WebSocket lease operation")
    _key("ws_user", user_hash)
    _key("ws_session", session_hash)
    keys = [f"{_PREFIX}:{{ws-connections}}:user:{user_hash}",
            f"{_PREFIX}:{{ws-connections}}:session:{session_hash}"]
    result = _call("eval", _WS_LEASE_LUA, 2, *keys, operation, lease, 60,
                   user_limit, session_limit)
    return result == 1


def consume_request_budget(fingerprint: str, limit: int, period_seconds: int, now_epoch: int) -> int | None:
    retry = _call(
        "eval", _REQUEST_BUDGET_LUA, 1,
        _key("auth_budget", fingerprint), int(limit), int(period_seconds), int(now_epoch),
        max(_KEY_RETENTION_SECONDS, int(period_seconds) * 2),
    )
    return int(retry) if retry is not None else None


def record_failure(fingerprint: str, threshold: int, window_seconds: int, now_epoch: int) -> int | None:
    retry = _call(
        "eval", _FAILURE_RECORD_LUA, 1,
        _key("auth_fail", fingerprint), int(now_epoch), int(threshold), int(window_seconds), _KEY_RETENTION_SECONDS,
    )
    return int(retry) if retry is not None else None


def check_failure(fingerprint: str, now_epoch: int) -> int | None:
    retry = _call("eval", _FAILURE_CHECK_LUA, 1, _key("auth_fail", fingerprint), int(now_epoch))
    return int(retry) if retry is not None else None


def clear_failure(fingerprint: str) -> bool | None:
    result = _call("delete", _key("auth_fail", fingerprint))
    return bool(result) if result is not None else None


def cache_login_challenge(fingerprint: str, user_id: int, expires_at: int, now_epoch: int) -> bool | None:
    ttl = max(1, min(300, int(expires_at) - int(now_epoch)))
    result = _call(
        "eval", _CHALLENGE_CACHE_LUA, 1, _key("auth_challenge", fingerprint),
        int(user_id), int(expires_at), ttl,
    )
    return bool(result) if result is not None else None


def get_login_challenge(fingerprint: str) -> tuple[int, int] | None:
    key = _key("auth_challenge", fingerprint)
    user_id = _call("hget", key, "user_id")
    expires_at = _call("hget", key, "expires_at")
    if user_id is None or expires_at is None:
        return None
    try:
        user_id_i, expires_at_i = int(user_id), int(expires_at)
        if user_id_i <= 0 or expires_at_i <= 0:
            return None
        return user_id_i, expires_at_i
    except (ValueError, TypeError):
        return None


def record_login_challenge_attempt(fingerprint: str) -> int | None:
    value = _call("eval", _CHALLENGE_ATTEMPT_LUA, 1, _key("auth_challenge", fingerprint))
    if value is None or int(value) < 0:
        return None
    return int(value)


def clear_login_challenge(fingerprint: str) -> bool | None:
    result = _call("delete", _key("auth_challenge", fingerprint))
    return bool(result) if result is not None else None
