"""PG-7.1 read-only security, cryptographic-key and audit-integrity preflight.

This module only reads the SQLite source, PostgreSQL staging target and key-file
metadata/contents. It never initializes keys, writes integrity markers, alters
permissions, applies DDL, migrates records or changes SQLite/target data.
Only sanitized counts, booleans, reasons and SHA-256 reconciliation digests are
written to the operator report; secret values and security tokens are excluded.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import os
import re
import sqlite3
import stat
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from app.database.backends.postgresql_schema import validate_postgresql_schema

PHASE = "PG-7.1"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_REPORT_BYTES = 3_000_000

# These sequences back append-only audit-chain tables. The runtime role must not
# allocate IDs directly; PG-7.6 will expose narrowly scoped owner-controlled
# append functions instead. Telemetry and recovery-code rows are different:
# the application currently inserts those directly and needs sequence USAGE.
PROTECTED_AUDIT_SEQUENCE_TABLES = frozenset({
    "security_audit_events",
    "security_audit_checkpoints",
    "security_audit_alerts",
})

# Non-zero values in this set are integrity defects. Other semantic counters
# are operational inventory (e.g. valid active grants, open alerts, or rows
# eligible for a future retention policy) and must not block a read-only scan.
BLOCKING_SOURCE_SEMANTICS = frozenset({
    "invalid_rate_limit_fingerprints",
    "invalid_security_event_fingerprints",
    "malformed_security_event_metadata",
    "invalid_totp_recovery_code_hashes",
    "invalid_verification_grant_hashes",
    "invalid_verification_grant_windows",
    "invalid_audit_results",
    "malformed_audit_metadata",
    "invalid_audit_severity",
    "malformed_audit_alert_details",
    "totp_enabled_without_secret",
    "totp_secret_without_enabled_flag",
})

SECURITY_TABLES: dict[str, tuple[str, ...]] = {
    "rate_limit_buckets": (
        "scope", "key_hash", "tokens", "updated_at", "window_started_at",
        "counter", "consecutive_failures", "blocked_until", "penalty_level",
    ),
    "security_events": (
        "id", "created_at", "scope", "event_type", "key_fingerprint",
        "source_hint", "retry_after", "actor_user_id", "metadata_json",
    ),
    "totp_recovery_codes": ("id", "user_id", "code_hash", "created_at", "used_at"),
    "security_verification_grants": (
        "token_hash", "user_id", "session_id", "action_scope", "issued_at",
        "expires_at", "consumed_at",
    ),
    "security_audit_events": (
        "id", "created_at", "actor_user_id", "target_user_id", "event_type",
        "action_scope", "result", "source_hint", "metadata_json", "severity",
        "correlation_id", "session_fingerprint", "resource_type", "resource_id",
        "reason_code", "actor_username", "target_username", "actor_id_snapshot",
        "target_id_snapshot", "previous_hash", "event_hash",
    ),
    "security_audit_checkpoints": (
        "id", "created_at", "kind", "last_event_id", "chain_head", "legacy_digest",
        "previous_checkpoint_hash", "checkpoint_hash",
    ),
    "security_audit_chain_state": ("id", "last_event_id", "chain_head", "state_mac", "updated_at"),
    "security_audit_alerts": (
        "id", "created_at", "severity", "title", "event_id", "status",
        "acknowledged_at", "acknowledged_by_user_id", "details_json",
    ),
    "security_state": ("key", "value", "updated_at"),
}

ORDER_BY: dict[str, tuple[str, ...]] = {
    # TOTP continuity is cross-checked against the PG-4 users table, which is
    # intentionally not part of the PG-7 security-table migration inventory.
    "users": ("id",),
    "rate_limit_buckets": ("scope", "key_hash"),
    "security_events": ("id",),
    "totp_recovery_codes": ("id",),
    "security_verification_grants": ("token_hash",),
    "security_audit_events": ("id",),
    "security_audit_checkpoints": ("id",),
    "security_audit_chain_state": ("id",),
    "security_audit_alerts": ("id",),
    "security_state": ("key",),
}

KEYS = {
    "audit": {"filename": "audit.key", "length": 32, "marker_domain": b"xaciona-audit-key-integrity-v1"},
    "rate_limit": {"filename": "rate_limit.key", "length": 32, "marker_domain": b"xaciona-rate-limit-key-integrity-v1"},
    "totp": {"filename": "totp.key", "length": None, "marker_domain": None},
}

REQUIRED_SOURCE_COLUMNS: dict[str, frozenset[str]] = {
    "users": frozenset({"id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter"}),
    "sessions": frozenset({"user_id", "session_id", "expires_at"}),
    "server_settings": frozenset({"key", "value", "updated_at"}),
    **{name: frozenset(columns) for name, columns in SECURITY_TABLES.items()},
}


class PG71PreflightError(RuntimeError):
    """Sanitized PG-7.1 error safe for operator output."""


@dataclass(frozen=True, slots=True)
class KeyMaterial:
    name: str
    path: Path
    present: bool
    valid_format: bool
    data: bytes | None
    size_bytes: int | None
    reparse_point: bool


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_path(path: Path, label: str, *, must_exist: bool = True) -> Path:
    absolute = Path(os.path.abspath(os.fspath(path)))
    components = [absolute, *absolute.parents]
    for component in reversed(components):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if component == absolute and must_exist:
                raise PG71PreflightError(f"{label} is unavailable.")
            continue
        except OSError as exc:
            raise PG71PreflightError(f"{label} path could not be inspected safely.") from exc
        if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
            raise PG71PreflightError(f"{label} contains a symbolic link or Windows reparse point.")
    if not absolute.exists():
        if must_exist:
            raise PG71PreflightError(f"{label} is unavailable.")
        return absolute
    info = absolute.lstat()
    return absolute.resolve(strict=True)


def _readonly_sqlite_uri(path: Path) -> str:
    # pathlib emits a platform-correct file URI (including file:///C:/... on
    # Windows); the explicit mode=ro query prevents accidental creation.
    return f"{path.resolve(strict=True).as_uri()}?mode=ro"


def open_source_readonly(path: Path) -> sqlite3.Connection:
    safe = _safe_path(path, "SQLite security source")
    if not stat.S_ISREG(safe.stat().st_mode):
        raise PG71PreflightError("SQLite security source must be a regular file.")
    try:
        conn = sqlite3.connect(_readonly_sqlite_uri(safe), uri=True, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        if int(conn.execute("PRAGMA query_only").fetchone()[0]) != 1:
            conn.close()
            raise PG71PreflightError("SQLite read-only enforcement could not be confirmed.")
        conn.execute("BEGIN")
        return conn
    except PG71PreflightError:
        raise
    except sqlite3.Error as exc:
        raise PG71PreflightError("SQLite security source could not be opened as a read-only snapshot.") from exc


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if table not in REQUIRED_SOURCE_COLUMNS and table not in SECURITY_TABLES:
        raise PG71PreflightError("Internal PG-7 table allowlist validation failed.")
    return {str(row["name"]) for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _normal(value: Any) -> Any:
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, bytearray):
        return bytes(value)
    return value


def _hash_record(digest: Any, record: Sequence[Any]) -> None:
    digest.update(b"R")
    digest.update(len(record).to_bytes(4, "big"))
    for raw in record:
        value = _normal(raw)
        if value is None:
            tag, payload = b"N", b""
        elif isinstance(value, bytes):
            tag, payload = b"B", value
        elif isinstance(value, bool):
            tag, payload = b"I", ("1" if value else "0").encode("ascii")
        elif isinstance(value, int):
            tag, payload = b"I", str(value).encode("ascii")
        elif isinstance(value, float):
            tag, payload = b"F", repr(value).encode("ascii")
        else:
            tag, payload = b"S", str(value).encode("utf-8", "strict")
        digest.update(tag)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)


def _digest_table(conn: Any, table: str, columns: Sequence[str], *, schema: str | None = None) -> tuple[int, str]:
    prefix = f"{schema}." if schema else ""
    digest = hashlib.sha256()
    count = 0
    col_sql = ",".join(columns)
    order_sql = ",".join(ORDER_BY[table])
    for row in conn.execute(f"SELECT {col_sql} FROM {prefix}{table} ORDER BY {order_sql}"):
        _hash_record(digest, tuple(row[column] for column in columns))
        count += 1
    return count, digest.hexdigest()


def _count(conn: Any, query: str, params: Sequence[Any] = ()) -> int:
    row = conn.execute(query, params).fetchone()
    return int(row[0] or 0) if row is not None else 0


def _read_key(path: Path, key_name: str) -> KeyMaterial:
    safe = _safe_path(path, f"{key_name} key", must_exist=False)
    if not safe.exists():
        return KeyMaterial(key_name, path, False, False, None, None, False)
    info = safe.lstat()
    is_reparse = bool(stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400))
    if is_reparse or not stat.S_ISREG(info.st_mode):
        raise PG71PreflightError(f"{key_name} key must be a regular non-reparse file.")
    try:
        value = safe.read_bytes()
    except OSError as exc:
        raise PG71PreflightError(f"{key_name} key is not readable by the current Windows identity.") from exc
    if key_name in {"audit", "rate_limit"}:
        valid = len(value) == 32
    elif key_name == "totp":
        try:
            from cryptography.fernet import Fernet
            Fernet(value)
            valid = True
        except Exception:
            valid = False
    else:
        valid = False
    return KeyMaterial(key_name, safe, True, valid, value, len(value), is_reparse)


def _key_acl_report() -> dict[str, Any]:
    raw = os.environ.get("XACIONA_PG71_KEY_ACL_JSON", "").strip()
    if not raw:
        return {name: {"status": "not_checked", "acl_protected": None, "unexpected_allow_count": None} for name in KEYS}
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        raise PG71PreflightError("Windows key-file ACL assessment is malformed.")
    output: dict[str, Any] = {}
    for name in (*KEYS.keys(), "data_directory", "sqlite_database", "xaciona_root", "secrets_directory", "migrator_credential", "report_directory"):
        entry = payload.get(name, {}) if isinstance(payload, dict) else {}
        if not isinstance(entry, dict):
            raise PG71PreflightError("Windows key-file ACL assessment has an invalid shape.")
        unexpected = int(entry.get("unexpected_allow_count", 0))
        exists = bool(entry.get("exists", False))
        reparse = bool(entry.get("reparse_point", False))
        output[name] = {
            "status": "not_present" if not exists else ("insecure" if reparse or unexpected else "secure"),
            "acl_protected": bool(entry.get("acl_protected", False)) if exists else None,
            "unexpected_allow_count": unexpected if exists else 0,
            "reparse_point": reparse,
        }
    return output


def _marker_value(conn: Any, table: str, key: str, *, schema: str | None = None) -> str | None:
    prefix = f"{schema}." if schema else ""
    row = conn.execute(f"SELECT value FROM {prefix}{table} WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row is not None else None


def _validate_key_marker(key: KeyMaterial, marker: str | None, domain: bytes) -> str:
    if not key.present:
        return "missing"
    if not key.valid_format or key.data is None:
        return "invalid_key_format"
    if marker is None:
        return "marker_missing"
    expected = hmac.new(key.data, domain, hashlib.sha256).hexdigest()
    return "verified" if hmac.compare_digest(marker, expected) else "mismatch"


def _audit_chain_status(conn: Any, key: KeyMaterial, marker: str | None, *, schema: str | None = None,
                        allow_legacy_unanchored: bool = False,
                        allow_empty_pending_import: bool = False) -> dict[str, Any]:
    prefix = f"{schema}." if schema else ""
    events = _count(conn, f"SELECT COUNT(*) FROM {prefix}security_audit_events")
    chained = _count(conn, f"SELECT COUNT(*) FROM {prefix}security_audit_events WHERE event_hash IS NOT NULL")
    checkpoints = _count(conn, f"SELECT COUNT(*) FROM {prefix}security_audit_checkpoints")
    states = _count(conn, f"SELECT COUNT(*) FROM {prefix}security_audit_chain_state")
    if not (events or checkpoints or states or marker):
        return {"status": "not_initialized", "events": 0, "chained_events": 0, "checkpoints": 0, "chain_state_rows": 0}
    # A legacy-only prefix has no HMAC-chain state yet. The current application
    # explicitly anchors this prefix with a signed baseline; PG-7.1 records the
    # requirement without invoking that write path against SQLite.
    if events and checkpoints == 0 and states == 0 and chained == 0 and marker is None:
        if allow_legacy_unanchored:
            return {"status": "legacy_unanchored_baseline_required", "events": events, "chained_events": 0,
                    "checkpoints": 0, "chain_state_rows": 0}
    if not key.present or not key.valid_format or marker is None:
        return {"status": "blocked_key_or_marker_missing", "events": events, "chained_events": chained,
                "checkpoints": checkpoints, "chain_state_rows": states}
    marker_status = _validate_key_marker(key, marker, KEYS["audit"]["marker_domain"])
    if marker_status != "verified":
        return {"status": f"blocked_{marker_status}", "events": events, "chained_events": chained,
                "checkpoints": checkpoints, "chain_state_rows": states}
    # PG-7.2 installs the key-integrity marker while the PG-7.5 startup guard
    # deliberately keeps application startup blocked. A completely empty target
    # is valid only when the caller has independently validated that pending
    # staging guard. Any partial/non-empty chain continues through strict checks.
    if events == 0 and chained == 0 and checkpoints == 0 and states == 0 and allow_empty_pending_import:
        return {"status": "pending_pg7_5_import", "events": 0, "chained_events": 0,
                "checkpoints": 0, "chain_state_rows": 0, "key_marker": "verified"}
    if events and checkpoints == 0 and states == 0 and chained == 0 and marker is not None and allow_legacy_unanchored:
        return {"status": "legacy_unanchored_baseline_required", "events": events, "chained_events": 0,
                "checkpoints": 0, "chain_state_rows": 0}
    if checkpoints == 0 or states != 1:
        return {"status": "blocked_incomplete_chain_state", "events": events, "chained_events": chained,
                "checkpoints": checkpoints, "chain_state_rows": states}
    try:
        from app import audit as audit_module
        previous_path = audit_module.AUDIT_KEY_PATH
        audit_module.AUDIT_KEY_PATH = key.path
        try:
            verification = audit_module.verify_chain(conn)
        finally:
            audit_module.AUDIT_KEY_PATH = previous_path
    except Exception as exc:
        return {"status": "blocked_verification_error", "exception_type": type(exc).__name__,
                "events": events, "chained_events": chained, "checkpoints": checkpoints, "chain_state_rows": states}
    result = {
        "status": str(verification.get("status", "failed")),
        "reason": str(verification.get("reason", "")) if verification.get("status") != "verified" else None,
        "checked_events": int(verification.get("checked_events", 0)),
        "last_event_id": int(verification.get("last_event_id", 0)),
        "checkpoint_count": int(verification.get("checkpoint_count", 0)),
        "legacy_baseline": bool(verification.get("legacy_baseline", False)),
        "events": events,
        "chained_events": chained,
        "checkpoints": checkpoints,
        "chain_state_rows": states,
    }
    if result["status"] != "verified":
        result["status"] = "blocked_integrity_failure"
    return result


def _table_digest_inventory(conn: Any, *, schema: str | None = None) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for table, columns in SECURITY_TABLES.items():
        count, digest = _digest_table(conn, table, columns, schema=schema)
        output[table] = {"rows": count, "sha256": digest}
    return output


def _sqlite_source_checks(conn: sqlite3.Connection) -> dict[str, Any]:
    tables = _table_names(conn)
    missing_tables = sorted(set(REQUIRED_SOURCE_COLUMNS) - tables)
    missing_columns: dict[str, list[str]] = {}
    for table, required in REQUIRED_SOURCE_COLUMNS.items():
        if table in tables:
            missing = sorted(required - _columns(conn, table))
            if missing:
                missing_columns[table] = missing
    integrity_rows = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
    integrity_ok = integrity_rows == ["ok"]
    fk_violations = sum(1 for _ in conn.execute("PRAGMA foreign_key_check"))
    if missing_tables or missing_columns:
        raise PG71PreflightError("SQLite security schema is missing required tables or columns.")
    return {
        "integrity_check": "passed" if integrity_ok else "failed",
        "foreign_key_violations": fk_violations,
        "required_tables_present": len(REQUIRED_SOURCE_COLUMNS),
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
    }


def _source_relationships(conn: sqlite3.Connection, now: int) -> dict[str, int]:
    queries = {
        "security_events_missing_actor": "SELECT COUNT(*) FROM security_events e LEFT JOIN users u ON u.id=e.actor_user_id WHERE e.actor_user_id IS NOT NULL AND u.id IS NULL",
        "totp_codes_missing_user": "SELECT COUNT(*) FROM totp_recovery_codes r LEFT JOIN users u ON u.id=r.user_id WHERE u.id IS NULL",
        "verification_grants_missing_user": "SELECT COUNT(*) FROM security_verification_grants g LEFT JOIN users u ON u.id=g.user_id WHERE u.id IS NULL",
        "audit_missing_actor": "SELECT COUNT(*) FROM security_audit_events e LEFT JOIN users u ON u.id=e.actor_user_id WHERE e.actor_user_id IS NOT NULL AND u.id IS NULL",
        "audit_missing_target": "SELECT COUNT(*) FROM security_audit_events e LEFT JOIN users u ON u.id=e.target_user_id WHERE e.target_user_id IS NOT NULL AND u.id IS NULL",
        "alerts_missing_event": "SELECT COUNT(*) FROM security_audit_alerts a LEFT JOIN security_audit_events e ON e.id=a.event_id WHERE a.event_id IS NOT NULL AND e.id IS NULL",
        "alerts_missing_acknowledger": "SELECT COUNT(*) FROM security_audit_alerts a LEFT JOIN users u ON u.id=a.acknowledged_by_user_id WHERE a.acknowledged_by_user_id IS NOT NULL AND u.id IS NULL",
        "active_verification_grants_missing_session": "SELECT COUNT(*) FROM security_verification_grants g LEFT JOIN sessions s ON s.session_id=g.session_id AND s.user_id=g.user_id WHERE g.expires_at>? AND g.consumed_at IS NULL AND s.session_id IS NULL",
    }
    return {name: _count(conn, query, (now,) if "?" in query else ()) for name, query in queries.items()}


def _source_semantics(conn: sqlite3.Connection) -> dict[str, int]:
    now = int(time.time())
    return {
        "invalid_rate_limit_fingerprints": _count(conn, "SELECT COUNT(*) FROM rate_limit_buckets WHERE key_hash IS NULL OR length(key_hash)<>64 OR lower(key_hash) GLOB '*[^0-9a-f]*'"),
        # rate_limit._event deliberately stores only the first 20 hex chars of
        # the full bucket fingerprint in security_events; validating 64 here
        # would incorrectly reject every normal rate-limit event row.
        "invalid_security_event_fingerprints": _count(conn, "SELECT COUNT(*) FROM security_events WHERE key_fingerprint IS NULL OR length(key_fingerprint)<>20 OR lower(key_fingerprint) GLOB '*[^0-9a-f]*'"),
        "malformed_security_event_metadata": _count(conn, "SELECT COUNT(*) FROM security_events WHERE metadata_json IS NULL OR json_valid(metadata_json)<>1"),
        "invalid_totp_recovery_code_hashes": _count(conn, "SELECT COUNT(*) FROM totp_recovery_codes WHERE code_hash IS NULL OR length(code_hash)<>64 OR lower(code_hash) GLOB '*[^0-9a-f]*'"),
        "invalid_verification_grant_hashes": _count(conn, "SELECT COUNT(*) FROM security_verification_grants WHERE token_hash IS NULL OR length(token_hash)<>64 OR lower(token_hash) GLOB '*[^0-9a-f]*'"),
        "invalid_verification_grant_windows": _count(conn, "SELECT COUNT(*) FROM security_verification_grants WHERE expires_at<=issued_at OR (consumed_at IS NOT NULL AND consumed_at<issued_at)"),
        "invalid_audit_results": _count(conn, "SELECT COUNT(*) FROM security_audit_events WHERE result IS NULL OR result NOT IN ('success','failure','denied','revoked')"),
        "malformed_audit_metadata": _count(conn, "SELECT COUNT(*) FROM security_audit_events WHERE metadata_json IS NULL OR json_valid(metadata_json)<>1"),
        "invalid_audit_severity": _count(conn, "SELECT COUNT(*) FROM security_audit_events WHERE severity IS NULL OR severity NOT IN ('informational','low','medium','high','critical')"),
        "malformed_audit_alert_details": _count(conn, "SELECT COUNT(*) FROM security_audit_alerts WHERE details_json IS NULL OR json_valid(details_json)<>1"),
        "totp_enabled_without_secret": _count(conn, "SELECT COUNT(*) FROM users WHERE totp_enabled=1 AND (totp_secret_enc IS NULL OR length(totp_secret_enc)=0)"),
        "totp_secret_without_enabled_flag": _count(conn, "SELECT COUNT(*) FROM users WHERE totp_secret_enc IS NOT NULL AND length(totp_secret_enc)>0 AND totp_enabled<>1"),
        "expired_rate_limit_buckets": _count(conn, "SELECT COUNT(*) FROM rate_limit_buckets WHERE updated_at<? AND blocked_until<=?", (now - 7 * 86400, now)),
        "security_events_older_than_retention": _count(conn, "SELECT COUNT(*) FROM security_events WHERE created_at<?", (now - 30 * 86400,)),
        "audit_events_older_than_retention": _count(conn, "SELECT COUNT(*) FROM security_audit_events WHERE created_at<?", (now - 365 * 86400,)),
        "active_verification_grants": _count(conn, "SELECT COUNT(*) FROM security_verification_grants WHERE expires_at>? AND consumed_at IS NULL", (now,)),
        "expired_or_consumed_verification_grants": _count(conn, "SELECT COUNT(*) FROM security_verification_grants WHERE expires_at<=? OR consumed_at IS NOT NULL", (now,)),
        "unused_totp_recovery_codes": _count(conn, "SELECT COUNT(*) FROM totp_recovery_codes WHERE used_at IS NULL"),
        "consumed_totp_recovery_codes": _count(conn, "SELECT COUNT(*) FROM totp_recovery_codes WHERE used_at IS NOT NULL"),
        "open_audit_alerts": _count(conn, "SELECT COUNT(*) FROM security_audit_alerts WHERE status='open'"),
        "acknowledged_audit_alerts": _count(conn, "SELECT COUNT(*) FROM security_audit_alerts WHERE status='acknowledged'"),
    }


def _source_totp_material(conn: sqlite3.Connection) -> dict[str, Any]:
    columns = ("id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter")
    digest = hashlib.sha256()
    rows = 0
    enabled = 0
    active_secret = 0
    pending_secret = 0
    for row in conn.execute("SELECT " + ",".join(columns) + " FROM users ORDER BY id"):
        _hash_record(digest, tuple(row[column] for column in columns))
        rows += 1
        enabled += int(bool(row["totp_enabled"]))
        active_secret += int(row["totp_secret_enc"] is not None and len(row["totp_secret_enc"]) > 0)
        pending_secret += int(row["totp_pending_secret_enc"] is not None and len(row["totp_pending_secret_enc"]) > 0)
    return {"users": rows, "totp_enabled_users": enabled, "encrypted_active_secrets": active_secret,
            "encrypted_pending_secrets": pending_secret, "sha256": digest.hexdigest()}


def _verify_totp_ciphertexts(conn: sqlite3.Connection, key: KeyMaterial, required_count: int) -> dict[str, Any]:
    if required_count == 0 and not key.present:
        return {"status": "not_required_no_encrypted_secrets", "encrypted_values_checked": 0, "decrypt_failures": 0}
    if not key.present or not key.valid_format or key.data is None:
        return {"status": "blocked_key_missing_or_invalid", "encrypted_values_checked": 0, "decrypt_failures": required_count}
    try:
        from cryptography.fernet import Fernet
        fernet = Fernet(key.data)
    except Exception:
        return {"status": "blocked_key_invalid", "encrypted_values_checked": 0, "decrypt_failures": required_count}
    checked = 0
    failures = 0
    query = "SELECT totp_secret_enc,totp_pending_secret_enc FROM users WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL"
    for row in conn.execute(query):
        for field in ("totp_secret_enc", "totp_pending_secret_enc"):
            value = row[field]
            if value is None or len(value) == 0:
                continue
            checked += 1
            try:
                fernet.decrypt(bytes(value) if not isinstance(value, str) else value.encode("ascii"))
            except Exception:
                failures += 1
    return {"status": "verified" if failures == 0 and checked == required_count else "blocked_decryption_failure",
            "encrypted_values_checked": checked, "decrypt_failures": failures}


def _source_key_and_integrity_checks(conn: sqlite3.Connection, data_dir: Path,
                                    acl: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, KeyMaterial], dict[str, Any]]:
    materials = {name: _read_key(data_dir / info["filename"], name) for name, info in KEYS.items()}
    audit_marker = _marker_value(conn, "security_state", "audit_key_check")
    rate_marker = _marker_value(conn, "server_settings", "rate_limit_key_check")
    counts = {
        "rate_limit_buckets": _count(conn, "SELECT COUNT(*) FROM rate_limit_buckets"),
        "security_events": _count(conn, "SELECT COUNT(*) FROM security_events"),
        "audit_events": _count(conn, "SELECT COUNT(*) FROM security_audit_events"),
        "audit_chained_events": _count(conn, "SELECT COUNT(*) FROM security_audit_events WHERE event_hash IS NOT NULL"),
        "audit_checkpoints": _count(conn, "SELECT COUNT(*) FROM security_audit_checkpoints"),
        "audit_chain_state": _count(conn, "SELECT COUNT(*) FROM security_audit_chain_state"),
    }
    audit_key_status = _validate_key_marker(materials["audit"], audit_marker, KEYS["audit"]["marker_domain"])
    rate_key_status = _validate_key_marker(materials["rate_limit"], rate_marker, KEYS["rate_limit"]["marker_domain"])
    if (not materials["audit"].present and audit_marker is None and counts["audit_events"] == 0
            and counts["audit_checkpoints"] == 0 and counts["audit_chain_state"] == 0):
        audit_key_status = "bootstrap_required_no_persistent_state"
    elif (not materials["audit"].present and counts["audit_events"] and counts["audit_chained_events"] == 0
          and counts["audit_checkpoints"] == 0 and counts["audit_chain_state"] == 0 and audit_marker is None):
        audit_key_status = "bootstrap_required_for_legacy_unanchored_history"
    if not materials["rate_limit"].present and counts["rate_limit_buckets"] == 0 and rate_marker is None:
        rate_key_status = "bootstrap_required_no_persistent_state"
    audit_chain = _audit_chain_status(conn, materials["audit"], audit_marker, allow_legacy_unanchored=True)
    totp_info = _source_totp_material(conn)
    totp_count = totp_info["encrypted_active_secrets"] + totp_info["encrypted_pending_secrets"]
    totp_check = _verify_totp_ciphertexts(conn, materials["totp"], totp_count)

    issues: list[dict[str, str]] = []
    if audit_key_status in {"mismatch", "invalid_key_format", "missing"}:
        issues.append({"code": "audit_key_integrity", "severity": "error", "message": "Audit key is missing, invalid or does not match its database marker."})
    if audit_chain["status"].startswith("blocked"):
        issues.append({"code": "audit_chain_integrity", "severity": "error", "message": "Existing audit-chain state failed read-only integrity verification."})
    if rate_key_status in {"mismatch", "invalid_key_format", "missing"}:
        issues.append({"code": "rate_limit_key_integrity", "severity": "error", "message": "Rate-limit key is missing, invalid or does not match its database marker."})
    if counts["rate_limit_buckets"] and rate_marker is None:
        issues.append({"code": "rate_limit_marker_missing", "severity": "error", "message": "Persistent rate-limit buckets exist without their key integrity marker."})
    if totp_check["status"].startswith("blocked") or totp_check["decrypt_failures"]:
        issues.append({"code": "totp_key_integrity", "severity": "error", "message": "Existing encrypted TOTP material cannot be validated with the configured key."})
    for name in KEYS:
        entry = acl.get(name, {})
        if materials[name].present and entry.get("status") == "insecure":
            issues.append({"code": f"{name}_key_acl", "severity": "error", "message": f"The {name} key file ACL grants access to an unexpected principal or the path is a reparse point."})
        elif materials[name].present and os.name == "nt" and entry.get("status") != "secure":
            issues.append({"code": f"{name}_key_acl_unverified", "severity": "error", "message": f"The {name} key file ACL could not be verified by the Windows preflight runner."})
    for acl_name, label in (
        ("data_directory", "XACIONA data directory"),
        ("sqlite_database", "SQLite security database"),
        ("xaciona_root", "XACIONA local application directory"),
        ("secrets_directory", "XACIONA protected secrets directory"),
        ("migrator_credential", "DPAPI migrator credential file"),
        ("report_directory", "PG-7 report directory"),
    ):
        entry = acl.get(acl_name, {})
        if entry.get("status") == "insecure":
            issues.append({"code": f"{acl_name}_acl", "severity": "error", "message": f"The {label} grants access to an unexpected principal or is a reparse point."})
        elif os.name == "nt" and entry.get("status") != "secure":
            issues.append({"code": f"{acl_name}_acl_unverified", "severity": "error", "message": f"The {label} ACL could not be verified by the Windows preflight runner."})
    report_keys = {
        name: {
            "present": material.present,
            "format_valid": material.valid_format if material.present else False,
            "size_bytes": material.size_bytes,
            "acl": dict(acl.get(name, {"status": "not_checked"})),
        }
        for name, material in materials.items()
    }
    report = {
        "files": report_keys,
        "data_directory_acl": dict(acl.get("data_directory", {"status": "not_checked"})),
        "database_markers": {"audit_key_check": "present" if audit_marker else "missing",
                              "rate_limit_key_check": "present" if rate_marker else "missing"},
        "key_marker_validation": {"audit": audit_key_status, "rate_limit": rate_key_status},
        "audit_chain": audit_chain,
        "totp_ciphertexts": totp_check,
        "security_row_counts": counts,
    }
    if (audit_key_status.startswith("bootstrap_required") or rate_key_status.startswith("bootstrap_required")
            or audit_key_status == "marker_missing" or rate_key_status == "marker_missing"):
        issues.append({"code": "security_key_bootstrap_required", "severity": "warning", "message": "One or more key files or integrity markers require controlled bootstrap planning in PG-7.2."})
    return report, materials, {"issues": issues, "totp_material": totp_info}


def _target_relationships(connection: Any) -> dict[str, int]:
    queries = {
        "security_events_missing_actor": "SELECT COUNT(*) FROM xaciona.security_events e LEFT JOIN xaciona.users u ON u.id=e.actor_user_id WHERE e.actor_user_id IS NOT NULL AND u.id IS NULL",
        "totp_codes_missing_user": "SELECT COUNT(*) FROM xaciona.totp_recovery_codes r LEFT JOIN xaciona.users u ON u.id=r.user_id WHERE u.id IS NULL",
        "verification_grants_missing_user": "SELECT COUNT(*) FROM xaciona.security_verification_grants g LEFT JOIN xaciona.users u ON u.id=g.user_id WHERE u.id IS NULL",
        "audit_missing_actor": "SELECT COUNT(*) FROM xaciona.security_audit_events e LEFT JOIN xaciona.users u ON u.id=e.actor_user_id WHERE e.actor_user_id IS NOT NULL AND u.id IS NULL",
        "audit_missing_target": "SELECT COUNT(*) FROM xaciona.security_audit_events e LEFT JOIN xaciona.users u ON u.id=e.target_user_id WHERE e.target_user_id IS NOT NULL AND u.id IS NULL",
        "alerts_missing_event": "SELECT COUNT(*) FROM xaciona.security_audit_alerts a LEFT JOIN xaciona.security_audit_events e ON e.id=a.event_id WHERE a.event_id IS NOT NULL AND e.id IS NULL",
        "alerts_missing_acknowledger": "SELECT COUNT(*) FROM xaciona.security_audit_alerts a LEFT JOIN xaciona.users u ON u.id=a.acknowledged_by_user_id WHERE a.acknowledged_by_user_id IS NOT NULL AND u.id IS NULL",
        "active_verification_grants_missing_session": "SELECT COUNT(*) FROM xaciona.security_verification_grants g LEFT JOIN xaciona.sessions s ON s.session_id=g.session_id AND s.user_id=g.user_id WHERE g.expires_at>? AND g.consumed_at IS NULL AND s.session_id IS NULL",
    }
    now = int(time.time())
    return {name: _count(connection, query, (now,) if "?" in query else ()) for name, query in queries.items()}


def _target_privileges(connection: Any) -> dict[str, Any]:
    role = connection.execute(
        "SELECT r.rolcanlogin, r.rolsuper, r.rolcreatedb, r.rolcreaterole, r.rolreplication, "
        "r.rolbypassrls, r.rolinherit, "
        "EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid) AS has_memberships "
        "FROM pg_catalog.pg_roles r WHERE r.rolname='xaciona_app'"
    ).fetchone()
    if role is None:
        raise PG71PreflightError("The PostgreSQL xaciona_app role is missing.")
    table_map = {
        "rate_limit_buckets": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_events": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "totp_recovery_codes": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_verification_grants": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_audit_events": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_audit_checkpoints": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_audit_chain_state": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_audit_alerts": ("SELECT", "INSERT", "UPDATE", "DELETE"),
        "security_state": ("SELECT", "INSERT", "UPDATE", "DELETE"),
    }
    table_privileges: dict[str, dict[str, bool]] = {}
    for table, privileges in table_map.items():
        row = connection.execute(
            "SELECT " + ",".join(
                f"has_table_privilege('xaciona_app','xaciona.{table}','{priv.lower()}') AS p_{priv.lower()}"
                for priv in privileges
            )
        ).fetchone()
        table_privileges[table] = {priv.lower(): bool(row[f"p_{priv.lower()}"]) for priv in privileges}
    settings = connection.execute(
        "SELECT has_column_privilege('xaciona_app','xaciona.server_settings','key','SELECT') AS key_select, "
        "has_column_privilege('xaciona_app','xaciona.server_settings','value','SELECT') AS value_select, "
        "has_table_privilege('xaciona_app','xaciona.server_settings','INSERT') AS insert_priv, "
        "has_table_privilege('xaciona_app','xaciona.server_settings','UPDATE') AS update_priv, "
        "has_table_privilege('xaciona_app','xaciona.server_settings','DELETE') AS delete_priv"
    ).fetchone()
    global_role = connection.execute(
        "SELECT has_database_privilege('xaciona_app',current_database(),'CONNECT') AS database_connect, "
        "has_database_privilege('xaciona_app',current_database(),'CREATE') AS database_create, "
        "has_database_privilege('xaciona_app',current_database(),'TEMP') AS database_temp, "
        "has_schema_privilege('xaciona_app','xaciona','USAGE') AS schema_usage, "
        "has_schema_privilege('xaciona_app','xaciona','CREATE') AS schema_create, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','SELECT') AS ledger_select, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','INSERT') AS ledger_insert, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','UPDATE') AS ledger_update, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','DELETE') AS ledger_delete"
    ).fetchone()
    restricted = bool(role["rolcanlogin"]) and not bool(role["has_memberships"]) and not any(
        bool(role[key]) for key in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit")
    ) and bool(global_role["database_connect"]) and bool(global_role["schema_usage"]) and not bool(global_role["database_create"]) and not bool(global_role["database_temp"]) and not bool(global_role["schema_create"])
    audit_forbidden = ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state", "security_audit_alerts", "security_state")
    audit_table_extra_privileges: dict[str, dict[str, bool]] = {}
    for table in audit_forbidden:
        row = connection.execute(
            "SELECT " + ",".join(
                f"has_table_privilege('xaciona_app','xaciona.{table}','{priv.lower()}') AS p_{priv.lower()}"
                for priv in ("TRUNCATE", "REFERENCES", "TRIGGER")
            )
        ).fetchone()
        audit_table_extra_privileges[table] = {
            priv.lower(): bool(row[f"p_{priv.lower()}"])
            for priv in ("TRUNCATE", "REFERENCES", "TRIGGER")
        }
    # Column-level grants are independent of table-level grants in PostgreSQL.
    # Check both so an apparently restricted table ACL cannot hide direct access.
    audit_column_privileges: dict[str, dict[str, bool]] = {}
    for table in audit_forbidden:
        row = connection.execute(
            "SELECT " + ",".join(
                f"has_any_column_privilege('xaciona_app','xaciona.{table}','{priv.lower()}') AS p_{priv.lower()}"
                for priv in ("SELECT", "INSERT", "UPDATE", "REFERENCES")
            )
        ).fetchone()
        audit_column_privileges[table] = {
            priv.lower(): bool(row[f"p_{priv.lower()}"])
            for priv in ("SELECT", "INSERT", "UPDATE", "REFERENCES")
        }
    forbidden_access = (
        any(any(values.values()) for table, values in table_privileges.items() if table in audit_forbidden)
        or any(any(values.values()) for values in audit_column_privileges.values())
        or any(any(values.values()) for values in audit_table_extra_privileges.values())
    )
    ledger_column_privileges = connection.execute(
        "SELECT has_any_column_privilege('xaciona_app','xaciona.xaciona_schema_migrations','SELECT') AS select_priv, "
        "has_any_column_privilege('xaciona_app','xaciona.xaciona_schema_migrations','INSERT') AS insert_priv, "
        "has_any_column_privilege('xaciona_app','xaciona.xaciona_schema_migrations','UPDATE') AS update_priv, "
        "has_any_column_privilege('xaciona_app','xaciona.xaciona_schema_migrations','REFERENCES') AS references_priv"
    ).fetchone()
    ledger_column_access = any(bool(ledger_column_privileges[field]) for field in ("select_priv", "insert_priv", "update_priv", "references_priv"))
    ledger_extra_row = connection.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','TRUNCATE') AS truncate_priv, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','REFERENCES') AS references_priv, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','TRIGGER') AS trigger_priv"
    ).fetchone()
    ledger_extra_privileges = {field: bool(ledger_extra_row[field]) for field in ("truncate_priv", "references_priv", "trigger_priv")}
    ledger_access = (
        any(bool(global_role[field]) for field in ("ledger_select", "ledger_insert", "ledger_update", "ledger_delete"))
        or any(ledger_extra_privileges.values())
        or ledger_column_access
    )
    settings_table_extras = connection.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.server_settings','TRUNCATE') AS truncate_priv, "
        "has_table_privilege('xaciona_app','xaciona.server_settings','REFERENCES') AS references_priv, "
        "has_table_privilege('xaciona_app','xaciona.server_settings','TRIGGER') AS trigger_priv"
    ).fetchone()
    settings_columns = connection.execute(
        "SELECT a.attname, "
        "has_column_privilege('xaciona_app',a.attrelid,a.attnum,'SELECT') AS can_select "
        "FROM pg_catalog.pg_attribute a "
        "JOIN pg_catalog.pg_class c ON c.oid=a.attrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='xaciona' AND c.relname='server_settings' "
        "AND a.attnum>0 AND NOT a.attisdropped"
    ).fetchall()
    server_settings_extra_select_columns = sorted(
        str(row["attname"]) for row in settings_columns
        if bool(row["can_select"]) and str(row["attname"]) not in {"key", "value"}
    )
    server_settings_select_table = bool(connection.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.server_settings','SELECT') AS value"
    ).fetchone()["value"])
    server_settings_column_writes = connection.execute(
        "SELECT has_any_column_privilege('xaciona_app','xaciona.server_settings','INSERT') AS insert_priv, "
        "has_any_column_privilege('xaciona_app','xaciona.server_settings','UPDATE') AS update_priv, "
        "has_any_column_privilege('xaciona_app','xaciona.server_settings','REFERENCES') AS references_priv"
    ).fetchone()
    settings_write_access = (
        any(bool(settings[field]) for field in ("insert_priv", "update_priv", "delete_priv"))
        or any(bool(server_settings_column_writes[field]) for field in ("insert_priv", "update_priv", "references_priv"))
        or any(bool(settings_table_extras[field]) for field in ("truncate_priv", "references_priv", "trigger_priv"))
    )
    rate_limit_extra_row = connection.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','TRUNCATE') AS truncate_priv, "
        "has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','REFERENCES') AS references_priv, "
        "has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','TRIGGER') AS trigger_priv"
    ).fetchone()
    rate_limit_extra_privileges = {field: bool(rate_limit_extra_row[field]) for field in ("truncate_priv", "references_priv", "trigger_priv")}
    rate_limit_permissions = table_privileges["rate_limit_buckets"]
    rate_limit_crud_ready = all(rate_limit_permissions[priv] for priv in ("select", "insert", "update", "delete"))
    rate_limit_extra_privileges_absent = not any(rate_limit_extra_privileges.values())
    settings_read_narrow = (
        bool(settings["key_select"]) and bool(settings["value_select"])
        and not server_settings_select_table and not settings_write_access
        and not server_settings_extra_select_columns
    )
    return {
        "role_restricted": restricted,
        "role_flags": {key: bool(role[key]) for key in ("rolcanlogin", "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit", "has_memberships")},
        "database_schema_privileges": {key: bool(global_role[key]) for key in ("database_connect", "database_create", "database_temp", "schema_usage", "schema_create")},
        "migration_ledger_privileges": {key: bool(global_role[key]) for key in ("ledger_select", "ledger_insert", "ledger_update", "ledger_delete")},
        "migration_ledger_access": ledger_access,
        "migration_ledger_extra_privileges": ledger_extra_privileges,
        "table_privileges": table_privileges,
        "audit_column_privileges": audit_column_privileges,
        "audit_table_extra_privileges": audit_table_extra_privileges,
        "server_settings": {
            **{key: bool(settings[key]) for key in ("key_select", "value_select", "insert_priv", "update_priv", "delete_priv")},
            "table_select": server_settings_select_table,
            "column_write_access_absent": not settings_write_access,
            "extra_table_privileges": {field: bool(settings_table_extras[field]) for field in ("truncate_priv", "references_priv", "trigger_priv")},
            "extra_select_columns": server_settings_extra_select_columns,
            "read_access_is_narrow": settings_read_narrow,
        },
        "rate_limit_runtime_crud_ready": rate_limit_crud_ready,
        "rate_limit_extra_privileges": rate_limit_extra_privileges,
        "rate_limit_extra_privileges_absent": rate_limit_extra_privileges_absent,
        "audit_privileges_absent": not forbidden_access,
    }


def _target_key_markers(connection: Any, keys: Mapping[str, KeyMaterial]) -> dict[str, str]:
    audit_marker = _marker_value(connection, "security_state", "audit_key_check", schema="xaciona")
    rate_marker = _marker_value(connection, "server_settings", "rate_limit_key_check", schema="xaciona")
    return {
        "audit": _validate_key_marker(keys["audit"], audit_marker, KEYS["audit"]["marker_domain"]),
        "rate_limit": _validate_key_marker(keys["rate_limit"], rate_marker, KEYS["rate_limit"]["marker_domain"]),
    }


def _sequence_high_water_safe(last_value: int, is_called: bool, max_id: int) -> bool:
    """Return whether nextval cannot collide with an existing identity value."""
    # If is_called is true, nextval increments before returning. Otherwise it
    # returns last_value itself, which must already be above every stored ID.
    return last_value >= max_id if is_called else last_value > max_id


def _target_sequence_checks(connection: Any) -> dict[str, Any]:
    tables = ("security_events", "totp_recovery_codes", "security_audit_events", "security_audit_checkpoints", "security_audit_alerts")
    result: dict[str, Any] = {}
    for table in tables:
        row = connection.execute("SELECT pg_get_serial_sequence(?, 'id') AS sequence_name", (f"xaciona.{table}",)).fetchone()
        sequence_name = row["sequence_name"] if row else None
        if not sequence_name:
            result[table] = {"sequence_found": False, "safe": False}
            continue
        # Sequence names are supplied by PostgreSQL's own catalog for this fixed allowlist.
        if not re.fullmatch(r"xaciona\.[A-Za-z_][A-Za-z0-9_]*", str(sequence_name)):
            result[table] = {"sequence_found": False, "safe": False}
            continue
        seq = str(sequence_name).split(".", 1)[1]
        max_id = _count(connection, f"SELECT COALESCE(MAX(id),0) FROM xaciona.{table}")
        seq_row = connection.execute(f"SELECT last_value,is_called FROM xaciona.{seq}").fetchone()
        last_value = int(seq_row["last_value"])
        is_called = bool(seq_row["is_called"])
        # With is_called=false, nextval returns last_value itself. It must
        # therefore be strictly greater than the existing maximum ID.
        safe = _sequence_high_water_safe(last_value, is_called, max_id)
        app_sequence_privileges = connection.execute(
            "SELECT has_sequence_privilege('xaciona_app', ?, 'USAGE') AS usage_priv, "
            "has_sequence_privilege('xaciona_app', ?, 'SELECT') AS select_priv, "
            "has_sequence_privilege('xaciona_app', ?, 'UPDATE') AS update_priv",
            (str(sequence_name), str(sequence_name), str(sequence_name)),
        ).fetchone()
        app_access = {
            "usage": bool(app_sequence_privileges["usage_priv"]),
            "select": bool(app_sequence_privileges["select_priv"]),
            "update": bool(app_sequence_privileges["update_priv"]),
        }
        protected = table in PROTECTED_AUDIT_SEQUENCE_TABLES
        result[table] = {
            "sequence_found": True,
            "max_id": max_id,
            "last_value": last_value,
            "is_called": is_called,
            "safe": safe,
            "application_role_privileges": app_access,
            "application_role_access_policy": (
                "must_be_absent_until_controlled_audit_write_functions"
                if protected else "runtime_writer_may_require_sequence_usage"
            ),
            "application_role_access_absent": (not any(app_access.values())) if protected else None,
            "protected_from_application_role": protected,
        }
    return result


def _target_owner_checks(connection: Any) -> dict[str, Any]:
    tables = tuple(SECURITY_TABLES) + ("server_settings",)
    output: dict[str, str] = {}
    for table in tables:
        row = connection.execute(
            "SELECT owner.rolname AS owner_name FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
            "JOIN pg_catalog.pg_roles owner ON owner.oid=c.relowner "
            "WHERE n.nspname='xaciona' AND c.relname=? AND c.relkind IN ('r','p')",
            (table,),
        ).fetchone()
        output[table] = str(row["owner_name"]) if row else "missing"
    return output


def _validate_pending_pg75_import_guard(staging_data_directory: Path | None, target_database: str) -> dict[str, Any]:
    """Validate the explicit staging guard that permits an empty pre-PG-7.5 audit target.

    PG-7.2 intentionally installs the audit-key integrity marker before the
    original audit events/checkpoints/chain state are imported in PG-7.5. In
    that narrow window, an empty PostgreSQL chain is pending migration, not a
    corrupt chain. This exception is allowed only while the protected staging
    descriptor and pending marker agree with this database and the ready
    marker is absent.
    """
    if staging_data_directory is None:
        return {"valid": False, "reason": "staging_directory_not_supplied"}
    try:
        directory = _safe_path(Path(staging_data_directory), "PG-7 staging data directory")
    except PG71PreflightError:
        return {"valid": False, "reason": "staging_directory_unavailable_or_unsafe"}
    if not directory.is_dir():
        return {"valid": False, "reason": "staging_directory_unavailable_or_unsafe"}

    def read_regular(name: str) -> bytes | None:
        path = directory / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        except OSError:
            return None
        attrs = getattr(info, "st_file_attributes", 0)
        reparse = bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
        if not stat.S_ISREG(info.st_mode) or path.is_symlink() or reparse:
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    descriptor_bytes = read_regular(".xaciona-pg7-staging")
    pending_bytes = read_regular(".xaciona-pg7-audit-chain-import-pending")
    ready_path = directory / ".xaciona-pg7-audit-chain-ready"
    if descriptor_bytes is None or pending_bytes is None or ready_path.exists() or ready_path.is_symlink():
        return {"valid": False, "reason": "pending_guard_files_invalid_or_ready_marker_present"}
    try:
        descriptor = json.loads(descriptor_bytes.decode("utf-8"))
        pending = pending_bytes.decode("utf-8")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"valid": False, "reason": "pending_guard_files_malformed"}
    valid = (
        isinstance(descriptor, dict)
        and descriptor.get("format_version") == 1
        and descriptor.get("target_database") == target_database
        and descriptor.get("audit_chain_state") == "pending_pg7_5"
        and f"target_database={target_database}" in pending
        and "required_phase=PG-7.5" in pending
    )
    return {
        "valid": bool(valid),
        "reason": "verified_pending_pg7_5_import" if valid else "pending_guard_target_or_phase_mismatch",
    }


def _target_inventory(
    connection: Any,
    source_totp: Mapping[str, Any],
    keys: Mapping[str, KeyMaterial],
    *,
    allow_pending_audit_import: bool = False,
) -> dict[str, Any]:
    target = _table_digest_inventory(connection, schema="xaciona")
    totp_cols = ("id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter")
    totp_rows, totp_digest = _digest_table(connection, "users", totp_cols, schema="xaciona")
    # Cross-check exact user TOTP ciphertext/flags already migrated in PG-4.
    source_totp_match = int(source_totp["users"]) == totp_rows and str(source_totp["sha256"]) == totp_digest
    markers = _target_key_markers(connection, keys)
    target_chain = _audit_chain_status(
        connection,
        keys["audit"],
        _marker_value(connection, "security_state", "audit_key_check", schema="xaciona"),
        schema="xaciona",
        allow_legacy_unanchored=True,
        allow_empty_pending_import=allow_pending_audit_import,
    )
    return {
        "security_tables": target,
        "totp_user_material": {"users": totp_rows, "sha256": totp_digest, "matches_source": source_totp_match},
        "key_markers": markers,
        "audit_chain": target_chain,
        "relationships": _target_relationships(connection),
        "sequences": _target_sequence_checks(connection),
        "object_owners": _target_owner_checks(connection),
    }


def _validate_pg6_reports(data_path: Path, runtime_path: Path, target_database: str, sqlite_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(data_path.read_text(encoding="utf-8"))
        runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PG71PreflightError("Required PG-6 acceptance reports could not be parsed.") from exc
    if data.get("phase") != "PG-6.1-6.6" or data.get("mode") != "verify_only":
        raise PG71PreflightError("PG-6 data verification report is not a verify-only PG-6 report.")
    metadata_scope = data.get("status") == "passed_with_scope_exclusions" and data.get("metadata_only") is True
    full_scope = (
        data.get("status") == "passed" and data.get("metadata_only") is False
        and data.get("migration_scope") == "full_metadata_and_blob_transfer"
        and all(data.get("blob_reconciliation", {}).get(name, {}).get("matches_source") is True
                for name in ("files", "active_upload_blobs"))
    )
    if not (metadata_scope or full_scope):
        raise PG71PreflightError("PG-6 data verification lacks an accepted scope and payload evidence.")
    if data.get("target", {}).get("database") != target_database:
        raise PG71PreflightError("PG-6 data report targets a different PostgreSQL database.")
    if data.get("source", {}).get("file_name") != sqlite_path.name:
        raise PG71PreflightError("PG-6 data report references a different SQLite source file.")
    if data.get("writes_performed") is not False or data.get("sqlite_source_modified") is not False or data.get("cutover_authorized") is not False:
        raise PG71PreflightError("PG-6 data verification report does not preserve source/cutover safety.")
    if runtime.get("phase") != "PG-6.7" or runtime.get("status") != "passed":
        raise PG71PreflightError("PG-6.7 runtime acceptance report did not pass.")
    if runtime.get("target", {}).get("database") != target_database:
        raise PG71PreflightError("PG-6 runtime report targets a different PostgreSQL database.")
    if runtime.get("production_cutover_authorized") is not False:
        raise PG71PreflightError("PG-6 runtime report unexpectedly authorizes production cutover.")
    return {
        "data_report": {"phase": data.get("phase"), "status": data.get("status"), "generated_at": data.get("generated_at")},
        "runtime_report": {"phase": runtime.get("phase"), "status": runtime.get("status"), "generated_at": runtime.get("generated_at")},
        "metadata_only_legacy_blob_exclusion": metadata_scope,
    }


def run_pg71_preflight(*, sqlite_path: Path, data_directory: Path, pg6_data_report: Path,
                       pg6_runtime_report: Path, key_acl: Mapping[str, Any] | None = None,
                       staging_data_directory: Path | None = None) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator":
        raise PG71PreflightError("PG-7.1 target inspection requires the xaciona_migrator PostgreSQL identity.")
    if not TARGET_DATABASE_RE.fullmatch(settings.postgres_database):
        raise PG71PreflightError("PG-7.1 requires an isolated xaciona_pg42_<suffix> staging database.")
    if not settings.postgres_host or not settings.postgres_password:
        raise PG71PreflightError("PostgreSQL host and protected migrator credential must be configured.")
    host = settings.postgres_host.strip().strip("[]")
    try:
        host_is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        host_is_loopback = host.lower() == "localhost"
    from tools.database_migration.pg7_rehearsal_target import permits_disposable_port
    if not host_is_loopback or (settings.postgres_port != 5432 and not permits_disposable_port(settings)):
        raise PG71PreflightError("PG-7.1 only permits the local staging PostgreSQL listener on loopback port 5432.")
    sqlite_path = _safe_path(sqlite_path, "SQLite security source")
    data_directory = _safe_path(data_directory, "XACIONA source data directory")
    if not data_directory.is_dir():
        raise PG71PreflightError("XACIONA data path must be a directory.")
    if sqlite_path.parent != data_directory:
        raise PG71PreflightError("SQLite source must be officechat.db inside the selected XACIONA data directory.")
    if sqlite_path.name != "officechat.db":
        raise PG71PreflightError("PG-7.1 expects the XACIONA officechat.db source file.")

    pg6 = _validate_pg6_reports(pg6_data_report, pg6_runtime_report, settings.postgres_database, sqlite_path)
    acl = dict(key_acl or _key_acl_report())
    source = open_source_readonly(sqlite_path)
    backend = PostgreSQLBackend(settings)
    target = None
    pending_audit_guard = _validate_pending_pg75_import_guard(staging_data_directory, settings.postgres_database)
    issues: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    try:
        source_checks = _sqlite_source_checks(source)
        if source_checks["integrity_check"] != "passed" or source_checks["foreign_key_violations"]:
            issues.append({"code": "sqlite_integrity", "severity": "error", "message": "SQLite integrity or foreign-key validation failed."})
        now = int(time.time())
        relationships = _source_relationships(source, now)
        semantics = _source_semantics(source)
        source_inventory = _table_digest_inventory(source)
        totp_material = _source_totp_material(source)
        key_report, key_materials, key_meta = _source_key_and_integrity_checks(source, data_directory, acl)
        issues.extend(key_meta["issues"])
        for name, value in relationships.items():
            if value:
                issues.append({"code": f"source_relationship_{name}", "severity": "error", "message": "A security relationship references a missing user, session, event or related record."})
        semantic_blockers = {name: int(semantics[name]) for name in BLOCKING_SOURCE_SEMANTICS}
        for name, value in semantic_blockers.items():
            if value:
                issues.append({"code": f"source_semantic_{name}", "severity": "error", "message": "Security source data contains malformed or inconsistent values."})
        target = backend.connect()
        target.execute("SET TRANSACTION READ ONLY")
        target.execute("SET LOCAL ROLE xaciona_owner")
        target.execute("SET LOCAL search_path TO xaciona")
        identity = target.execute(
            "SELECT current_database() AS database_name, session_user AS session_role, current_user AS effective_role, "
            "current_setting('transaction_read_only') AS read_only, current_schema() AS schema_name"
        ).fetchone()
        if identity is None or identity["database_name"] != settings.postgres_database:
            raise PG71PreflightError("Connected PostgreSQL database does not match the configured staging target.")
        if identity["session_role"] != "xaciona_migrator" or identity["effective_role"] != "xaciona_owner":
            raise PG71PreflightError("PostgreSQL session/effective role identity is not migrator/owner as required.")
        if str(identity["read_only"]).lower() != "on" or identity["schema_name"] != "xaciona":
            raise PG71PreflightError("PostgreSQL inspection transaction is not read-only or search_path is not xaciona.")

        schema_validation = validate_postgresql_schema(target)
        if not schema_validation.is_valid:
            issues.append({"code": "postgresql_schema_incomplete", "severity": "error", "message": "PostgreSQL managed schema is missing required tables, columns or indexes."})
        target_relationships = _target_relationships(target)
        target_privileges = _target_privileges(target)
        target_inventory = _target_inventory(
            target, totp_material, key_materials,
            allow_pending_audit_import=bool(pending_audit_guard.get("valid")),
        )
        if not target_inventory["totp_user_material"]["matches_source"]:
            issues.append({"code": "pg4_totp_material_mismatch", "severity": "error", "message": "PostgreSQL user TOTP ciphertext/flags differ from the SQLite source."})
        for name, value in target_relationships.items():
            if value:
                issues.append({"code": f"target_relationship_{name}", "severity": "error", "message": "PostgreSQL security state contains an unresolved relationship."})
        if not target_privileges["role_restricted"]:
            issues.append({"code": "runtime_role_not_restricted", "severity": "error", "message": "xaciona_app no longer satisfies the restricted runtime-role contract."})
        if not target_privileges["audit_privileges_absent"]:
            issues.append({"code": "audit_privileges_pregranted", "severity": "error", "message": "xaciona_app has direct privileges on protected audit state before PG-7.6."})
        if not target_privileges["rate_limit_runtime_crud_ready"]:
            issues.append({"code": "rate_limit_runtime_privileges_missing", "severity": "error", "message": "xaciona_app lacks a required rate-limit bucket operation."})
        if not target_privileges["rate_limit_extra_privileges_absent"]:
            issues.append({"code": "rate_limit_excess_privileges", "severity": "error", "message": "xaciona_app has unnecessary TRUNCATE, REFERENCES or TRIGGER access on rate-limit state."})
        if not target_privileges["server_settings"]["read_access_is_narrow"]:
            issues.append({"code": "server_settings_privileges_not_narrow", "severity": "error", "message": "xaciona_app must have only the required column-level server_settings read access and no write access."})
        if target_privileges["migration_ledger_access"]:
            issues.append({"code": "runtime_migration_ledger_access", "severity": "error", "message": "xaciona_app has unexpected access to the migration ledger."})
        if target_inventory["audit_chain"]["status"].startswith("blocked"):
            issues.append({"code": "target_audit_chain_invalid", "severity": "error", "message": "Existing PostgreSQL audit-chain state is invalid or cannot be verified with the source audit key."})
        if target_inventory["key_markers"]["audit"] == "mismatch" or target_inventory["key_markers"]["rate_limit"] == "mismatch":
            issues.append({"code": "target_key_marker_mismatch", "severity": "error", "message": "A PostgreSQL staging key-integrity marker does not match the source key material."})
        owners = target_inventory["object_owners"]
        wrong_owners = [table for table, owner in owners.items() if owner != "xaciona_owner"]
        if wrong_owners:
            issues.append({"code": "security_object_owner_mismatch", "severity": "error", "message": "One or more security tables are not owned by xaciona_owner."})

        try:
            migration_rows = target.execute("SELECT version FROM xaciona.xaciona_schema_migrations ORDER BY version").fetchall()
            applied_versions = [str(row["version"]) for row in migration_rows]
        except Exception:
            applied_versions = []
            issues.append({"code": "migration_ledger_unreadable", "severity": "error", "message": "Migration ledger could not be inspected by the migrator identity."})

        source_counts = {table: int(value["rows"]) for table, value in source_inventory.items()}
        target_counts = {table: int(value["rows"]) for table, value in target_inventory["security_tables"].items()}
        if key_report["audit_chain"]["status"] == "legacy_unanchored_baseline_required":
            warnings.append({"code": "legacy_audit_baseline_required", "severity": "warning", "message": "Legacy audit events exist without a signed chain baseline; PG-7.2/7.5 must establish a reviewed baseline without rewriting source rows."})
        if any(key_report["key_marker_validation"][name].startswith("bootstrap_required") for name in ("audit", "rate_limit")):
            warnings.append({"code": "security_key_bootstrap_required", "severity": "warning", "message": "An uninitialized key/marker pair requires controlled PG-7.2 bootstrap planning."})
        if not target_privileges["table_privileges"]["security_events"]["select"]:
            warnings.append({"code": "security_runtime_grants_pending", "severity": "warning", "message": "PG-7.6 will define the final least-privilege runtime grants for security telemetry and recovery workflows."})
        runtime_sequence_grants_pending = [
            table for table in ("security_events", "totp_recovery_codes")
            if not target_inventory["sequences"].get(table, {}).get("application_role_privileges", {}).get("usage", False)
        ]
        if runtime_sequence_grants_pending:
            warnings.append({"code": "security_runtime_sequence_grants_pending", "severity": "warning", "message": "PG-7.6 must grant only the required identity-sequence USAGE to the runtime role for security telemetry and recovery-code inserts."})

        report = {
            "report_version": REPORT_VERSION,
            "phase": PHASE,
            "mode": "read_only_preflight",
            "generated_at": _utc_now(),
            "status": "blocked" if issues else ("ready_for_pg7_2_with_warnings" if warnings else "ready_for_pg7_2"),
            "issues": issues,
            "warnings": warnings,
            "writes_performed": False,
            "sqlite_source_modified": False,
            "postgresql_data_modified": False,
            "key_files_modified": False,
            "production_cutover_authorized": False,
            "redis": {"used": False, "required": False, "authoritative": False},
            "prerequisites": {"pg6": pg6},
            "source": {
                "backend": "sqlite", "database_file_name": sqlite_path.name,
                "data_directory_name": data_directory.name, "read_only": True,
                "snapshot_started": True, "integrity": source_checks,
                "security_tables": source_inventory,
                "totp_user_material": totp_material,
                "relationships": relationships,
                "semantics": semantics,
                "semantic_blockers": semantic_blockers,
                "keys_and_integrity": key_report,
            },
            "target": {
                "backend": "postgresql", "database": settings.postgres_database,
                "session_role": str(identity["session_role"]), "effective_role": str(identity["effective_role"]),
                "transaction_read_only": True, "schema_name": str(identity["schema_name"]),
                "schema_validation": {
                    "valid": schema_validation.is_valid,
                    "missing_tables": list(schema_validation.missing_tables),
                    "missing_columns": [list(item) for item in schema_validation.missing_columns],
                    "missing_indexes": list(schema_validation.missing_indexes),
                },
                "applied_schema_versions": applied_versions,
                "security_tables": target_inventory["security_tables"],
                "totp_user_material": target_inventory["totp_user_material"],
                "key_markers": target_inventory["key_markers"],
                "audit_chain": target_inventory["audit_chain"],
                "pending_audit_import_guard": pending_audit_guard,
                "relationships": target_relationships,
                "sequences": target_inventory["sequences"],
                "object_owners": target_inventory["object_owners"],
                "application_role": {
                    **target_privileges,
                    "runtime_sequence_grants_pending": runtime_sequence_grants_pending,
                },
            },
            "table_inventory_comparison": {
                table: {"source_rows": source_counts[table], "target_rows": target_counts[table],
                        "rows_match": source_counts[table] == target_counts[table],
                        "sha256_match": source_inventory[table]["sha256"] == target_inventory["security_tables"][table]["sha256"]}
                for table in SECURITY_TABLES
            },
        }
        if source_checks["integrity_check"] != "passed" or source_checks["foreign_key_violations"]:
            report["status"] = "blocked"
        if any(not item["safe"] for item in target_inventory["sequences"].values()):
            report["issues"].append({"code": "target_security_sequence_unsafe", "severity": "error", "message": "One or more PostgreSQL security identity sequences are not safe."})
            report["status"] = "blocked"
        protected_sequence_access = [
            table for table, item in target_inventory["sequences"].items()
            if table in PROTECTED_AUDIT_SEQUENCE_TABLES and not item.get("application_role_access_absent", False)
        ]
        if protected_sequence_access:
            report["issues"].append({"code": "runtime_security_sequence_access", "severity": "error", "message": "xaciona_app has direct access to a protected audit identity sequence before PG-7.6."})
            report["status"] = "blocked"
        if any(not item["rows_match"] for item in report["table_inventory_comparison"].values()):
            # PG-7 data has not yet been migrated. A target count of zero is expected;
            # this section is informational rather than a reconciliation gate.
            pass
        if report["issues"]:
            report["status"] = "blocked"
        return report
    finally:
        try:
            source.rollback()
        except Exception:
            pass
        source.close()
        if target is not None:
            try:
                target.rollback()
            except Exception:
                pass
            target.close()
        backend.close()


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    path = Path(os.path.abspath(os.fspath(path)))
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    if len(payload) > MAX_REPORT_BYTES:
        raise PG71PreflightError("PG-7.1 sanitized report exceeds the configured size limit.")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise PG71PreflightError("The requested PG-7.1 report path already exists; use a new filename.") from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise PG71PreflightError("The sanitized PG-7.1 report could not be written.") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.1 read-only security preflight")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--data-directory", type=Path, required=True)
    parser.add_argument("--staging-data-directory", type=Path)
    parser.add_argument("--pg6-data-report", type=Path, required=True)
    parser.add_argument("--pg6-runtime-report", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_pg71_preflight(
            sqlite_path=args.sqlite_path,
            data_directory=args.data_directory,
            pg6_data_report=args.pg6_data_report,
            pg6_runtime_report=args.pg6_runtime_report,
            staging_data_directory=args.staging_data_directory,
        )
        _write_report(args.report, report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
        print(f"Report: {args.report}")
        print(f"PG-7.1 status: {report['status']}")
        return 0 if report["status"].startswith("ready_for_pg7_2") else 2
    except PG71PreflightError as exc:
        print(f"PG-7.1 preflight blocked: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"PG-7.1 preflight failed safely ({type(exc).__name__}).", file=sys.stderr)
        return 2


__all__ = ["PG71PreflightError", "SECURITY_TABLES", "open_source_readonly", "run_pg71_preflight", "build_parser", "main"]
