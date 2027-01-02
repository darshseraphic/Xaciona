"""Persistent, database-backed rate limiting for XACIONA.

The service intentionally stores only HMAC fingerprints for limiter keys. Raw
credentials, cookies, TOTP codes, and full IP addresses are never written to
rate-limit buckets or security-event records.
"""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import stat
import threading
import time
from pathlib import Path
from typing import Iterable

from .config import DATA_DIR
from .db import db, get_database_backend
from .audit import write_event as _write_audit_event
from . import redis_ephemeral

log = logging.getLogger("xaciona.security.rate_limit")

KEY_PATH = DATA_DIR / "rate_limit.key"
EVENT_RETENTION_SECONDS = 30 * 86400
BUCKET_RETENTION_SECONDS = 7 * 86400
COOLDOWN_STEPS = (60, 5 * 60, 15 * 60, 60 * 60)
_KEY_LOCK = threading.Lock()
_KEY: bytes | None = None

# Fixed, conservative first-release defaults. Admin visibility is read-only;
# bounded policy editing can be introduced after live validation.
POLICIES: dict[str, dict] = {
    "websocket_send_user": {"label": "WebSocket sends per user", "kind": "request", "limit": 10, "period": 10, "description": "Burst of 10 sends, replenished at 1 per second (60 per minute) across sessions."},
    "websocket_send_session": {"label": "WebSocket sends per session", "kind": "request", "limit": 6, "period": 9, "description": "Burst of 6 sends, replenished at 1 per 1.5 seconds (40 per minute) across tabs."},
    "setup_source": {"label": "First-run administrator setup", "kind": "request", "limit": 5, "period": 900, "description": "5 setup requests per 15 minutes per source address; successful setup remains one-time only."},
    "login_source": {"label": "Password login requests per source", "kind": "request", "limit": 30, "period": 300, "description": "30 attempts per 5 minutes per source address."},
    "totp_source": {"label": "2FA verification requests per source", "kind": "request", "limit": 30, "period": 300, "description": "30 attempts per 5 minutes per source address."},
    "signup_source": {"label": "Signup requests", "kind": "request", "limit": 5, "period": 1800, "description": "5 requests per 30 minutes, plus a 20-per-day ceiling."},
    "signup_daily_source": {"label": "Signup daily ceiling", "kind": "request", "limit": 20, "period": 86400, "description": "20 requests per day per source address."},
    "join_status_source": {"label": "Join-request status polling", "kind": "request", "limit": 30, "period": 60, "description": "30 status checks per minute per source address."},
    "join_resubmit_source": {"label": "Join-request resubmission", "kind": "request", "limit": 10, "period": 1800, "description": "10 requests per 30 minutes per source address."},
    "sensitive_source": {"label": "Sensitive account operations", "kind": "request", "limit": 20, "period": 900, "description": "20 password/2FA-protected account operations per 15 minutes per source address."},
    "admin_sensitive_source": {"label": "Administrative sensitive operations", "kind": "request", "limit": 30, "period": 900, "description": "30 state-changing administrative operations per 15 minutes per administrator and source address."},
    "upload_start_user": {"label": "Upload initialization", "kind": "request", "limit": 10, "period": 60, "description": "10 upload starts per minute per user; existing concurrency and storage limits still apply."},
    "login_pair_failures": {"label": "Failed password attempts per source/account", "kind": "failure", "limit": 5, "period": 600, "description": "5 failures per 10 minutes; cooldown progresses from 1 minute to at most 1 hour."},
    "login_account_failures": {"label": "Failed password attempts per account", "kind": "failure", "limit": 10, "period": 900, "description": "10 failures per 15 minutes across source addresses; incorrect attempts are throttled while valid credentials may still sign in."},
    "totp_pair_failures": {"label": "Failed 2FA attempts per source/account", "kind": "failure", "limit": 5, "period": 600, "description": "5 failures per 10 minutes across all login challenges from the same source."},
    "totp_account_failures": {"label": "Failed 2FA attempts per account", "kind": "failure", "limit": 10, "period": 900, "description": "10 failures per 15 minutes across source addresses; a valid fresh code may still complete sign-in."},
    "reauth_pair_failures": {"label": "Failed sensitive re-authentication", "kind": "failure", "limit": 5, "period": 900, "description": "5 failures per 15 minutes per user/source pair."},
    "reauth_account_failures": {"label": "Failed sensitive re-authentication per account", "kind": "failure", "limit": 10, "period": 900, "description": "10 failures per 15 minutes across source addresses."},
    "join_token_resubmit": {"label": "Join-request resubmission per token", "kind": "request", "limit": 3, "period": 86400, "description": "3 resubmissions per 24 hours per request token."},
    "join_token_status": {"label": "Join-request status per token", "kind": "request", "limit": 60, "period": 60, "description": "60 status checks per minute per request token."},
}


def initialize_key() -> None:
    """Load or create the dedicated HMAC key and detect accidental replacement.

    A keyed integrity marker is stored in server_settings. This catches not only
    a missing key while limiter state exists, but also an operator accidentally
    replacing the file with a different 32-byte value.
    """
    global _KEY
    with _KEY_LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if KEY_PATH.exists():
            try:
                key = KEY_PATH.read_bytes()
            except OSError as exc:
                raise RuntimeError(f"Cannot read the XACIONA rate-limit key at {KEY_PATH}: {exc}") from exc
            if len(key) != 32:
                raise RuntimeError(
                    f"The XACIONA rate-limit key at {KEY_PATH} is invalid. Restore the original 32-byte key from backup; do not replace it while rate-limit state exists."
                )
        else:
            if getattr(get_database_backend(), "name", "") == "postgresql":
                raise RuntimeError("The staged PostgreSQL rate-limit key is missing; automatic key generation is disabled for PG-7.")
            with db() as conn:
                bucket_count = int(conn.execute("SELECT COUNT(*) FROM rate_limit_buckets").fetchone()[0])
                marker = conn.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchone()
            if bucket_count or marker:
                raise RuntimeError(
                    f"The XACIONA rate-limit key is missing while persistent rate-limit state exists. Restore data/rate_limit.key from the same backup as the database; refusing to silently reset protection state."
                )
            key = secrets.token_bytes(32)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            try:
                fd = os.open(KEY_PATH, flags, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(key)
                    handle.flush()
                    os.fsync(handle.fileno())
            except FileExistsError:
                key = KEY_PATH.read_bytes()
            except OSError as exc:
                raise RuntimeError(f"Cannot securely create the XACIONA rate-limit key at {KEY_PATH}: {exc}") from exc
            if len(key) != 32:
                raise RuntimeError("The XACIONA rate-limit key could not be initialized safely")
            if os.name == "posix":
                try:
                    os.chmod(KEY_PATH, stat.S_IRUSR | stat.S_IWUSR)
                except OSError:
                    log.warning("Could not restrict permissions on %s; protect this file using host permissions", KEY_PATH)
            log.info("Created dedicated XACIONA rate-limit key at %s", KEY_PATH)

        if os.name == "posix":
            try:
                os.chmod(KEY_PATH, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                log.warning("Could not restrict permissions on %s; protect this file using host permissions", KEY_PATH)

        expected_marker = hmac.new(key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest()
        with db() as conn:
            marker = conn.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchone()
            if marker and not hmac.compare_digest(str(marker["value"]), expected_marker):
                raise RuntimeError(
                    "The XACIONA rate-limit key does not match this database. Restore data/rate_limit.key and the database from the same backup; refusing to reset persistent protection state."
                )
            if not marker:
                if getattr(get_database_backend(), "name", "") == "postgresql":
                    raise RuntimeError("The PostgreSQL rate-limit integrity marker is missing; run the controlled PG-7.2 marker bootstrap.")
                conn.execute(
                    "INSERT INTO server_settings (key,value,updated_at,updated_by_user_id) VALUES ('rate_limit_key_check',?,?,NULL)",
                    (expected_marker, int(time.time())),
                )
        _KEY = key


def _key() -> bytes:
    if _KEY is None:
        initialize_key()
    assert _KEY is not None
    return _KEY


def fingerprint(scope: str, raw_key: str) -> str:
    message = f"{scope}\0{raw_key}".encode("utf-8", "replace")
    return hmac.new(_key(), message, hashlib.sha256).hexdigest()


def mask_address(address: str | None) -> str:
    """Mask IPv4's last octet and IPv6's host portion before event retention."""
    value = (address or "").strip()
    if not value:
        return "unknown"
    try:
        import ipaddress
        parsed = ipaddress.ip_address(value)
        if parsed.version == 4:
            parts = value.split(".")
            return ".".join(parts[:3] + ["0"])
        network = ipaddress.ip_network(f"{parsed}/64", strict=False)
        return str(network.network_address) + "/64"
    except ValueError:
        # Test clients and local transports can use non-IP labels. Do not persist
        # arbitrary header input here; retain only a generic marker.
        return "local/unknown"


def _event(c, scope: str, key_hash: str, event_type: str, retry_after: int,
           source_hint: str | None = None, actor_user_id: int | None = None,
           metadata: dict | None = None, timestamp: int | None = None) -> None:
    ts = int(timestamp if timestamp is not None else time.time())
    # Deduplicate repeated denials for a given bucket to keep the audit table
    # useful under automated floods rather than turning it into a request log.
    previous = c.execute(
        "SELECT created_at FROM security_events WHERE scope=? AND key_fingerprint=? AND event_type=? ORDER BY id DESC LIMIT 1",
        (scope, key_hash[:20], event_type),
    ).fetchone()
    if previous and ts - int(previous["created_at"]) < 60:
        return
    masked_source = mask_address(source_hint)
    safe_metadata = metadata or {}
    c.execute(
        "INSERT INTO security_events (created_at,scope,event_type,key_fingerprint,source_hint,retry_after,actor_user_id,metadata_json) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (ts, scope, event_type, key_hash[:20], masked_source, max(0, int(retry_after)),
         actor_user_id, json.dumps(safe_metadata, separators=(",", ":"), sort_keys=True)),
    )
    _write_audit_event(
        c,
        event_type="rate_limit_cooldown_started" if event_type == "cooldown_started" else "rate_limit_request_throttled",
        result="denied", actor_user_id=actor_user_id, source_hint=masked_source,
        metadata={"scope": scope, "fingerprint": key_hash[:20], "retry_after": max(0, int(retry_after)), **safe_metadata},
        severity="high" if event_type == "cooldown_started" else "medium",
        timestamp=ts,
    )


def _lock_rate_limit_bucket(conn, scope: str, key_hash: str) -> None:
    """Serialize mutations of one durable bucket on PostgreSQL.

    The primary key protects duplicate rows but does not prevent two concurrent
    readers from both observing the same token balance before an UPSERT. A
    transaction-scoped advisory lock makes the read/compute/write operation
    serial for the exact (scope, fingerprint) pair without blocking unrelated
    buckets. SQLite already serializes writers through BEGIN IMMEDIATE.
    """
    if getattr(get_database_backend(), "name", "") == "postgresql":
        # PostgreSQL text cannot contain NUL bytes. Encode the scope to keep
        # the advisory lock key unambiguous and compatible with psycopg.
        scope_component = scope.encode("utf-8").hex()
        lock_key = f"xaciona-rate-limit-v1:{scope_component}:{key_hash}"
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))",
            (lock_key,),
        )


def consume_request_budget(scope: str, raw_key: str, limit: int, period_seconds: int,
                           *, source_hint: str | None = None, timestamp: int | None = None) -> int:
    """Consume a durable DB token and an optional Redis auth guard.

    PostgreSQL/SQLite remains authoritative. Redis is an additional
    cross-worker guard for login and TOTP request budgets; an outage simply
    falls back to the already-persistent database bucket.
    """
    if limit < 1 or period_seconds < 1:
        raise ValueError("Rate-limit budgets must have positive limits and periods")
    ts = int(timestamp if timestamp is not None else time.time())
    key_hash = fingerprint(scope, raw_key)
    refill_per_second = float(limit) / float(period_seconds)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        _lock_rate_limit_bucket(c, scope, key_hash)
        row = c.execute("SELECT tokens,updated_at FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                        (scope, key_hash)).fetchone()
        if row is None:
            tokens = float(limit)
            updated_at = ts
        else:
            previous_time = int(row["updated_at"])
            elapsed = max(0, ts - previous_time)
            tokens = min(float(limit), max(0.0, float(row["tokens"]) + elapsed * refill_per_second))
            updated_at = max(previous_time, ts)
        if tokens >= 1.0:
            tokens -= 1.0
            database_retry = 0
        else:
            database_retry = max(1, int((1.0 - tokens) / refill_per_second) + 1)
        c.execute(
            "INSERT INTO rate_limit_buckets (scope,key_hash,tokens,updated_at,window_started_at,counter,consecutive_failures,blocked_until,penalty_level) "
            "VALUES (?,?,?, ?,0,0,0,0,0) ON CONFLICT(scope,key_hash) DO UPDATE SET tokens=excluded.tokens,updated_at=excluded.updated_at",
            (scope, key_hash, tokens, updated_at),
        )
        if database_retry:
            _event(c, scope, key_hash, "request_throttled", database_retry, source_hint,
                   metadata={"limit": limit, "period_seconds": period_seconds}, timestamp=ts)

    redis_retry = 0
    if scope in {"login_source", "totp_source"}:
        value = redis_ephemeral.consume_request_budget(key_hash, limit, period_seconds, ts)
        redis_retry = max(0, int(value or 0))
    return max(database_retry, redis_retry)


def consume_request_budgets(budgets: Iterable[tuple[str, str]], *,
                            timestamp: int | None = None, connection=None) -> int:
    """Consume configured request policies together, using one transaction.

    A rejected request consumes no tokens from the other buckets. Locks are
    acquired in a stable order across workers. Keys are stored as HMACs only.
    """
    entries = []
    for scope, raw_key in budgets:
        policy = POLICIES[scope]
        if policy["kind"] != "request":
            raise ValueError("A request policy is required")
        entries.append((scope, fingerprint(scope, raw_key), policy["limit"], policy["period"]))
    if len({(scope, key) for scope, key, _, _ in entries}) != len(entries):
        raise ValueError("Duplicate rate-limit bucket")
    if not entries:
        return 0
    ts = int(timestamp if timestamp is not None else time.time())
    pending = []
    retry = 0
    # A caller may include quota consumption in its own fresh transaction.
    # It must commit even on denial so the audit event is retained.
    with (db() if connection is None else nullcontext(connection)) as c:
        # SQLite needs the writer reservation before reading. PostgreSQL
        # starts a transaction on the first statement and uses the individual
        # advisory locks below, avoiding the global BEGIN IMMEDIATE lock.
        if getattr(get_database_backend(), "name", "") != "postgresql":
            c.execute("BEGIN IMMEDIATE")
        ordered = sorted(entries)
        for scope, key, _, _ in ordered:
            _lock_rate_limit_bucket(c, scope, key)
        # Read the locked buckets together to avoid one database round trip
        # per bucket. Only the placeholder count is constructed dynamically.
        predicates = " OR ".join("(scope=? AND key_hash=?)" for _ in ordered)
        keys = tuple(value for scope, key, _, _ in ordered for value in (scope, key))
        rows = c.execute(
            "SELECT scope,key_hash,tokens,updated_at FROM rate_limit_buckets WHERE " + predicates,
            keys,
        ).fetchall()
        existing = {(row["scope"], row["key_hash"]): row for row in rows}
        for scope, key, limit, period in ordered:
            row = existing.get((scope, key))
            previous = int(row["updated_at"]) if row else ts
            tokens = (min(float(limit), max(0.0, float(row["tokens"]) +
                      max(0, ts - previous) * limit / period)) if row else float(limit))
            if tokens < 1:
                retry = max(retry, max(1, max(0, previous - ts) +
                                       math.ceil((1 - tokens) * period / limit)))
            pending.append((scope, key, tokens, max(ts, previous), limit, period))
        if retry:
            for scope, key, tokens, _, limit, period in pending:
                if tokens < 1:
                    _event(c, scope, key, "request_throttled", retry, None,
                           metadata={"limit": limit, "period_seconds": period}, timestamp=ts)
            return retry
        values = ",".join("(?,?,?,?,0,0,0,0,0)" for _ in pending)
        parameters = tuple(value for scope, key, tokens, updated, _, _ in pending
                           for value in (scope, key, tokens - 1, updated))
        c.execute(
            "INSERT INTO rate_limit_buckets (scope,key_hash,tokens,updated_at,window_started_at,counter,consecutive_failures,blocked_until,penalty_level) "
            "VALUES " + values + " ON CONFLICT(scope,key_hash) DO UPDATE SET tokens=excluded.tokens,updated_at=excluded.updated_at",
            parameters,
        )
    return 0


def failure_block_remaining(scope: str, raw_key: str, *, timestamp: int | None = None) -> int:
    ts = int(timestamp if timestamp is not None else time.time())
    key_hash = fingerprint(scope, raw_key)
    with db() as c:
        row = c.execute("SELECT blocked_until FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                        (scope, key_hash)).fetchone()
    return max(0, int(row["blocked_until"] or 0) - ts) if row else 0


def check_failure_rules(rules: Iterable[tuple[str, str]], *, timestamp: int | None = None) -> int:
    """Return the longest DB or Redis cooldown for the supplied failure buckets."""
    ts = int(timestamp if timestamp is not None else time.time())
    remaining = 0
    for scope, raw_key in rules:
        key_hash = fingerprint(scope, raw_key)
        remaining = max(remaining, failure_block_remaining(scope, raw_key, timestamp=ts))
        redis_remaining = redis_ephemeral.check_failure(key_hash, ts)
        remaining = max(remaining, int(redis_remaining or 0))
    return remaining


def record_failures(rules: Iterable[tuple[str, str, int, int]], *, source_hint: str | None = None,
                    actor_user_id: int | None = None, timestamp: int | None = None) -> int:
    """Atomically record multiple related failures and return the longest cooldown."""
    ts = int(timestamp if timestamp is not None else time.time())
    rule_list = list(rules)
    remaining = 0
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        for scope, raw_key, threshold, window_seconds in rule_list:
            if threshold < 1 or window_seconds < 1:
                raise ValueError("Failure thresholds and windows must be positive")
            key_hash = fingerprint(scope, raw_key)
            _lock_rate_limit_bucket(c, scope, key_hash)
            row = c.execute(
                "SELECT window_started_at,counter,blocked_until,penalty_level FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                (scope, key_hash),
            ).fetchone()
            if row and int(row["blocked_until"] or 0) > ts:
                remaining = max(remaining, int(row["blocked_until"]) - ts)
                continue
            window_start = int(row["window_started_at"] or 0) if row else 0
            count = int(row["counter"] or 0) if row else 0
            penalty = int(row["penalty_level"] or 0) if row else 0
            if not window_start or ts < window_start or ts - window_start >= window_seconds:
                window_start, count = ts, 0
            count += 1
            blocked_until = 0
            if count >= threshold:
                cooldown = COOLDOWN_STEPS[min(max(0, penalty), len(COOLDOWN_STEPS) - 1)]
                blocked_until = ts + cooldown
                penalty = min(penalty + 1, len(COOLDOWN_STEPS) - 1)
                _event(c, scope, key_hash, "cooldown_started", cooldown, source_hint,
                       actor_user_id=actor_user_id,
                       metadata={"threshold": threshold, "window_seconds": window_seconds,
                                  "penalty_level": penalty}, timestamp=ts)
                remaining = max(remaining, cooldown)
                count = 0
                window_start = ts
            c.execute(
                "INSERT INTO rate_limit_buckets (scope,key_hash,tokens,updated_at,window_started_at,counter,consecutive_failures,blocked_until,penalty_level) "
                "VALUES (?,?,0,?,?,?,?,?,?) ON CONFLICT(scope,key_hash) DO UPDATE SET "
                "updated_at=excluded.updated_at,window_started_at=excluded.window_started_at,counter=excluded.counter,"
                "consecutive_failures=excluded.consecutive_failures,blocked_until=excluded.blocked_until,penalty_level=excluded.penalty_level",
                (scope, key_hash, ts, window_start, count, count, blocked_until, penalty),
            )
    # Redis is a separate, disposable cross-worker guard. It never replaces
    # the persistent cooldown state above and failures fall back to the DB.
    for scope, raw_key, threshold, window_seconds in rule_list:
        redis_retry = redis_ephemeral.record_failure(
            fingerprint(scope, raw_key), threshold, window_seconds, ts
        )
        remaining = max(remaining, int(redis_retry or 0))
    return remaining


def clear_failure_buckets(rules: Iterable[tuple[str, str]]) -> None:
    rule_list = list(rules)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        for scope, raw_key in rule_list:
            c.execute("DELETE FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                      (scope, fingerprint(scope, raw_key)))
    for scope, raw_key in rule_list:
        redis_ephemeral.clear_failure(fingerprint(scope, raw_key))


def cache_login_challenge(token_hash: str, user_id: int, expires_at: int) -> None:
    redis_ephemeral.cache_login_challenge(
        fingerprint("login_challenge_cache", token_hash), user_id, expires_at, int(time.time())
    )


def get_login_challenge_cache(token_hash: str) -> tuple[int, int] | None:
    return redis_ephemeral.get_login_challenge(fingerprint("login_challenge_cache", token_hash))


def record_login_challenge_attempt(token_hash: str) -> int | None:
    return redis_ephemeral.record_login_challenge_attempt(fingerprint("login_challenge_cache", token_hash))


def clear_login_challenge_cache(token_hash: str) -> None:
    redis_ephemeral.clear_login_challenge(fingerprint("login_challenge_cache", token_hash))


def cleanup_rate_limit_data(timestamp: int | None = None) -> tuple[int, int]:
    ts = int(timestamp if timestamp is not None else time.time())
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        stale_bucket_keys = [
            (row["scope"], row["key_hash"])
            for row in c.execute(
                "SELECT scope,key_hash FROM rate_limit_buckets "
                "WHERE updated_at<? AND blocked_until<=? LIMIT 2000",
                (ts - BUCKET_RETENTION_SECONDS, ts),
            ).fetchall()
        ]
        if stale_bucket_keys:
            c.executemany(
                "DELETE FROM rate_limit_buckets WHERE scope=? AND key_hash=?",
                stale_bucket_keys,
            )
            buckets = len(stale_bucket_keys)
        else:
            buckets = 0
        stale_event_ids = [row[0] for row in c.execute(
            "SELECT id FROM security_events WHERE created_at<? ORDER BY id LIMIT 2000",
            (ts - EVENT_RETENTION_SECONDS,),
        ).fetchall()]
        if stale_event_ids:
            c.executemany(
                "DELETE FROM security_events WHERE id=?",
                [(event_id,) for event_id in stale_event_ids],
            )
            events = len(stale_event_ids)
        else:
            events = 0
        if getattr(get_database_backend(), "name", "") == "postgresql":
            c.execute("SELECT xaciona.pg7_set_rate_limit_cleanup_at(?,?)", (str(ts), ts))
        else:
            c.execute(
                "INSERT INTO server_settings (key,value,updated_at,updated_by_user_id) VALUES ('rate_limit_last_cleanup_at',?,?,NULL) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at,updated_by_user_id=NULL",
                (str(ts), ts),
            )
    return int(buckets or 0), int(events or 0)


def dashboard_summary(timestamp: int | None = None) -> dict:
    ts = int(timestamp if timestamp is not None else time.time())
    with db() as c:
        active = int(c.execute("SELECT COUNT(*) FROM rate_limit_buckets WHERE blocked_until>?", (ts,)).fetchone()[0])
        one_hour = c.execute(
            "SELECT scope,COUNT(*) AS total FROM security_events WHERE created_at>=? GROUP BY scope",
            (ts - 3600,),
        ).fetchall()
        one_day = c.execute(
            "SELECT scope,COUNT(*) AS total FROM security_events WHERE created_at>=? GROUP BY scope",
            (ts - 86400,),
        ).fetchall()
        rows = c.execute(
            "SELECT id,created_at,scope,event_type,key_fingerprint,source_hint,retry_after FROM security_events "
            "ORDER BY id DESC LIMIT 30"
        ).fetchall()
        cleanup_row = c.execute("SELECT value FROM server_settings WHERE key='rate_limit_last_cleanup_at'").fetchone()
    def counts(rows):
        return {str(row["scope"]): int(row["total"]) for row in rows}
    events = [{
        "id": int(row["id"]), "created_at": int(row["created_at"]),
        "scope": str(row["scope"]), "event_type": str(row["event_type"]),
        "fingerprint": str(row["key_fingerprint"]), "source": str(row["source_hint"] or "unknown"),
        "retry_after": int(row["retry_after"] or 0),
    } for row in rows]
    cooldowns = []
    with db() as c:
        for row in c.execute(
            "SELECT scope,key_hash,blocked_until,penalty_level FROM rate_limit_buckets WHERE blocked_until>? ORDER BY blocked_until DESC LIMIT 50",
            (ts,),
        ).fetchall():
            cooldowns.append({"scope": row["scope"], "fingerprint": row["key_hash"][:20],
                              "blocked_until": int(row["blocked_until"]),
                              "retry_after": max(0, int(row["blocked_until"]) - ts),
                              "penalty_level": int(row["penalty_level"] or 0)})
    return {
        "protection_active": True,
        "storage": "PostgreSQL" if get_database_backend().name == "postgresql" else "SQLite",
        "active_cooldowns": active,
        "events_1h": counts(one_hour),
        "events_24h": counts(one_day),
        "recent_events": events,
        "active_cooldown_details": cooldowns,
        "policies": {name: dict(policy) for name, policy in POLICIES.items()},
        "last_cleanup_at": int(cleanup_row["value"]) if cleanup_row and str(cleanup_row["value"]).isdigit() else None,
        "event_retention_days": EVENT_RETENTION_SECONDS // 86400,
        "bucket_retention_days": BUCKET_RETENTION_SECONDS // 86400,
    }
