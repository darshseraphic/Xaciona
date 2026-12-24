"""Centralized, privacy-conscious and tamper-evident security audit logging."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
import time
from typing import Any

from .config import DATA_DIR

AUDIT_KEY_PATH = DATA_DIR / "audit.key"
AUDIT_KEY_BYTES = 32
AUDIT_RETENTION_SECONDS = 365 * 86400
_KEY_LOCK = threading.Lock()
_SENSITIVE_KEY = re.compile(r"(password|passwd|secret|token|cookie|authorization|csrf|recovery|totp|credential|private.?key|session.?id|(^|_)(code|otp)($|_))", re.I)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

SEVERITY_ORDER = {"informational": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


def _postgresql_backend_active() -> bool:
    """Return whether the currently configured application backend is PostgreSQL."""
    try:
        from .db import get_database_backend
        return getattr(get_database_backend(), "name", "") == "postgresql"
    except Exception:
        return False


def _normalize_source_hint(value: str | None) -> str:
    """Persist only a masked IP prefix or a generic transport marker.

    Accept already-masked IPv6 values (for example ``2001:db8::/64``) because
    existing request helpers may mask the source before it reaches this module.
    """
    import ipaddress

    raw = (value or "").strip()
    if not raw or raw in {"unknown", "local/unknown"}:
        return raw or "unknown"
    try:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            address = ipaddress.ip_network(raw, strict=False).network_address
        if address.version == 4:
            parts = str(address).split(".")
            return ".".join(parts[:3] + ["0"])
        network = ipaddress.ip_network(f"{address}/64", strict=False)
        return str(network.network_address) + "/64"
    except ValueError:
        return "local/unknown"


def _read_key() -> bytes:
    try:
        key = AUDIT_KEY_PATH.read_bytes()
    except OSError as exc:
        raise RuntimeError(
            f"Cannot read the XACIONA audit key at {AUDIT_KEY_PATH}. Restore data/audit.key from the same backup as the database."
        ) from exc
    if len(key) != AUDIT_KEY_BYTES:
        raise RuntimeError(
            f"The XACIONA audit key at {AUDIT_KEY_PATH} is invalid. Restore its original 32-byte value from backup."
        )
    return key


def initialize_audit_key(conn) -> None:
    """Load and verify the audit key; PostgreSQL must never auto-bootstrap it."""
    if _postgresql_backend_active():
        if not AUDIT_KEY_PATH.is_file():
            raise RuntimeError("The staged XACIONA audit key is missing; PostgreSQL cannot generate a replacement.")
        key = _read_key()
        marker = conn.execute("SELECT value FROM security_state WHERE key='audit_key_check'").fetchone()
        expected = hmac.new(key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
        if not marker or not hmac.compare_digest(str(marker["value"]), expected):
            raise RuntimeError("The staged XACIONA audit key does not match the PostgreSQL integrity marker.")
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _KEY_LOCK:
        if not AUDIT_KEY_PATH.exists():
            has_chain = bool(conn.execute(
                "SELECT 1 FROM security_audit_events WHERE event_hash IS NOT NULL LIMIT 1"
            ).fetchone())
            has_checkpoints = bool(conn.execute("SELECT 1 FROM security_audit_checkpoints LIMIT 1").fetchone())
            has_chain_state = bool(conn.execute("SELECT 1 FROM security_audit_chain_state WHERE id=1").fetchone())
            if has_chain or has_checkpoints or has_chain_state:
                raise RuntimeError(
                    "The XACIONA audit key is missing while tamper-evident audit state exists. "
                    "Restore data/audit.key and the database from the same backup; refusing to reset audit integrity."
                )
            key = secrets.token_bytes(AUDIT_KEY_BYTES)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            try:
                fd = os.open(AUDIT_KEY_PATH, flags, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(key)
                    handle.flush()
                    os.fsync(handle.fileno())
            except FileExistsError:
                key = _read_key()
            except OSError as exc:
                raise RuntimeError(f"Cannot securely create the XACIONA audit key at {AUDIT_KEY_PATH}: {exc}") from exc
        else:
            key = _read_key()
        if os.name == "posix":
            try:
                os.chmod(AUDIT_KEY_PATH, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass
        expected = hmac.new(key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
        marker = conn.execute("SELECT value FROM security_state WHERE key='audit_key_check'").fetchone()
        if marker and not hmac.compare_digest(str(marker["value"]), expected):
            raise RuntimeError(
                "The XACIONA audit key does not match this database. Restore data/audit.key and the database from the same backup."
            )
        if not marker:
            conn.execute(
                "INSERT INTO security_state (key,value,updated_at) VALUES ('audit_key_check',?,?)",
                (expected, int(time.time())),
            )


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _legacy_row_payload(row) -> dict[str, Any]:
    return {
        "id": int(row["id"]), "created_at": int(row["created_at"]),
        # Snapshot IDs survive ON DELETE SET NULL on the legacy FK columns.
        "actor_user_id": row["actor_id_snapshot"], "target_user_id": row["target_id_snapshot"],
        "event_type": str(row["event_type"]), "action_scope": str(row["action_scope"] or ""),
        "result": str(row["result"]), "source_hint": str(row["source_hint"] or "unknown"),
        "metadata_json": str(row["metadata_json"] or "{}"),
    }


def _legacy_digest(conn, key: bytes, last_event_id: int) -> str:
    digest = hmac.new(key, b"xaciona-audit-legacy-prefix-v1\0", hashlib.sha256)
    rows = conn.execute(
        "SELECT id,created_at,actor_id_snapshot,target_id_snapshot,event_type,action_scope,result,source_hint,metadata_json "
        "FROM security_audit_events WHERE id<=? AND event_hash IS NULL ORDER BY id",
        (last_event_id,),
    )
    for row in rows:
        digest.update(_canonical(_legacy_row_payload(row)))
        digest.update(b"\n")
    return digest.hexdigest()


def _checkpoint_payload(*, checkpoint_id: int | None, created_at: int, kind: str,
                        last_event_id: int, chain_head: str, legacy_digest: str | None,
                        previous_checkpoint_hash: str | None) -> dict[str, Any]:
    return {
        "id": checkpoint_id, "created_at": int(created_at), "kind": kind,
        "last_event_id": int(last_event_id), "chain_head": chain_head,
        "legacy_digest": legacy_digest, "previous_checkpoint_hash": previous_checkpoint_hash,
    }


def _state_mac(key: bytes, last_event_id: int, chain_head: str) -> str:
    return hmac.new(key, b"xaciona-audit-state-v1\0" + _canonical({
        "id": 1, "last_event_id": int(last_event_id), "chain_head": chain_head,
    }), hashlib.sha256).hexdigest()


def initialize_audit_chain(conn) -> None:
    """Anchor pre-Layer-6 rows as a signed migration baseline and initialize the chain head."""
    key = _read_key()
    marker = conn.execute("SELECT value FROM security_state WHERE key='audit_key_check'").fetchone()
    expected_marker = hmac.new(key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
    if not marker or not hmac.compare_digest(str(marker["value"]), expected_marker):
        raise RuntimeError("The XACIONA audit key does not match this database; restore the matching key and database backup")
    state = conn.execute("SELECT * FROM security_audit_chain_state WHERE id=1").fetchone()
    if state:
        if _postgresql_backend_active():
            verification = verify_chain(conn)
            if verification.get("status") != "verified":
                raise RuntimeError("The PostgreSQL audit chain failed verification; refusing application startup.")
        return
    if _postgresql_backend_active():
        raise RuntimeError("The PostgreSQL audit chain has not been imported by PG-7.5; automatic initialization is disabled.")
    chained = conn.execute("SELECT 1 FROM security_audit_events WHERE event_hash IS NOT NULL LIMIT 1").fetchone()
    checkpoint = conn.execute("SELECT 1 FROM security_audit_checkpoints LIMIT 1").fetchone()
    if chained or checkpoint:
        raise RuntimeError("XACIONA audit chain state is missing or inconsistent; refusing to initialize a new chain over existing records.")

    last = conn.execute("SELECT COALESCE(MAX(id),0) AS last_id FROM security_audit_events").fetchone()
    last_event_id = int(last["last_id"] or 0)
    legacy_digest = _legacy_digest(conn, key, last_event_id)
    chain_head = hmac.new(
        key,
        b"xaciona-audit-baseline-v1\0" + _canonical({"last_event_id": last_event_id, "legacy_digest": legacy_digest}),
        hashlib.sha256,
    ).hexdigest()
    created_at = int(time.time())
    cursor = conn.execute(
        "INSERT INTO security_audit_checkpoints (created_at,kind,last_event_id,chain_head,legacy_digest,previous_checkpoint_hash,checkpoint_hash) "
        "VALUES (?,?,?,?,?,?,?) RETURNING id",
        (created_at, "layer6_migration_baseline", last_event_id, chain_head, legacy_digest, None, ""),
    )
    checkpoint_id = int(cursor.lastrowid)
    payload = _checkpoint_payload(
        checkpoint_id=checkpoint_id, created_at=created_at, kind="layer6_migration_baseline",
        last_event_id=last_event_id, chain_head=chain_head, legacy_digest=legacy_digest,
        previous_checkpoint_hash=None,
    )
    checkpoint_mac = hmac.new(key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256).hexdigest()
    conn.execute("UPDATE security_audit_checkpoints SET checkpoint_hash=? WHERE id=?", (checkpoint_mac, checkpoint_id))
    conn.execute(
        "INSERT INTO security_audit_chain_state (id,last_event_id,chain_head,state_mac,updated_at) VALUES (1,?,?,?,?)",
        (last_event_id, chain_head, _state_mac(key, last_event_id, chain_head), created_at),
    )


def sanitize_metadata(metadata: dict | None) -> dict[str, Any]:
    """Keep small, structured metadata while dropping secrets and unbounded user content."""
    if not isinstance(metadata, dict):
        return {}
    output: dict[str, Any] = {}
    for raw_key, value in list(metadata.items())[:32]:
        key = _CONTROL_CHARS.sub("", str(raw_key))[:64]
        if not key or _SENSITIVE_KEY.search(key):
            continue
        output[key] = _sanitize_value(value, depth=0)
    return output


def _sanitize_value(value: Any, depth: int) -> Any:
    if depth >= 3:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        cleaned = _CONTROL_CHARS.sub(" ", value).strip()
        return cleaned[:256]
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        return sanitize_metadata(value)
    return _CONTROL_CHARS.sub(" ", str(value))[:128]


def classify_severity(event_type: str, result: str) -> str:
    name = (event_type or "").casefold()
    if any(part in name for part in ("audit_integrity_failed", "audit_key_missing", "audit_logging_unavailable", "audit_chain_state_invalid")):
        return "critical"
    if result in {"failure", "denied"}:
        if name in {"login_failed", "login_second_factor", "step_up_verification", "csrf_token_invalid", "origin_check_failed"}:
            return "medium"
        if any(part in name for part in ("login", "totp", "administrator", "admin_", "csrf", "origin", "host", "setup", "step_up")):
            return "high"
        return "medium"
    if any(part in name for part in ("administrator_role", "admin_account_password_reset", "admin_account_deleted", "admin_account_created", "admin_2fa_offline_recovery")):
        return "high"
    if name.startswith(("admin_", "administrator_")):
        return "medium"
    if name.startswith(("login", "password", "totp", "session", "rate_limit", "csrf", "host", "origin", "websocket")):
        return "low"
    return "informational"


def _event_payload(row) -> dict[str, Any]:
    return {
        "id": int(row["id"]), "created_at": int(row["created_at"]),
        "actor_id_snapshot": row["actor_id_snapshot"], "target_id_snapshot": row["target_id_snapshot"],
        "actor_username": row["actor_username"], "target_username": row["target_username"],
        "event_type": str(row["event_type"]), "action_scope": str(row["action_scope"] or ""),
        "result": str(row["result"]), "severity": str(row["severity"]),
        "source_hint": str(row["source_hint"] or "unknown"),
        "correlation_id": row["correlation_id"], "session_fingerprint": row["session_fingerprint"],
        "resource_type": row["resource_type"], "resource_id": row["resource_id"],
        "reason_code": row["reason_code"], "metadata_json": str(row["metadata_json"] or "{}"),
        "previous_hash": row["previous_hash"],
    }


def write_event(conn, *, event_type: str, result: str, actor_user_id: int | None = None,
                target_user_id: int | None = None, action_scope: str = "", metadata: dict | None = None,
                source_hint: str = "local/unknown", correlation_id: str | None = None,
                session_token: str | None = None, session_fingerprint: str | None = None,
                resource_type: str | None = None,
                resource_id: str | int | None = None, reason_code: str | None = None,
                severity: str | None = None, timestamp: int | None = None) -> int:
    """Append one audit record; PostgreSQL writes are serialized by a definer function."""
    key = _read_key()
    marker = conn.execute("SELECT value FROM security_state WHERE key='audit_key_check'").fetchone()
    expected_marker = hmac.new(key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
    if not marker or not hmac.compare_digest(str(marker["value"]), expected_marker):
        raise RuntimeError("The XACIONA audit key does not match this database; restore the matching key and database backup")

    created_at = int(timestamp if timestamp is not None else time.time())
    normalized_result = result if result in {"success", "failure", "denied", "revoked"} else "failure"
    normalized_type = _CONTROL_CHARS.sub("", str(event_type or "unknown"))[:120] or "unknown"
    normalized_scope = _CONTROL_CHARS.sub("", str(action_scope or ""))[:160]
    safe_metadata = sanitize_metadata(metadata)
    metadata_json = _canonical(safe_metadata).decode("utf-8")
    level = severity if severity in SEVERITY_ORDER else classify_severity(normalized_type, normalized_result)
    actor_username = None
    target_username = None
    if actor_user_id is not None:
        user = conn.execute("SELECT username FROM users WHERE id=?", (int(actor_user_id),)).fetchone()
        actor_username = str(user["username"]) if user else None
    if target_user_id is not None:
        user = conn.execute("SELECT username FROM users WHERE id=?", (int(target_user_id),)).fetchone()
        target_username = str(user["username"]) if user else None
    resource_type_value = _CONTROL_CHARS.sub("", str(resource_type or ""))[:64] or None
    resource_id_value = _CONTROL_CHARS.sub("", str(resource_id))[:128] if resource_id is not None else None
    reason_code_value = _CONTROL_CHARS.sub("", str(reason_code or ""))[:96] or None
    correlation_value = _CONTROL_CHARS.sub("", str(correlation_id or ""))[:64] or None
    fingerprint_value = _CONTROL_CHARS.sub("", str(session_fingerprint or ""))[:64] or None
    if session_token and not fingerprint_value:
        fingerprint_value = hmac.new(key, b"xaciona-audit-session-v1\0" + session_token.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:32]
    source_value = _normalize_source_hint(_CONTROL_CHARS.sub("", str(source_hint or "unknown"))[:80])

    if _postgresql_backend_active():
        # This SECURITY DEFINER call locks the authoritative chain-state row. The
        # application signs the canonical event with its protected audit key; SQL
        # validates the predecessor/high-water mark and performs an atomic append.
        state = conn.execute("SELECT * FROM xaciona.pg7_lock_audit_chain_state()").fetchone()
        if not state:
            raise RuntimeError("The PostgreSQL audit chain is not initialized; refusing an unprotected audit append.")
        expected_state_mac = _state_mac(key, int(state["last_event_id"]), str(state["chain_head"]))
        if not hmac.compare_digest(str(state["state_mac"]), expected_state_mac):
            raise RuntimeError("The PostgreSQL audit chain state MAC is invalid; refusing to append.")
        max_row = conn.execute("SELECT COALESCE(MAX(id),0) AS max_id FROM security_audit_events").fetchone()
        event_id = max(int(state["last_event_id"]) + 1, int(max_row["max_id"] or 0) + 1)
        previous_hash = str(state["chain_head"])
        event_row = {
            "id": event_id, "created_at": created_at,
            "actor_id_snapshot": actor_user_id, "target_id_snapshot": target_user_id,
            "actor_username": actor_username, "target_username": target_username,
            "event_type": normalized_type, "action_scope": normalized_scope,
            "result": normalized_result, "severity": level, "source_hint": source_value,
            "correlation_id": correlation_value, "session_fingerprint": fingerprint_value,
            "resource_type": resource_type_value, "resource_id": resource_id_value,
            "reason_code": reason_code_value, "metadata_json": metadata_json,
            "previous_hash": previous_hash,
        }
        event_hash = hmac.new(key, b"xaciona-audit-event-v1\0" + _canonical(event_row), hashlib.sha256).hexdigest()
        state_mac = _state_mac(key, event_id, event_hash)
        alert_excluded = {"login_failed", "login_second_factor", "step_up_verification", "origin_check_failed", "csrf_token_invalid"}
        alert_required = level == "critical" or (level == "high" and normalized_result in {"failure", "denied"} and normalized_type not in alert_excluded)
        alert_title = f"{normalized_type.replace('_', ' ').strip().title()} ({normalized_result})"[:180] if alert_required else None
        alert_details = _canonical({"event_type": normalized_type, "result": normalized_result}).decode("utf-8") if alert_required else None
        result_row = conn.execute(
            "SELECT xaciona.pg7_append_audit_event(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) AS event_id",
            (event_id, created_at, actor_user_id, target_user_id, normalized_type, normalized_scope, normalized_result,
             source_value, metadata_json, level, correlation_value, fingerprint_value, resource_type_value,
             resource_id_value, reason_code_value, actor_username, target_username, actor_user_id, target_user_id,
             previous_hash, event_hash, state_mac, created_at, alert_required, alert_title, alert_details),
        ).fetchone()
        return int(result_row["event_id"] if hasattr(result_row, "keys") else result_row[0])

    # SQLite serializes writers with a no-op UPDATE before reading the chain head.
    conn.execute("UPDATE security_audit_chain_state SET updated_at=updated_at WHERE id=1")
    state = conn.execute("SELECT * FROM security_audit_chain_state WHERE id=1").fetchone()
    if not state:
        raise RuntimeError("XACIONA audit chain is not initialized; refusing to write an unprotected audit record")
    expected_state_mac = _state_mac(key, int(state["last_event_id"]), str(state["chain_head"]))
    if not hmac.compare_digest(str(state["state_mac"]), expected_state_mac):
        raise RuntimeError("XACIONA audit chain state integrity check failed; refusing to append new events")
    previous_hash = str(state["chain_head"])
    max_row = conn.execute("SELECT COALESCE(MAX(id),0) AS max_id FROM security_audit_events").fetchone()
    event_id = max(int(state["last_event_id"]) + 1, int(max_row["max_id"] or 0) + 1)
    conn.execute(
        "INSERT INTO security_audit_events (id,created_at,actor_user_id,target_user_id,event_type,action_scope,result,source_hint,metadata_json,"
        "severity,correlation_id,session_fingerprint,resource_type,resource_id,reason_code,actor_username,target_username,"
        "actor_id_snapshot,target_id_snapshot,previous_hash,event_hash) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
        (event_id, created_at, actor_user_id, target_user_id, normalized_type, normalized_scope, normalized_result,
         source_value, metadata_json, level, correlation_value, fingerprint_value, resource_type_value,
         resource_id_value, reason_code_value, actor_username, target_username, actor_user_id, target_user_id, previous_hash),
    )
    row = conn.execute("SELECT * FROM security_audit_events WHERE id=?", (event_id,)).fetchone()
    event_hash = hmac.new(key, b"xaciona-audit-event-v1\0" + _canonical(_event_payload(row)), hashlib.sha256).hexdigest()
    conn.execute("UPDATE security_audit_events SET event_hash=? WHERE id=?", (event_hash, event_id))
    conn.execute(
        "UPDATE security_audit_chain_state SET last_event_id=?,chain_head=?,state_mac=?,updated_at=? WHERE id=1",
        (event_id, event_hash, _state_mac(key, event_id, event_hash), created_at),
    )
    alert_excluded = {"login_failed", "login_second_factor", "step_up_verification", "origin_check_failed", "csrf_token_invalid"}
    if level == "critical" or (level == "high" and normalized_result in {"failure", "denied"} and normalized_type not in alert_excluded):
        _create_alert(conn, event_id, level, normalized_type, normalized_result, created_at)
    return event_id


def _create_alert(conn, event_id: int, severity: str, event_type: str, result: str, timestamp: int) -> None:
    title = f"{event_type.replace('_', ' ').strip().title()} ({result})"[:180]
    conn.execute(
        "INSERT INTO security_audit_alerts (created_at,severity,title,event_id,status,details_json) "
        "VALUES (?,?,?,?,'open',?)",
        (timestamp, severity, title, event_id, _canonical({"event_type": event_type, "result": result}).decode("utf-8")),
    )


def _checkpoint_mac(key: bytes, row) -> str:
    payload = _checkpoint_payload(
        checkpoint_id=int(row["id"]), created_at=int(row["created_at"]), kind=str(row["kind"]),
        last_event_id=int(row["last_event_id"]), chain_head=str(row["chain_head"]),
        legacy_digest=row["legacy_digest"], previous_checkpoint_hash=row["previous_checkpoint_hash"],
    )
    return hmac.new(key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256).hexdigest()


def verify_chain(conn) -> dict[str, Any]:
    """Verify key binding, checkpoints, migration baseline, retained records and chain tail."""
    try:
        key = _read_key()
        marker = conn.execute("SELECT value FROM security_state WHERE key='audit_key_check'").fetchone()
        expected_marker = hmac.new(key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
        if not marker or not hmac.compare_digest(str(marker["value"]), expected_marker):
            return {"status": "failed", "reason": "audit_key_database_mismatch", "checked_events": 0}
        checkpoints = conn.execute("SELECT * FROM security_audit_checkpoints ORDER BY id").fetchall()
        if not checkpoints:
            return {"status": "failed", "reason": "missing_checkpoint", "checked_events": 0}
        previous_checkpoint_hash = None
        for checkpoint in checkpoints:
            expected = _checkpoint_mac(key, checkpoint)
            if not hmac.compare_digest(str(checkpoint["checkpoint_hash"]), expected):
                return {"status": "failed", "reason": "checkpoint_signature_mismatch", "checkpoint_id": int(checkpoint["id"]), "checked_events": 0}
            stored_previous = checkpoint["previous_checkpoint_hash"]
            if stored_previous != previous_checkpoint_hash:
                return {"status": "failed", "reason": "checkpoint_chain_mismatch", "checkpoint_id": int(checkpoint["id"]), "checked_events": 0}
            previous_checkpoint_hash = str(checkpoint["checkpoint_hash"])

        latest = checkpoints[-1]
        if latest["kind"] == "layer6_migration_baseline":
            calculated_legacy = _legacy_digest(conn, key, int(latest["last_event_id"]))
            if not hmac.compare_digest(str(latest["legacy_digest"] or ""), calculated_legacy):
                return {"status": "failed", "reason": "legacy_baseline_mismatch", "checked_events": 0}
        elif latest["kind"] == "retention":
            resurrected = conn.execute(
                "SELECT id FROM security_audit_events WHERE id<=? LIMIT 1", (int(latest["last_event_id"]),)
            ).fetchone()
            if resurrected:
                return {"status": "failed", "reason": "retained_prefix_contains_archived_rows", "event_id": int(resurrected["id"]), "checked_events": 0}

        expected_previous = str(latest["chain_head"])
        checked = 0
        rows = conn.execute(
            "SELECT * FROM security_audit_events WHERE id>? ORDER BY id",
            (int(latest["last_event_id"]),),
        )
        last_id = int(latest["last_event_id"])
        for row in rows:
            if str(row["previous_hash"] or "") != expected_previous:
                return {"status": "failed", "reason": "event_previous_hash_mismatch", "event_id": int(row["id"]), "checked_events": checked}
            expected_hash = hmac.new(key, b"xaciona-audit-event-v1\0" + _canonical(_event_payload(row)), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(str(row["event_hash"] or ""), expected_hash):
                return {"status": "failed", "reason": "event_hash_mismatch", "event_id": int(row["id"]), "checked_events": checked}
            expected_previous = expected_hash
            last_id = int(row["id"])
            checked += 1

        state = conn.execute("SELECT * FROM security_audit_chain_state WHERE id=1").fetchone()
        if not state:
            return {"status": "failed", "reason": "missing_chain_state", "checked_events": checked}
        state_mac = _state_mac(key, int(state["last_event_id"]), str(state["chain_head"]))
        if not hmac.compare_digest(str(state["state_mac"]), state_mac):
            return {"status": "failed", "reason": "chain_state_signature_mismatch", "checked_events": checked}
        if int(state["last_event_id"]) != last_id or not hmac.compare_digest(str(state["chain_head"]), expected_previous):
            return {"status": "failed", "reason": "chain_tail_mismatch", "checked_events": checked}
        return {
            "status": "verified", "checked_events": checked,
            "last_event_id": int(state["last_event_id"]),
            "last_verified_at": int(time.time()),
            "legacy_baseline": latest["kind"] == "layer6_migration_baseline",
            "checkpoint_count": len(checkpoints),
        }
    except Exception as exc:
        return {"status": "failed", "reason": "verification_error", "detail": type(exc).__name__, "checked_events": 0}


def archive_expired_events(conn, timestamp: int | None = None) -> int:
    """Verify first, sign a retention checkpoint, then prune only an expired event prefix."""
    now = int(timestamp if timestamp is not None else time.time())
    verification = verify_chain(conn)
    if verification.get("status") != "verified":
        raise RuntimeError("Audit retention was skipped because integrity verification did not pass")
    cutoff = now - AUDIT_RETENTION_SECONDS
    rows = conn.execute("SELECT id,created_at,event_hash FROM security_audit_events ORDER BY id").fetchall()
    expired_prefix = []
    for row in rows:
        if int(row["created_at"]) >= cutoff:
            break
        expired_prefix.append(row)
    if not expired_prefix:
        return 0

    latest_checkpoint = conn.execute("SELECT * FROM security_audit_checkpoints ORDER BY id DESC LIMIT 1").fetchone()
    last_expired_id = int(expired_prefix[-1]["id"])
    checkpoint_event_id = last_expired_id
    if latest_checkpoint["kind"] == "layer6_migration_baseline" and last_expired_id <= int(latest_checkpoint["last_event_id"]):
        # The legacy prefix is protected by one aggregate migration digest. Do not
        # prune only part of it: keep the whole prefix until every baseline row has
        # crossed retention, then checkpoint and remove that prefix together.
        remaining_newer_legacy = conn.execute(
            "SELECT 1 FROM security_audit_events WHERE id<=? AND created_at>=? LIMIT 1",
            (int(latest_checkpoint["last_event_id"]), cutoff),
        ).fetchone()
        if remaining_newer_legacy:
            return 0
        checkpoint_event_id = int(latest_checkpoint["last_event_id"])
        chain_head = str(latest_checkpoint["chain_head"])
    else:
        expired_tail = conn.execute("SELECT event_hash FROM security_audit_events WHERE id=?", (last_expired_id,)).fetchone()
        if not expired_tail or not expired_tail["event_hash"]:
            raise RuntimeError("Cannot checkpoint an expired audit prefix with an unchained tail event")
        chain_head = str(expired_tail["event_hash"])

    key = _read_key()
    previous_checkpoint_hash = str(latest_checkpoint["checkpoint_hash"])
    if _postgresql_backend_active():
        checkpoint_id_row = conn.execute("SELECT xaciona.pg7_next_audit_checkpoint_id() AS checkpoint_id").fetchone()
        checkpoint_id = int(checkpoint_id_row["checkpoint_id"] if hasattr(checkpoint_id_row, "keys") else checkpoint_id_row[0])
        payload = _checkpoint_payload(
            checkpoint_id=checkpoint_id, created_at=now, kind="retention", last_event_id=checkpoint_event_id,
            chain_head=chain_head, legacy_digest=None, previous_checkpoint_hash=previous_checkpoint_hash,
        )
        checkpoint_mac = hmac.new(key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256).hexdigest()
        deleted = conn.execute(
            "SELECT xaciona.pg7_archive_audit_prefix(?,?,?,?,?,?,?,?) AS deleted_count",
            (now, checkpoint_id, checkpoint_event_id, chain_head, None, previous_checkpoint_hash, checkpoint_mac, last_expired_id),
        ).fetchone()
        return int(deleted["deleted_count"] if hasattr(deleted, "keys") else deleted[0])
    cursor = conn.execute(
        "INSERT INTO security_audit_checkpoints (created_at,kind,last_event_id,chain_head,legacy_digest,previous_checkpoint_hash,checkpoint_hash) "
        "VALUES (?,?,?,?,?,?,?) RETURNING id",
        (now, "retention", checkpoint_event_id, chain_head, None, previous_checkpoint_hash, ""),
    )
    checkpoint_id = int(cursor.lastrowid)
    payload = _checkpoint_payload(
        checkpoint_id=checkpoint_id, created_at=now, kind="retention", last_event_id=checkpoint_event_id,
        chain_head=chain_head, legacy_digest=None, previous_checkpoint_hash=previous_checkpoint_hash,
    )
    checkpoint_mac = hmac.new(key, b"xaciona-audit-checkpoint-v1\0" + _canonical(payload), hashlib.sha256).hexdigest()
    conn.execute("UPDATE security_audit_checkpoints SET checkpoint_hash=? WHERE id=?", (checkpoint_mac, checkpoint_id))
    conn.execute("DELETE FROM security_audit_events WHERE id<=?", (last_expired_id,))
    return len(expired_prefix)


def record_standalone_event(*, event_type: str, result: str, source_hint: str = "local/unknown",
                            metadata: dict | None = None, severity: str | None = None) -> None:
    """Best-effort audit helper for ASGI middleware rejection paths."""
    from .db import db
    value = _normalize_source_hint(source_hint)
    with db() as conn:
        recent = conn.execute(
            "SELECT 1 FROM security_audit_events WHERE event_type=? AND source_hint=? AND result=? AND created_at>=? LIMIT 1",
            (event_type, value, result, int(time.time()) - 60),
        ).fetchone()
        if recent:
            return
        write_event(conn, event_type=event_type, result=result, source_hint=value,
                    metadata=metadata, severity=severity)
