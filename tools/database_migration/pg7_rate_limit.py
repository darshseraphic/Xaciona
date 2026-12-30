"""PG-7.3: transactional migration of persistent rate-limit state and telemetry.

Migrates only:
  * rate_limit_buckets
  * security_events
  * server_settings['rate_limit_last_cleanup_at']

All source reads are SQLite read-only. Apply uses one PostgreSQL transaction,
explicit source/target hashes, a transaction-scoped advisory lock, and a
bounded batch size. Existing destination rows must be empty or already match
the exact source snapshot; conflicting data is never overwritten.

Expired rate-limit buckets are deliberately preserved in the migration
snapshot. The existing application retention job may remove them only after
PG-7.3 has been accepted and the PostgreSQL runtime is deliberately enabled.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import sqlite3
import stat
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration.pg7_preflight import (
    KEYS,
    ORDER_BY,
    SECURITY_TABLES,
    _digest_table,
    _hash_record,
)

PHASE = "PG-7.3"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEX20_RE = re.compile(r"^[0-9a-f]{20}$")
SERVER_SETTING_KEY = "rate_limit_last_cleanup_at"
SERVER_SETTING_COLUMNS = ("key", "value", "updated_at", "updated_by_user_id")
RATE_LIMIT_COLUMNS = SECURITY_TABLES["rate_limit_buckets"]
SECURITY_EVENT_COLUMNS = SECURITY_TABLES["security_events"]
BATCH_SIZE = 1000
BUCKET_RETENTION_SECONDS = 7 * 86400
EVENT_RETENTION_SECONDS = 30 * 86400
# Distinct from the PG-3 schema-migration advisory lock.
ADVISORY_LOCK_1 = 1480667977
ADVISORY_LOCK_2 = 1330538833


class PG73MigrationError(RuntimeError):
    """Sanitized error safe for command-line and report output."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        raise PG73MigrationError(f"The required {label} report could not be read.") from exc
    if not isinstance(value, dict):
        raise PG73MigrationError(f"The required {label} report is malformed.")
    return value


def _section(parent: Mapping[str, Any], name: str, label: str) -> dict[str, Any]:
    value = parent.get(name)
    if not isinstance(value, dict):
        raise PG73MigrationError(f"The {label} report is missing a required section.")
    return value


def _safe_regular_file(path: Path, label: str) -> bytes:
    try:
        info = path.lstat()
    except OSError as exc:
        raise PG73MigrationError(f"The {label} is unavailable.") from exc
    if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
        raise PG73MigrationError(f"The {label} is a symbolic link or reparse point.")
    if not stat.S_ISREG(info.st_mode):
        raise PG73MigrationError(f"The {label} is not a regular file.")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise PG73MigrationError(f"The {label} cannot be read.") from exc


def _open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    try:
        absolute = Path(os.path.abspath(os.fspath(path)))
        # Reject links at the final path; parent paths are checked by the host wrapper.
        info = absolute.lstat()
        if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
            raise PG73MigrationError("The SQLite security source is a link or reparse point.")
        if not stat.S_ISREG(info.st_mode):
            raise PG73MigrationError("The SQLite security source is not a regular file.")
        uri = absolute.resolve(strict=True).as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        if int(conn.execute("PRAGMA query_only").fetchone()[0]) != 1:
            conn.close()
            raise PG73MigrationError("SQLite read-only enforcement could not be confirmed.")
        conn.execute("BEGIN")
        return conn
    except PG73MigrationError:
        raise
    except Exception as exc:
        raise PG73MigrationError("The SQLite security source could not be opened read-only.") from exc


def _parse_timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise PG73MigrationError(f"The {label} timestamp is missing or malformed.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone missing")
        return parsed.astimezone(timezone.utc)
    except Exception as exc:
        raise PG73MigrationError(f"The {label} timestamp is invalid.") from exc


def _validate_prerequisite_reports(
    *,
    pg71_path: Path,
    pg72_marker_apply_path: Path,
    pg72_key_apply_path: Path,
    pg72_key_verify_path: Path,
    target_database: str,
    sqlite_path: Path,
) -> dict[str, Any]:
    pg71 = _read_json(pg71_path, "PG-7.1")
    marker_apply = _read_json(pg72_marker_apply_path, "PG-7.2 marker Apply")
    key_apply = _read_json(pg72_key_apply_path, "PG-7.2 staging-key Apply")
    key_verify = _read_json(pg72_key_verify_path, "PG-7.2 staging-key VerifyOnly")

    if pg71.get("phase") != "PG-7.1" or pg71.get("status") not in {
        "ready_for_pg7_2", "ready_for_pg7_2_with_warnings"
    }:
        raise PG73MigrationError("The PG-7.1 preflight report is not accepted.")
    if any(pg71.get(k) is not False for k in (
        "writes_performed", "sqlite_source_modified", "postgresql_data_modified", "key_files_modified"
    )):
        raise PG73MigrationError("The PG-7.1 report does not prove a read-only preflight.")
    pg71_source = _section(pg71, "source", "PG-7.1")
    pg71_target = _section(pg71, "target", "PG-7.1")
    source_keys = _section(pg71_source, "keys_and_integrity", "PG-7.1 source")
    audit = _section(source_keys, "audit_chain", "PG-7.1 key integrity")
    markers = _section(source_keys, "key_marker_validation", "PG-7.1 key integrity")
    if pg71_source.get("database_file_name") != sqlite_path.name or pg71_source.get("read_only") is not True:
        raise PG73MigrationError("The PG-7.1 report refers to a different or non-read-only SQLite source.")
    if pg71_target.get("database") != target_database:
        raise PG73MigrationError("The PG-7.1 report refers to a different PostgreSQL target.")
    if audit.get("status") != "verified" or markers.get("audit") != "verified" or markers.get("rate_limit") != "verified":
        raise PG73MigrationError("PG-7.1 did not verify the original audit chain and key markers.")

    if (marker_apply.get("phase") != "PG-7.2" or marker_apply.get("mode") != "apply"
            or marker_apply.get("status") != "passed"):
        raise PG73MigrationError("The PG-7.2 marker Apply report is not accepted.")
    marker_target = _section(marker_apply, "target", "PG-7.2 marker Apply")
    if marker_target.get("database") != target_database:
        raise PG73MigrationError("The PG-7.2 marker Apply report targets a different database.")
    if marker_apply.get("audit_chain_initialized") is not False or marker_apply.get("production_cutover_authorized") is not False:
        raise PG73MigrationError("The PG-7.2 marker Apply report violates the audit-startup safety boundary.")

    for label, payload, expected_mode in (
        ("PG-7.2 staging-key Apply", key_apply, "apply"),
        ("PG-7.2 staging-key VerifyOnly", key_verify, "verify_only"),
    ):
        if (payload.get("phase") != "PG-7.2-key-provisioning" or payload.get("mode") != expected_mode
                or payload.get("status") != "passed" or payload.get("production_cutover_authorized") is not False
                or payload.get("sqlite_source_modified") is not False):
            raise PG73MigrationError(f"The {label} report is not accepted.")
        target = _section(payload, "target", label)
        continuity = _section(payload, "key_continuity", label)
        if target.get("database") != target_database:
            raise PG73MigrationError(f"The {label} report targets a different database.")
        staged = _section(continuity, "staged_keys", label)
        expected = "copied_and_verified" if expected_mode == "apply" else "verified_match"
        if any(staged.get(name) != expected for name in ("audit", "rate_limit", "totp")):
            raise PG73MigrationError(f"The {label} report does not verify all three staged keys.")
        if (continuity.get("rate_limit_fingerprint_compatibility") != "verified"
                or continuity.get("totp_source_target_material_matches") is not True
                or continuity.get("audit_chain_staged_key_status") != "verified_with_staged_key"):
            raise PG73MigrationError(f"The {label} report does not prove cryptographic continuity.")
        if payload.get("keys_rotated") is not False:
            raise PG73MigrationError(f"The {label} report indicates unexpected key rotation.")
        guard = _section(payload, "startup_guard", label)
        if (guard.get("application_startup_blocked_until_pg75") is not True
                or guard.get("pending_marker_present") is not True
                or guard.get("ready_marker_present") is not False):
            raise PG73MigrationError("The PG-7.5 audit-chain startup guard is not active.")

    pg71_tables = _section(pg71_source, "security_tables", "PG-7.1 source")
    pg71_rl = _section(pg71_tables, "rate_limit_buckets", "PG-7.1 rate-limit inventory")
    pg71_events = _section(pg71_tables, "security_events", "PG-7.1 telemetry inventory")
    return {
        "pg71": {"phase": pg71.get("phase"), "status": pg71.get("status"), "generated_at": pg71.get("generated_at")},
        "pg72_marker_apply": {"phase": marker_apply.get("phase"), "status": marker_apply.get("status"), "generated_at": marker_apply.get("generated_at")},
        "pg72_key_apply": {"phase": key_apply.get("phase"), "status": key_apply.get("status"), "generated_at": key_apply.get("generated_at")},
        "pg72_key_verify": {"phase": key_verify.get("phase"), "status": key_verify.get("status"), "generated_at": key_verify.get("generated_at")},
        "pg71_source_inventory": {
            "rate_limit_buckets": {"rows": int(pg71_rl.get("rows", -1)), "sha256": str(pg71_rl.get("sha256", ""))},
            "security_events": {"rows": int(pg71_events.get("rows", -1)), "sha256": str(pg71_events.get("sha256", ""))},
        },
    }


def _source_setting(conn: sqlite3.Connection) -> tuple[Any, ...]:
    rows = conn.execute(
        "SELECT key,value,updated_at,updated_by_user_id FROM server_settings WHERE key=?",
        (SERVER_SETTING_KEY,),
    ).fetchall()
    if len(rows) != 1:
        raise PG73MigrationError("The source rate-limit cleanup setting is missing or duplicated.")
    row = rows[0]
    try:
        value = str(row["value"])
        if not value.isdigit() or int(value) < 0:
            raise ValueError
        updated_at = int(row["updated_at"])
        if updated_at < 0:
            raise ValueError
        updated_by = row["updated_by_user_id"]
        if updated_by is not None:
            updated_by = int(updated_by)
    except Exception as exc:
        raise PG73MigrationError("The source rate-limit cleanup setting has an invalid value or timestamp.") from exc
    return (str(row["key"]), value, updated_at, updated_by)


def _digest_setting(row: Sequence[Any] | None) -> tuple[int, str]:
    digest = hashlib.sha256()
    if row is not None:
        _hash_record(digest, tuple(row))
        return 1, digest.hexdigest()
    return 0, digest.hexdigest()


def _read_setting_target(conn: Any) -> tuple[Any, ...] | None:
    rows = conn.execute(
        "SELECT key,value,updated_at,updated_by_user_id FROM xaciona.server_settings WHERE key=?",
        (SERVER_SETTING_KEY,),
    ).fetchall()
    if len(rows) > 1:
        raise PG73MigrationError("The PostgreSQL rate-limit cleanup setting is duplicated.")
    if not rows:
        return None
    return tuple(rows[0][column] for column in SERVER_SETTING_COLUMNS)


def _validate_source_semantics(source: sqlite3.Connection, now: int) -> dict[str, int]:
    """Validate all source rows with bounded memory, even for large histories."""
    bucket_count = 0
    eligible_buckets = 0
    active_cooldowns = 0
    bucket_cursor = source.execute(
        "SELECT scope,key_hash,tokens,updated_at,window_started_at,counter,consecutive_failures,blocked_until,penalty_level "
        "FROM rate_limit_buckets ORDER BY scope,key_hash"
    )
    while True:
        batch = bucket_cursor.fetchmany(BATCH_SIZE)
        if not batch:
            break
        for row in batch:
            bucket_count += 1
            scope = str(row["scope"] or "")
            key_hash = str(row["key_hash"] or "")
            if not scope or not HEX64_RE.fullmatch(key_hash):
                raise PG73MigrationError("The source contains an invalid rate-limit bucket identity.")
            try:
                tokens = float(row["tokens"])
                if not math.isfinite(tokens) or tokens < 0:
                    raise ValueError
                for column in ("updated_at", "window_started_at", "counter", "consecutive_failures", "blocked_until", "penalty_level"):
                    value = int(row[column])
                    if value < 0:
                        raise ValueError
            except Exception as exc:
                raise PG73MigrationError("The source contains invalid rate-limit bucket counters or timestamps.") from exc
            if int(row["updated_at"]) < now - BUCKET_RETENTION_SECONDS and int(row["blocked_until"] or 0) <= now:
                eligible_buckets += 1
            if int(row["blocked_until"] or 0) > now:
                active_cooldowns += 1

    event_count = 0
    events_eligible = 0
    event_cursor = source.execute(
        "SELECT id,created_at,scope,event_type,key_fingerprint,source_hint,retry_after,actor_user_id,metadata_json "
        "FROM security_events ORDER BY id"
    )
    while True:
        batch = event_cursor.fetchmany(BATCH_SIZE)
        if not batch:
            break
        for row in batch:
            event_count += 1
            if int(row["id"]) <= 0 or int(row["created_at"]) < 0 or int(row["retry_after"]) < 0:
                raise PG73MigrationError("The source contains an invalid security telemetry identifier or timestamp.")
            if not str(row["scope"] or "") or not str(row["event_type"] or ""):
                raise PG73MigrationError("The source contains incomplete security telemetry classification.")
            if not HEX20_RE.fullmatch(str(row["key_fingerprint"] or "")):
                raise PG73MigrationError("The source contains an invalid security telemetry fingerprint.")
            source_hint = str(row["source_hint"] or "unknown")
            # The application persists only masked IP networks or generic labels.
            if source_hint not in {"unknown", "local/unknown"}:
                try:
                    if source_hint.endswith("/64"):
                        network = ipaddress.ip_network(source_hint, strict=True)
                        if network.version != 6 or network.prefixlen != 64:
                            raise ValueError
                    else:
                        address = ipaddress.ip_address(source_hint)
                        if address.version != 4:
                            raise ValueError
                        # IPv4 telemetry is persisted with its final octet masked to zero.
                        octets = source_hint.split(".")
                        if len(octets) != 4 or octets[3] != "0":
                            raise ValueError
                except Exception as exc:
                    raise PG73MigrationError("The source contains unmasked or malformed security telemetry source data.") from exc
            try:
                metadata = json.loads(str(row["metadata_json"] or "{}"))
                if not isinstance(metadata, dict):
                    raise ValueError
            except Exception as exc:
                raise PG73MigrationError("The source contains malformed security telemetry metadata.") from exc
            if int(row["created_at"]) < now - EVENT_RETENTION_SECONDS:
                events_eligible += 1

    return {
        "rate_limit_buckets": bucket_count,
        "security_events": event_count,
        "expired_buckets_eligible_for_retention": eligible_buckets,
        "active_cooldowns": active_cooldowns,
        "security_events_eligible_for_retention": events_eligible,
    }


def _source_inventory(source: sqlite3.Connection, now: int) -> dict[str, Any]:
    integrity = str(source.execute("PRAGMA integrity_check").fetchone()[0]).lower()
    if integrity != "ok":
        raise PG73MigrationError("SQLite integrity check failed during PG-7.3.")
    fk_violation = source.execute("PRAGMA foreign_key_check").fetchone()
    if fk_violation is not None:
        raise PG73MigrationError("SQLite foreign-key validation failed during PG-7.3.")
    semantics = _validate_source_semantics(source, now)
    inventories: dict[str, dict[str, Any]] = {}
    for table, columns in (("rate_limit_buckets", RATE_LIMIT_COLUMNS), ("security_events", SECURITY_EVENT_COLUMNS)):
        rows, digest = _digest_table(source, table, columns)
        inventories[table] = {"rows": rows, "sha256": digest}
    setting = _source_setting(source)
    setting_rows, setting_digest = _digest_setting(setting)
    return {
        "integrity_check": "passed",
        "foreign_key_violations": 0,
        "tables": inventories,
        "rate_limit_last_cleanup_at": {"rows": setting_rows, "sha256": setting_digest, "value_format": "nonnegative_integer"},
        "semantics": semantics,
    }


def _target_identity(conn: Any, target_database: str, *, read_only: bool) -> dict[str, Any]:
    identity = conn.execute(
        "SELECT current_database() AS database, session_user AS session_role, current_user AS effective_role, "
        "current_schema() AS schema_name, current_setting('transaction_read_only') AS transaction_read_only"
    ).fetchone()
    if identity is None:
        raise PG73MigrationError("PostgreSQL identity could not be verified.")
    if (str(identity["database"]) != target_database or str(identity["session_role"]) != "xaciona_migrator"
            or str(identity["effective_role"]) != "xaciona_owner" or str(identity["schema_name"]) != "xaciona"):
        raise PG73MigrationError("PostgreSQL target database, session role or effective owner is unexpected.")
    is_read_only = str(identity["transaction_read_only"]).lower() == "on"
    if is_read_only != read_only:
        raise PG73MigrationError("PostgreSQL transaction read/write mode does not match the requested PG-7.3 mode.")
    return {
        "database": str(identity["database"]),
        "session_role": str(identity["session_role"]),
        "effective_role": str(identity["effective_role"]),
        "schema": str(identity["schema_name"]),
        "transaction_read_only": is_read_only,
    }


def _target_owner(conn: Any, table: str) -> str:
    if table not in {"rate_limit_buckets", "security_events", "server_settings"}:
        raise PG73MigrationError("Internal PG-7.3 table allowlist validation failed.")
    row = conn.execute(
        "SELECT owner.rolname AS owner_name FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_catalog.pg_roles owner ON owner.oid=c.relowner "
        "WHERE n.nspname='xaciona' AND c.relname=? AND c.relkind IN ('r','p')",
        (table,),
    ).fetchone()
    return str(row["owner_name"]) if row else "missing"


def _target_table_inventory(conn: Any) -> dict[str, dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    for table, columns in (("rate_limit_buckets", RATE_LIMIT_COLUMNS), ("security_events", SECURITY_EVENT_COLUMNS)):
        rows, digest = _digest_table(conn, table, columns, schema="xaciona")
        output[table] = {"rows": rows, "sha256": digest}
    setting = _read_setting_target(conn)
    setting_rows, setting_digest = _digest_setting(setting)
    output[SERVER_SETTING_KEY] = {"rows": setting_rows, "sha256": setting_digest}
    return output


def _setting_matches(source: sqlite3.Connection, target: Any) -> tuple[tuple[Any, ...], tuple[Any, ...] | None, bool]:
    source_setting = _source_setting(source)
    target_setting = _read_setting_target(target)
    return source_setting, target_setting, target_setting == source_setting


def _sequence_state(conn: Any) -> dict[str, Any]:
    row = conn.execute("SELECT pg_get_serial_sequence('xaciona.security_events','id') AS sequence_name").fetchone()
    sequence_name = row["sequence_name"] if row else None
    if not sequence_name or not re.fullmatch(r"xaciona\.[A-Za-z_][A-Za-z0-9_]*", str(sequence_name)):
        raise PG73MigrationError("The PostgreSQL security-events identity sequence is unavailable or unsafe.")
    seq_name = str(sequence_name).split(".", 1)[1]
    seq = conn.execute(f"SELECT last_value,is_called FROM xaciona.{seq_name}").fetchone()
    max_id_row = conn.execute("SELECT COALESCE(MAX(id),0) AS max_id FROM xaciona.security_events").fetchone()
    app_privileges = conn.execute(
        "SELECT has_sequence_privilege('xaciona_app', ?, 'USAGE') AS usage_priv, "
        "has_sequence_privilege('xaciona_app', ?, 'SELECT') AS select_priv, "
        "has_sequence_privilege('xaciona_app', ?, 'UPDATE') AS update_priv",
        (str(sequence_name), str(sequence_name), str(sequence_name)),
    ).fetchone()
    last_value = int(seq["last_value"])
    is_called = bool(seq["is_called"])
    max_id = int(max_id_row["max_id"])
    next_value = last_value + 1 if is_called else last_value
    app_access = {
        "usage": bool(app_privileges["usage_priv"]),
        "select": bool(app_privileges["select_priv"]),
        "update": bool(app_privileges["update_priv"]),
    }
    return {
        "sequence_name": str(sequence_name),
        "last_value": last_value,
        "is_called": is_called,
        "max_id": max_id,
        "next_value": next_value,
        "safe": next_value > max_id,
        "application_role_privileges": app_access,
        "application_role_access_absent_until_pg76": not any(app_access.values()),
    }


def _assert_runtime_permission_boundary(conn: Any) -> dict[str, bool]:
    app_privileges = conn.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','SELECT') AS rate_select, "
        "has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','INSERT') AS rate_insert, "
        "has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','UPDATE') AS rate_update, "
        "has_table_privilege('xaciona_app','xaciona.rate_limit_buckets','DELETE') AS rate_delete, "
        "has_table_privilege('xaciona_app','xaciona.security_events','SELECT') AS events_select, "
        "has_table_privilege('xaciona_app','xaciona.security_events','INSERT') AS events_insert, "
        "has_table_privilege('xaciona_app','xaciona.security_events','UPDATE') AS events_update, "
        "has_table_privilege('xaciona_app','xaciona.security_events','DELETE') AS events_delete"
    ).fetchone()
    if not all(bool(app_privileges[name]) for name in ("rate_select", "rate_insert", "rate_update", "rate_delete")):
        raise PG73MigrationError("xaciona_app lost its prevalidated rate-limit bucket runtime CRUD permissions.")
    if any(bool(app_privileges[name]) for name in ("events_select", "events_insert", "events_update", "events_delete")):
        raise PG73MigrationError("xaciona_app has direct security telemetry access before PG-7.6.")
    setting_writes = conn.execute(
        "SELECT has_column_privilege('xaciona_app','xaciona.server_settings','key','INSERT') AS key_insert, "
        "has_column_privilege('xaciona_app','xaciona.server_settings','value','INSERT') AS value_insert, "
        "has_column_privilege('xaciona_app','xaciona.server_settings','key','UPDATE') AS key_update, "
        "has_column_privilege('xaciona_app','xaciona.server_settings','value','UPDATE') AS value_update"
    ).fetchone()
    if any(bool(setting_writes[name]) for name in ("key_insert", "value_insert", "key_update", "value_update")):
        raise PG73MigrationError("xaciona_app has direct server_settings write access before PG-7.6.")
    return {
        "rate_limit_crud_ready": True,
        "security_events_direct_access_absent": True,
        "server_settings_direct_write_absent": True,
        "pg76_grants_deferred": True,
    }


def _audit_guard_state(conn: Any, staging_data_dir: Path, target_database: str) -> dict[str, bool]:
    descriptor_path = staging_data_dir / ".xaciona-pg7-staging"
    pending_path = staging_data_dir / ".xaciona-pg7-audit-chain-import-pending"
    ready_path = staging_data_dir / ".xaciona-pg7-audit-chain-ready"
    try:
        descriptor = json.loads(_safe_regular_file(descriptor_path, "PG-7 staging descriptor").decode("utf-8"))
        pending = _safe_regular_file(pending_path, "PG-7 audit pending marker").decode("utf-8")
    except Exception as exc:
        if isinstance(exc, PG73MigrationError):
            raise
        raise PG73MigrationError("The PG-7.5 audit-chain startup guard is unavailable or malformed.") from exc
    if (descriptor.get("format_version") != 1 or descriptor.get("target_database") != target_database
            or descriptor.get("audit_chain_state") != "pending_pg7_5"):
        raise PG73MigrationError("The PG-7 staging descriptor does not match this target or pending phase.")
    if f"target_database={target_database}" not in pending or "required_phase=PG-7.5" not in pending:
        raise PG73MigrationError("The PG-7 audit-chain pending marker does not match this target.")
    if ready_path.exists():
        raise PG73MigrationError("The PG-7.5 audit-chain ready marker exists prematurely.")
    chain_counts = {}
    for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state"):
        row = conn.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()
        chain_counts[table] = int(row["n"])
    if any(chain_counts.values()):
        raise PG73MigrationError("The PostgreSQL audit chain must remain untouched until PG-7.5.")
    return {"pending_marker_present": True, "ready_marker_absent": True, "application_startup_blocked_until_pg75": True}


def _target_marker_matches(conn: Any, source: sqlite3.Connection, staged_rate_key: bytes) -> bool:
    src = source.execute("SELECT value FROM server_settings WHERE key='rate_limit_key_check'").fetchall()
    tgt = conn.execute("SELECT value FROM xaciona.server_settings WHERE key='rate_limit_key_check'").fetchall()
    if len(src) != 1 or len(tgt) != 1:
        raise PG73MigrationError("The rate-limit cryptographic integrity marker is missing or duplicated.")
    expected = hmac.new(staged_rate_key, KEYS["rate_limit"]["marker_domain"], hashlib.sha256).hexdigest()
    return hmac.compare_digest(str(src[0][0]), expected) and hmac.compare_digest(str(tgt[0][0]), expected)


def _plan_table(source_meta: Mapping[str, Any], target_meta: Mapping[str, Any]) -> str:
    source_rows = int(source_meta["rows"])
    target_rows = int(target_meta["rows"])
    if target_rows == source_rows and hmac.compare_digest(str(target_meta["sha256"]), str(source_meta["sha256"])):
        return "already_matches_source"
    if target_rows == 0:
        return "insert_source_snapshot" if source_rows else "no_op_both_empty"
    raise PG73MigrationError("PostgreSQL contains conflicting partial or different PG-7.3 data; refusing to overwrite it.")


def _plan_setting(source_setting: tuple[Any, ...], target_setting: tuple[Any, ...] | None) -> str:
    if target_setting is None:
        return "insert_source_value"
    if tuple(target_setting) == tuple(source_setting):
        return "already_matches_source"
    raise PG73MigrationError("PostgreSQL rate-limit cleanup setting conflicts with the source; refusing to overwrite it.")


def _insert_table_snapshot(source: sqlite3.Connection, target: Any, table: str, columns: Sequence[str]) -> int:
    if table not in {"rate_limit_buckets", "security_events"}:
        raise PG73MigrationError("Internal PG-7.3 insert allowlist validation failed.")
    order = ",".join(ORDER_BY[table])
    select_columns = ",".join(columns)
    placeholders = ",".join("?" for _ in columns)
    sql = f"INSERT INTO xaciona.{table} ({select_columns}) VALUES ({placeholders})"
    cursor = source.execute(f"SELECT {select_columns} FROM {table} ORDER BY {order}")
    inserted = 0
    while True:
        batch = cursor.fetchmany(BATCH_SIZE)
        if not batch:
            break
        target.executemany(sql, [tuple(row[column] for column in columns) for row in batch])
        inserted += len(batch)
    return inserted


def _advance_security_event_sequence(conn: Any) -> dict[str, Any]:
    state = _sequence_state(conn)
    if state["next_value"] <= state["max_id"]:
        # Explicit historical IDs do not advance an identity sequence. Move it
        # only forwards; setval is non-transactional, and gaps after rollback are
        # safe. Never move the sequence backwards.
        conn.execute(
            "SELECT setval(pg_get_serial_sequence('xaciona.security_events','id')::regclass, ?, true)",
            (state["max_id"],),
        )
        state = _sequence_state(conn)
    if not state["safe"]:
        raise PG73MigrationError("The security-events identity sequence is not ahead of the imported high-water ID.")
    return state


def _migration_snapshot_fingerprint(source_inventory: Mapping[str, Any]) -> str:
    """Fingerprint stable source data only, excluding time-relative retention counts."""
    tables = source_inventory.get("tables")
    cleanup = source_inventory.get("rate_limit_last_cleanup_at")
    if not isinstance(tables, Mapping) or not isinstance(cleanup, Mapping):
        raise PG73MigrationError("The PG-7.3 source snapshot report is incomplete.")
    stable = {
        "tables": {
            name: {"rows": int(tables[name]["rows"]), "sha256": str(tables[name]["sha256"])}
            for name in ("rate_limit_buckets", "security_events")
        },
        "rate_limit_last_cleanup_at": {"rows": int(cleanup["rows"]), "sha256": str(cleanup["sha256"])},
    }
    payload = json.dumps(stable, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_dry_run_report(path: Path, *, target_database: str, current_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    payload = _read_json(path, "PG-7.3 dry-run")
    target = _section(payload, "target", "PG-7.3 dry-run")
    if (payload.get("phase") != PHASE or payload.get("mode") != "dry_run"
            or payload.get("status") != "ready_for_apply"):
        raise PG73MigrationError("The PG-7.3 dry-run report is not in ready_for_apply state.")
    if target.get("database") != target_database:
        raise PG73MigrationError("The PG-7.3 dry-run report targets a different PostgreSQL database.")
    if (payload.get("writes_performed") is not False or payload.get("sqlite_source_modified") is not False
            or payload.get("postgresql_data_modified") is not False
            or payload.get("production_cutover_authorized") is not False):
        raise PG73MigrationError("The PG-7.3 dry-run report does not prove that it was read-only.")
    generated = _parse_timestamp(payload.get("generated_at"), "PG-7.3 dry-run")
    age = (datetime.now(timezone.utc) - generated).total_seconds()
    if age < -300 or age > 24 * 3600:
        raise PG73MigrationError("The PG-7.3 dry-run report is outside its 24-hour apply window.")
    source = _section(payload, "source_inventory", "PG-7.3 dry-run")
    if _migration_snapshot_fingerprint(source) != _migration_snapshot_fingerprint(current_snapshot):
        raise PG73MigrationError("The SQLite rate-limit source changed after PG-7.3 dry-run; rerun dry-run.")
    return payload


def _validate_apply_report(path: Path, *, target_database: str, current_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    payload = _read_json(path, "PG-7.3 Apply")
    target = _section(payload, "target", "PG-7.3 Apply")
    if (payload.get("phase") != PHASE or payload.get("mode") != "apply" or payload.get("status") != "passed"
            or target.get("database") != target_database or payload.get("data_transaction_committed") is not True
            or payload.get("sqlite_source_modified") is not False or payload.get("production_cutover_authorized") is not False):
        raise PG73MigrationError("The PG-7.3 Apply report is not accepted for VerifyOnly.")
    source = _section(payload, "source_inventory", "PG-7.3 Apply")
    if _migration_snapshot_fingerprint(source) != _migration_snapshot_fingerprint(current_snapshot):
        raise PG73MigrationError("The SQLite rate-limit source changed after PG-7.3 Apply.")
    return payload


def _read_target_state(backend: PostgreSQLBackend, *, target_database: str, staging_data_dir: Path,
                       source: sqlite3.Connection, source_inventory: Mapping[str, Any], read_only: bool) -> dict[str, Any]:
    with backend.transaction() as target:
        target.execute("SET TRANSACTION READ ONLY" if read_only else "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        target.execute("SET LOCAL ROLE xaciona_owner")
        target.execute("SET LOCAL search_path TO xaciona")
        identity = _target_identity(target, target_database, read_only=read_only)
        owners = {name: _target_owner(target, name) for name in ("rate_limit_buckets", "security_events", "server_settings")}
        if any(owner != "xaciona_owner" for owner in owners.values()):
            raise PG73MigrationError("One or more PG-7.3 PostgreSQL objects are not owned by xaciona_owner.")
        target_inventory = _target_table_inventory(target)
        plans = {
            "rate_limit_buckets": _plan_table(source_inventory["tables"]["rate_limit_buckets"], target_inventory["rate_limit_buckets"]),
            "security_events": _plan_table(source_inventory["tables"]["security_events"], target_inventory["security_events"]),
        }
        source_setting = _source_setting(source)
        target_setting = _read_setting_target(target)
        plans[SERVER_SETTING_KEY] = _plan_setting(source_setting, target_setting)
        sequence = _sequence_state(target)
        if not sequence["safe"]:
            raise PG73MigrationError("The PostgreSQL security-events identity sequence is unsafe before migration.")
        if not sequence["application_role_access_absent_until_pg76"]:
            raise PG73MigrationError("xaciona_app has premature direct access to the security-events identity sequence; PG-7.6 must define this boundary.")
        marker_matches = _target_marker_matches(target, source, _safe_regular_file(staging_data_dir / "rate_limit.key", "staged rate-limit key"))
        if not marker_matches:
            raise PG73MigrationError("The PostgreSQL rate-limit marker does not match the staged original key.")
        guard = _audit_guard_state(target, staging_data_dir, target_database)
        # Keep the application role's PG-7.6 permissions deferred; this phase
        # validates but never changes runtime grants or role memberships.
        application_privileges = _assert_runtime_permission_boundary(target)
        chain_counts = {}
        for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state"):
            chain_counts[table] = int(target.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()["n"])
        return {
            "identity": identity,
            "owners": owners,
            "tables": target_inventory,
            "plans": plans,
            "sequence_before": sequence,
            "rate_limit_marker_verified": marker_matches,
            "startup_guard": guard,
            "application_privileges_unchanged": application_privileges,
            "audit_chain_rows": chain_counts,
        }


def _apply_transaction(backend: PostgreSQLBackend, *, target_database: str, source: sqlite3.Connection,
                       source_inventory: Mapping[str, Any], staging_data_dir: Path) -> dict[str, Any]:
    with backend.transaction() as target:
        target.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        target.execute("SET LOCAL lock_timeout = '15s'")
        target.execute("SET LOCAL statement_timeout = '300s'")
        target.execute("SET LOCAL synchronous_commit = on")
        target.execute("SET LOCAL ROLE xaciona_owner")
        target.execute("SET LOCAL search_path TO xaciona")
        identity = _target_identity(target, target_database, read_only=False)
        target.execute("SELECT pg_advisory_xact_lock(?, ?)", (ADVISORY_LOCK_1, ADVISORY_LOCK_2))
        target.execute(
            "LOCK TABLE xaciona.rate_limit_buckets, xaciona.security_events, xaciona.server_settings IN SHARE ROW EXCLUSIVE MODE"
        )
        owners = {name: _target_owner(target, name) for name in ("rate_limit_buckets", "security_events", "server_settings")}
        if any(owner != "xaciona_owner" for owner in owners.values()):
            raise PG73MigrationError("One or more PG-7.3 PostgreSQL objects are not owned by xaciona_owner.")
        before = _target_table_inventory(target)
        plans = {
            "rate_limit_buckets": _plan_table(source_inventory["tables"]["rate_limit_buckets"], before["rate_limit_buckets"]),
            "security_events": _plan_table(source_inventory["tables"]["security_events"], before["security_events"]),
        }
        source_setting = _source_setting(source)
        target_setting = _read_setting_target(target)
        plans[SERVER_SETTING_KEY] = _plan_setting(source_setting, target_setting)
        sequence_before = _sequence_state(target)
        if not sequence_before["safe"] or not sequence_before["application_role_access_absent_until_pg76"]:
            raise PG73MigrationError("The PostgreSQL security-events sequence is unsafe or has premature application-role access.")
        marker_matches = _target_marker_matches(target, source, _safe_regular_file(staging_data_dir / "rate_limit.key", "staged rate-limit key"))
        if not marker_matches:
            raise PG73MigrationError("The PostgreSQL rate-limit marker does not match the staged original key.")
        guard = _audit_guard_state(target, staging_data_dir, target_database)
        _assert_runtime_permission_boundary(target)

        inserted = {"rate_limit_buckets": 0, "security_events": 0, SERVER_SETTING_KEY: 0}
        if plans["rate_limit_buckets"] == "insert_source_snapshot":
            inserted["rate_limit_buckets"] = _insert_table_snapshot(source, target, "rate_limit_buckets", RATE_LIMIT_COLUMNS)
        if plans["security_events"] == "insert_source_snapshot":
            inserted["security_events"] = _insert_table_snapshot(source, target, "security_events", SECURITY_EVENT_COLUMNS)
        if plans[SERVER_SETTING_KEY] == "insert_source_value":
            target.execute(
                "INSERT INTO xaciona.server_settings (key,value,updated_at,updated_by_user_id) VALUES (?,?,?,?)",
                source_setting,
            )
            inserted[SERVER_SETTING_KEY] = 1
        sequence = _advance_security_event_sequence(target)
        after = _target_table_inventory(target)
        for table in ("rate_limit_buckets", "security_events"):
            if (after[table]["rows"] != source_inventory["tables"][table]["rows"]
                    or not hmac.compare_digest(after[table]["sha256"], source_inventory["tables"][table]["sha256"])):
                raise PG73MigrationError(f"PG-7.3 in-transaction reconciliation failed for {table}.")
        setting_rows, setting_digest = _digest_setting(source_setting)
        if after[SERVER_SETTING_KEY]["rows"] != setting_rows or not hmac.compare_digest(after[SERVER_SETTING_KEY]["sha256"], setting_digest):
            raise PG73MigrationError("PG-7.3 in-transaction reconciliation failed for the rate-limit cleanup setting.")
        chain_counts = {}
        for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state"):
            chain_counts[table] = int(target.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()["n"])
        if any(chain_counts.values()):
            raise PG73MigrationError("PG-7.3 unexpectedly changed audit-chain tables; transaction aborted.")
        return {
            "identity": identity,
            "owners": owners,
            "plans": plans,
            "inserted": inserted,
            "target_after_transaction": after,
            "sequence_after": sequence,
            "startup_guard": guard,
            "audit_chain_rows_untouched": chain_counts,
        }


def _load_staged_rate_key(staging_data_dir: Path) -> bytes:
    key = _safe_regular_file(staging_data_dir / "rate_limit.key", "staged rate-limit key")
    if len(key) != 32:
        raise PG73MigrationError("The staged rate-limit key has an invalid format.")
    return key


def _verify_rate_limit_fingerprint_compatibility(source_key: bytes, staged_key: bytes) -> bool:
    """Compare the actual application fingerprint implementation under both keys."""
    from app import rate_limit as rate_limit_module
    previous = rate_limit_module._KEY
    try:
        rate_limit_module._KEY = source_key
        source_fingerprint = rate_limit_module.fingerprint("pg73-continuity-probe", "synthetic-only")
        rate_limit_module._KEY = staged_key
        staged_fingerprint = rate_limit_module.fingerprint("pg73-continuity-probe", "synthetic-only")
        return (HEX64_RE.fullmatch(source_fingerprint) is not None
                and hmac.compare_digest(source_fingerprint, staged_fingerprint))
    finally:
        rate_limit_module._KEY = previous


def run_pg73_migration(
    *,
    sqlite_path: Path,
    source_data_dir: Path,
    staging_data_dir: Path,
    target_database: str,
    pg71_report: Path,
    pg72_marker_apply_report: Path,
    pg72_key_apply_report: Path,
    pg72_key_verify_report: Path,
    mode: str = "dry_run",
    dry_run_report: Path | None = None,
    state_migration_report: Path | None = None,
    report_path: Path | None = None,
) -> dict[str, Any]:
    if mode not in {"dry_run", "apply", "verify_only"}:
        raise PG73MigrationError("Unsupported PG-7.3 execution mode.")
    if not TARGET_DATABASE_RE.fullmatch(target_database):
        raise PG73MigrationError("PG-7.3 requires an isolated xaciona_pg42_* staging database.")
    settings = load_database_settings()
    if (settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator"
            or settings.postgres_database != target_database):
        raise PG73MigrationError("Configured PostgreSQL target does not match the required xaciona_migrator staging identity.")
    host = (settings.postgres_host or "").strip().strip("[]")
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = host.lower() == "localhost"
    from tools.database_migration.pg7_rehearsal_target import permits_disposable_port
    if not is_loopback or (settings.postgres_port != 5432 and not permits_disposable_port(settings)):
        raise PG73MigrationError("PG-7.3 only permits the local staging PostgreSQL listener on loopback port 5432.")

    sqlite_path = Path(sqlite_path).resolve(strict=True)
    source_data_dir = Path(source_data_dir).resolve(strict=True)
    staging_data_dir = Path(staging_data_dir).resolve(strict=True)
    if sqlite_path.parent != source_data_dir or sqlite_path.name != "officechat.db":
        raise PG73MigrationError("PG-7.3 requires officechat.db inside the selected source data directory.")
    if source_data_dir == staging_data_dir or source_data_dir in staging_data_dir.parents or staging_data_dir in source_data_dir.parents:
        raise PG73MigrationError("Source and PostgreSQL staging data directories must be separate non-nested roots.")

    prerequisites = _validate_prerequisite_reports(
        pg71_path=pg71_report,
        pg72_marker_apply_path=pg72_marker_apply_report,
        pg72_key_apply_path=pg72_key_apply_report,
        pg72_key_verify_path=pg72_key_verify_report,
        target_database=target_database,
        sqlite_path=sqlite_path,
    )
    source_rate_key = _safe_regular_file(source_data_dir / "rate_limit.key", "original rate-limit key")
    staged_rate_key = _load_staged_rate_key(staging_data_dir)
    if not hmac.compare_digest(source_rate_key, staged_rate_key):
        raise PG73MigrationError("The staged rate-limit key does not exactly match the original SQLite key.")
    if not _verify_rate_limit_fingerprint_compatibility(source_rate_key, staged_rate_key):
        raise PG73MigrationError("The source and staged rate-limit keys do not produce identical XACIONA fingerprints.")

    source = _open_sqlite_readonly(sqlite_path)
    backend = PostgreSQLBackend(settings)
    try:
        now = int(time.time())
        source_inventory = _source_inventory(source, now)
        # PG-7.1 is an integrity baseline. Do not silently accept a source that
        # changed between PG-7.1 and this phase.
        expected = prerequisites["pg71_source_inventory"]
        for table in ("rate_limit_buckets", "security_events"):
            current = source_inventory["tables"][table]
            if (current["rows"] != expected[table]["rows"]
                    or not hmac.compare_digest(current["sha256"], expected[table]["sha256"])):
                raise PG73MigrationError(f"SQLite {table} changed after PG-7.1; rerun the read-only security preflight.")

        if mode == "dry_run":
            target_state = _read_target_state(
                backend, target_database=target_database, staging_data_dir=staging_data_dir,
                source=source, source_inventory=source_inventory, read_only=True,
            )
            report = _build_report(
                mode=mode, status="ready_for_apply", target_database=target_database,
                source_inventory=source_inventory, target_state=target_state,
                prerequisites=prerequisites, writes_performed=False,
                data_transaction_committed=False, inserted={"rate_limit_buckets": 0, "security_events": 0, SERVER_SETTING_KEY: 0},
                sqlite_source_modified=False, postgresql_data_modified=False,
            )
        elif mode == "apply":
            if dry_run_report is None:
                raise PG73MigrationError("PG-7.3 Apply requires a successful dry-run report.")
            dry_payload = _validate_dry_run_report(dry_run_report, target_database=target_database, current_snapshot=source_inventory)
            apply_state = _apply_transaction(
                backend, target_database=target_database, source=source,
                source_inventory=source_inventory, staging_data_dir=staging_data_dir,
            )
            # _apply_transaction returns only after backend.transaction() commits.
            # Any subsequent verification failure must report committed writes;
            # the operator must use VerifyOnly and must never repeat Apply blindly.
            try:
                verified_state = _read_target_state(
                    backend, target_database=target_database, staging_data_dir=staging_data_dir,
                    source=source, source_inventory=source_inventory, read_only=True,
                )
            except Exception as exc:
                report = {
                    "report_version": REPORT_VERSION, "phase": PHASE, "mode": mode,
                    "generated_at": _utc_now(), "status": "blocked_after_commit",
                    "issues": [{"code": "post_commit_verification_failed", "severity": "error",
                                "message": "PG-7.3 committed its data transaction but post-commit verification failed. Do not rerun Apply; use VerifyOnly after investigation."}],
                    "exception_type": type(exc).__name__, "data_transaction_committed": True,
                    "writes_performed": True, "sqlite_source_modified": False,
                    "postgresql_data_modified": True, "production_cutover_authorized": False,
                    "source_inventory": source_inventory, "prerequisites": prerequisites,
                    "target": {"database": target_database, "session_role": "xaciona_migrator",
                               "effective_role": "xaciona_owner", "audit_chain_initialization": "deferred_until_pg7_5"},
                    "inserted_rows": dict(apply_state["inserted"]),
                    "audit_chain_initialized": False, "keys_rotated": False,
                }
                if report_path is not None:
                    try:
                        _write_report(Path(report_path), report)
                    except Exception:
                        pass
                return report
            verified_state["plans"] = apply_state["plans"]
            verified_state["owners"] = apply_state["owners"]
            verified_state["sequence_after"] = apply_state["sequence_after"]
            verified_state["audit_chain_rows"] = apply_state["audit_chain_rows_untouched"]
            report = _build_report(
                mode=mode, status="passed", target_database=target_database,
                source_inventory=source_inventory, target_state=verified_state,
                prerequisites=prerequisites, writes_performed=True,
                data_transaction_committed=True, inserted=apply_state["inserted"],
                sqlite_source_modified=False, postgresql_data_modified=True,
                apply_state=apply_state,
                dry_run_reference={"generated_at": dry_payload.get("generated_at"), "status": dry_payload.get("status")},
            )
        else:
            if state_migration_report is None:
                raise PG73MigrationError("PG-7.3 VerifyOnly requires the original PG-7.3 Apply report.")
            apply_payload = _validate_apply_report(state_migration_report, target_database=target_database, current_snapshot=source_inventory)
            target_state = _read_target_state(
                backend, target_database=target_database, staging_data_dir=staging_data_dir,
                source=source, source_inventory=source_inventory, read_only=True,
            )
            for table in ("rate_limit_buckets", "security_events", SERVER_SETTING_KEY):
                if target_state["tables"][table]["rows"] != source_inventory["tables"].get(table, source_inventory["rate_limit_last_cleanup_at"])["rows"]:
                    raise PG73MigrationError(f"PG-7.3 VerifyOnly row reconciliation failed for {table}.")
                if not hmac.compare_digest(target_state["tables"][table]["sha256"], source_inventory["tables"].get(table, source_inventory["rate_limit_last_cleanup_at"])["sha256"]):
                    raise PG73MigrationError(f"PG-7.3 VerifyOnly hash reconciliation failed for {table}.")
            report = _build_report(
                mode=mode, status="passed", target_database=target_database,
                source_inventory=source_inventory, target_state=target_state,
                prerequisites=prerequisites, writes_performed=False,
                data_transaction_committed=False, inserted={"rate_limit_buckets": 0, "security_events": 0, SERVER_SETTING_KEY: 0},
                sqlite_source_modified=False, postgresql_data_modified=False,
                prior_apply_reference={"generated_at": apply_payload.get("generated_at"), "status": apply_payload.get("status")},
            )
        report["generated_at"] = _utc_now()
        if report_path is not None:
            _write_report(Path(report_path), report)
        return report
    finally:
        try:
            source.rollback()
        except Exception:
            pass
        source.close()
        backend.close()


def _build_report(*, mode: str, status: str, target_database: str,
                  source_inventory: Mapping[str, Any], target_state: Mapping[str, Any],
                  prerequisites: Mapping[str, Any], writes_performed: bool,
                  data_transaction_committed: bool, inserted: Mapping[str, int],
                  sqlite_source_modified: bool, postgresql_data_modified: bool,
                  apply_state: Mapping[str, Any] | None = None,
                  dry_run_reference: Mapping[str, Any] | None = None,
                  prior_apply_reference: Mapping[str, Any] | None = None) -> dict[str, Any]:
    target_tables = target_state["tables"]
    comparisons = {}
    for table in ("rate_limit_buckets", "security_events"):
        src = source_inventory["tables"][table]
        dst = target_tables[table]
        comparisons[table] = {
            "source_rows": src["rows"], "target_rows": dst["rows"],
            "source_sha256": src["sha256"], "target_sha256": dst["sha256"],
            "matches": src["rows"] == dst["rows"] and hmac.compare_digest(src["sha256"], dst["sha256"]),
        }
    src_setting = source_inventory["rate_limit_last_cleanup_at"]
    dst_setting = target_tables[SERVER_SETTING_KEY]
    comparisons[SERVER_SETTING_KEY] = {
        "source_rows": src_setting["rows"], "target_rows": dst_setting["rows"],
        "source_sha256": src_setting["sha256"], "target_sha256": dst_setting["sha256"],
        "matches": src_setting["rows"] == dst_setting["rows"] and hmac.compare_digest(src_setting["sha256"], dst_setting["sha256"]),
    }
    report = {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "mode": mode,
        "generated_at": _utc_now(),
        "status": status,
        "issues": [],
        "writes_performed": writes_performed,
        "data_transaction_committed": data_transaction_committed,
        "sqlite_source_modified": sqlite_source_modified,
        "postgresql_data_modified": postgresql_data_modified,
        "production_cutover_authorized": False,
        "redis": {"used": False, "required": False, "authoritative": False},
        "retention": {
            "bucket_retention_days": BUCKET_RETENTION_SECONDS // 86400,
            "security_event_retention_days": EVENT_RETENTION_SECONDS // 86400,
            "expired_buckets_eligible_at_preflight": source_inventory["semantics"]["expired_buckets_eligible_for_retention"],
            "security_events_eligible_at_preflight": source_inventory["semantics"]["security_events_eligible_for_retention"],
            "expired_buckets_deleted_during_migration": 0,
            "security_events_deleted_during_migration": 0,
            "all_source_rows_preserved": True,
        },
        "prerequisites": dict(prerequisites),
        "source": {"backend": "sqlite", "database_file_name": "officechat.db", "read_only": True, "snapshot_started": True},
        "source_inventory": dict(source_inventory),
        "target": {
            "backend": "postgresql", "database": target_database,
            "session_role": target_state["identity"]["session_role"],
            "effective_role": target_state["identity"]["effective_role"],
            "schema": "xaciona", "tables": target_tables,
            "relationships": {"security_events_actor_fk_enforced_by_postgresql": True},
            "sequence": target_state.get("sequence_after", target_state.get("sequence_before")),
            "object_owners": target_state.get("owners", {}),
            "runtime_permissions": target_state.get("application_privileges_unchanged", {
                "pg76_grants_deferred": True,
                "rate_limit_crud_ready": True,
                "security_events_direct_access_absent": True,
            }),
            "startup_guard": target_state["startup_guard"],
            "audit_chain_rows_untouched": target_state.get("audit_chain_rows", target_state.get("audit_chain_rows_untouched", {})),
        },
        "migration_plan": target_state.get("plans", {}),
        "inserted_rows": dict(inserted),
        "reconciliation": comparisons,
        "audit_chain_initialized": False,
        "keys_rotated": False,
        "key_files_modified": False,
        "staging_key_files_modified": False,
        "cutover_authorized": False,
    }
    if apply_state:
        report["apply_details"] = {
            "inserted_rows": dict(apply_state["inserted"]),
            "sequence_after": apply_state["sequence_after"],
        }
    if dry_run_reference:
        report["dry_run_reference"] = dict(dry_run_reference)
    if prior_apply_reference:
        report["prior_apply_reference"] = dict(prior_apply_reference)
    if not all(item["matches"] for item in comparisons.values()):
        if mode != "dry_run":
            report["status"] = "blocked"
            report["issues"].append({"code": "reconciliation_mismatch", "severity": "error", "message": "PG-7.3 source and target rate-limit state do not reconcile."})
    return report


def _write_report(path: Path, payload: Mapping[str, Any]) -> None:
    path = Path(os.path.abspath(os.fspath(path)))
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise PG73MigrationError("The sanitized PG-7.3 report could not be written safely.") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.3 rate-limit state and telemetry migration")
    parser.add_argument("--sqlite-path", required=True, type=Path)
    parser.add_argument("--source-data-directory", required=True, type=Path)
    parser.add_argument("--staging-data-directory", required=True, type=Path)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--pg71-report", required=True, type=Path)
    parser.add_argument("--pg72-marker-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-verify-report", required=True, type=Path)
    parser.add_argument("--mode", choices=("dry_run", "apply", "verify_only"), default="dry_run")
    parser.add_argument("--dry-run-report", type=Path)
    parser.add_argument("--state-migration-report", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = run_pg73_migration(
            sqlite_path=args.sqlite_path,
            source_data_dir=args.source_data_directory,
            staging_data_dir=args.staging_data_directory,
            target_database=args.target_database,
            pg71_report=args.pg71_report,
            pg72_marker_apply_report=args.pg72_marker_apply_report,
            pg72_key_apply_report=args.pg72_key_apply_report,
            pg72_key_verify_report=args.pg72_key_verify_report,
            mode=args.mode,
            dry_run_report=args.dry_run_report,
            state_migration_report=args.state_migration_report,
            report_path=args.report,
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if report.get("status") in {"ready_for_apply", "passed"} else 2
    except PG73MigrationError as exc:
        failed = {
            "report_version": REPORT_VERSION,
            "phase": PHASE,
            "mode": args.mode,
            "generated_at": _utc_now(),
            "status": "blocked",
            "issues": [{"code": "pg73_blocked", "severity": "error", "message": str(exc)}],
            "writes_performed": False,
            "sqlite_source_modified": False,
            "production_cutover_authorized": False,
        }
        try:
            _write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(failed, indent=2, sort_keys=True), file=sys.stderr)
        return 2
    except Exception as exc:
        failed = {
            "report_version": REPORT_VERSION,
            "phase": PHASE,
            "mode": args.mode,
            "generated_at": _utc_now(),
            "status": "blocked",
            "issues": [{"code": "pg73_unexpected_failure", "severity": "error", "message": "PG-7.3 failed safely; no source changes were performed."}],
            "exception_type": type(exc).__name__,
            "writes_performed": False,
            "sqlite_source_modified": False,
            "production_cutover_authorized": False,
        }
        try:
            _write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(failed, indent=2, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
