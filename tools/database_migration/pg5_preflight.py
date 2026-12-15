"""PG-5.1 read-only inventory and readiness checks for messaging/group migration.

This first PG-5 implementation stage does not import records. It opens the
SQLite source read-only in one snapshot and inspects the isolated PostgreSQL
staging target in a read-only transaction as xaciona_migrator / xaciona_owner.
Only counts, validation outcomes and SHA-256 digests are written to reports.
Message bodies, names, token hashes, attachment bytes and credentials are
never included in reports.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import quote

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from app.database.backends.postgresql_schema import validate_postgresql_schema

PHASE = "PG-5.1"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
MAX_REPORT_BYTES = 2_000_000

USER_COLUMNS: tuple[str, ...] = (
    "id", "username", "display_name", "bio", "avatar_mime", "avatar_blob",
    "password_hash", "is_admin", "is_active", "created_at",
    "username_updated_at", "deactivated_until", "totp_enabled",
    "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter",
)

@dataclass(frozen=True, slots=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    order_by: tuple[str, ...]

    @property
    def columns_sql(self) -> str:
        return ",".join(self.columns)

    @property
    def order_sql(self) -> str:
        return ",".join(self.order_by)


TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec("groups", (
        "id", "name", "kind", "created_by", "created_at", "disappearing_seconds",
        "bio", "avatar_mime", "avatar_blob",
    ), ("id",)),
    TableSpec("members", ("group_id", "user_id", "role"), ("group_id", "user_id")),
    TableSpec("conversation_user_state", (
        "user_id", "group_id", "archived_at", "pinned_at", "favorite",
        "manual_unread", "last_read_message_id", "hidden_at", "updated_at",
    ), ("user_id", "group_id")),
    TableSpec("group_member_events", (
        "id", "group_id", "user_id", "username_snapshot", "event_type",
        "created_at", "actor_user_id", "actor_username_snapshot",
    ), ("id",)),
    TableSpec("blocked_users", ("blocker_id", "blocked_id", "created_at"), ("blocker_id", "blocked_id")),
    TableSpec("messages", (
        "id", "group_id", "user_id", "body", "file_id", "created_at", "expires_at",
        "reply_to_id", "forwarded_from_id", "pinned_at", "pinned_by_id", "moderation_label",
        "attachment_name", "attachment_mime", "deleted_by_user_id", "deleted_for_everyone",
        "attachment_deleted_by_user_id", "attachment_deleted_by_username", "attachment_deleted_at",
        "attachment_deletion_source", "message_deleted_at", "message_deleted_by_user_id",
        "message_deleted_by_username",
    ), ("id",)),
    TableSpec("message_reactions", ("message_id", "user_id", "emoji", "created_at"), ("message_id", "user_id", "emoji")),
    TableSpec("message_stars", ("message_id", "user_id", "created_at"), ("message_id", "user_id")),
    TableSpec("message_reports", ("message_id", "user_id", "created_at"), ("message_id", "user_id")),
    TableSpec("message_user_deletions", ("message_id", "user_id", "deleted_at"), ("message_id", "user_id")),
    TableSpec("message_user_hidden", ("message_id", "user_id", "hidden_at"), ("message_id", "user_id")),
)
TABLE_BY_NAME = {spec.name: spec for spec in TABLE_SPECS}
PG5_TABLES = tuple(spec.name for spec in TABLE_SPECS)
FILE_COLUMNS = ("id", "group_id", "uploader_id", "name", "size", "mime", "created_at")
FILE_ORDER = ("id",)

# SQLite additive baseline migrations extend messages beyond the original DDL.
REQUIRED_SOURCE_COLUMNS: dict[str, frozenset[str]] = {
    "users": frozenset(USER_COLUMNS),
    "groups": frozenset(TABLE_BY_NAME["groups"].columns),
    "members": frozenset(TABLE_BY_NAME["members"].columns),
    "conversation_user_state": frozenset(TABLE_BY_NAME["conversation_user_state"].columns),
    "group_member_events": frozenset(TABLE_BY_NAME["group_member_events"].columns),
    "blocked_users": frozenset(TABLE_BY_NAME["blocked_users"].columns),
    "files": frozenset(FILE_COLUMNS),
    "messages": frozenset(TABLE_BY_NAME["messages"].columns),
    "message_reactions": frozenset(TABLE_BY_NAME["message_reactions"].columns),
    "message_stars": frozenset(TABLE_BY_NAME["message_stars"].columns),
    "message_reports": frozenset(TABLE_BY_NAME["message_reports"].columns),
    "message_user_deletions": frozenset(TABLE_BY_NAME["message_user_deletions"].columns),
    "message_user_hidden": frozenset(TABLE_BY_NAME["message_user_hidden"].columns),
}

RUNTIME_TABLE_PRIVILEGES: dict[str, tuple[str, ...]] = {
    name: ("SELECT", "INSERT", "UPDATE", "DELETE")
    for name in (*PG5_TABLES, "files")
}
RUNTIME_SEQUENCES = ("groups_id_seq", "messages_id_seq", "group_member_events_id_seq")


class PG5PreflightError(RuntimeError):
    """Sanitized PG-5.1 failure safe to display to an operator."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_regular_file(path: Path, label: str) -> Path:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise PG5PreflightError(f"{label} is unavailable.") from exc
    if stat.S_ISLNK(metadata.st_mode) or (int(getattr(metadata, "st_file_attributes", 0)) & 0x400):
        raise PG5PreflightError(f"{label} must not be a symbolic link or Windows reparse point.")
    if not stat.S_ISREG(metadata.st_mode):
        raise PG5PreflightError(f"{label} must be a regular file.")
    return path.resolve(strict=True)


def _readonly_sqlite_uri(path: Path) -> str:
    normalized = path.resolve(strict=True).as_posix()
    return f"file:{quote(normalized, safe='/:')}?mode=ro"


def open_source_readonly(path: Path) -> sqlite3.Connection:
    safe = _safe_regular_file(path, "SQLite source database")
    try:
        connection = sqlite3.connect(_readonly_sqlite_uri(safe), uri=True, timeout=15.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        if int(connection.execute("PRAGMA query_only").fetchone()[0]) != 1:
            connection.close()
            raise PG5PreflightError("SQLite read-only enforcement could not be confirmed.")
        connection.execute("BEGIN")
        return connection
    except PG5PreflightError:
        raise
    except sqlite3.Error as exc:
        raise PG5PreflightError(
            "SQLite source could not be opened read-only. Check the source file and its WAL/SHM sidecars; no changes were attempted."
        ) from exc


def _table_names(source: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in source.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}


def _columns(source: sqlite3.Connection, table: str) -> set[str]:
    if not re.fullmatch(r"[a-z_]+", table):
        raise PG5PreflightError("Internal source table allowlist is invalid.")
    return {str(row["name"]) for row in source.execute(f'PRAGMA table_info("{table}")')}


def _normalize_value(value: Any) -> Any:
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, bytearray):
        return bytes(value)
    return value


def _hash_value(digest: Any, value: Any) -> None:
    value = _normalize_value(value)
    if value is None:
        digest.update(b"N\x00")
        return
    if isinstance(value, bytes):
        tag, payload = b"B", value
    elif isinstance(value, bool):
        tag, payload = b"I", ("1" if value else "0").encode("ascii")
    elif isinstance(value, int):
        tag, payload = b"I", str(value).encode("ascii")
    else:
        tag, payload = b"S", str(value).encode("utf-8", "strict")
    digest.update(tag)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)


def _hash_record(digest: Any, record: Sequence[Any]) -> None:
    digest.update(b"R")
    digest.update(len(record).to_bytes(4, "big"))
    for value in record:
        _hash_value(digest, value)


def _digest_source(source: sqlite3.Connection, spec: TableSpec) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    query = f"SELECT {spec.columns_sql} FROM {spec.name} ORDER BY {spec.order_sql}"
    for row in source.execute(query):
        _hash_record(digest, tuple(row[column] for column in spec.columns))
        count += 1
    return count, digest.hexdigest()


def _digest_source_files_dependency(source: sqlite3.Connection) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    columns = ",".join(f"f.{column}" for column in FILE_COLUMNS)
    query = (
        f"SELECT {columns} FROM files f WHERE EXISTS "
        "(SELECT 1 FROM messages m WHERE m.file_id=f.id) ORDER BY f.id"
    )
    for row in source.execute(query):
        _hash_record(digest, tuple(row[column] for column in FILE_COLUMNS))
        count += 1
    return count, digest.hexdigest()


def _count(source: sqlite3.Connection, query: str, params: tuple[Any, ...] = ()) -> int:
    row = source.execute(query, params).fetchone()
    return int(row[0] or 0) if row is not None else 0


def _inspect_dm_groups(source: sqlite3.Connection) -> dict[str, int]:
    total = 0
    invalid_name = 0
    invalid_pair = 0
    invalid_kind = _count(source, "SELECT COUNT(*) FROM groups WHERE kind NOT IN ('chat','announcement','dm')")
    rows = source.execute("SELECT id,name FROM groups WHERE kind='dm' ORDER BY id").fetchall()
    for row in rows:
        total += 1
        name = str(row["name"] or "")
        match = re.fullmatch(r"dm:(\d+):(\d+)", name)
        if not match:
            invalid_name += 1
            continue
        lower_id, higher_id = int(match.group(1)), int(match.group(2))
        if lower_id >= higher_id:
            invalid_name += 1
            continue
        member_ids = [int(item[0]) for item in source.execute(
            "SELECT user_id FROM members WHERE group_id=? ORDER BY user_id", (int(row["id"]),)
        )]
        if member_ids != [lower_id, higher_id]:
            invalid_pair += 1
    return {
        "direct_message_groups": total,
        "invalid_canonical_names": invalid_name,
        "invalid_participant_pairs": invalid_pair,
        "invalid_group_kinds": invalid_kind,
    }


def _source_validation(source: sqlite3.Connection) -> dict[str, Any]:
    integrity_rows = [str(row[0]) for row in source.execute("PRAGMA integrity_check")]
    integrity_ok = len(integrity_rows) == 1 and integrity_rows[0].lower() == "ok"

    fk_rows = source.execute("PRAGMA foreign_key_check").fetchall()
    fk_counts = Counter(str(row[0]) for row in fk_rows)

    group_kind_rows = source.execute(
        "SELECT kind,COUNT(*) AS rows FROM groups GROUP BY kind ORDER BY kind"
    ).fetchall()
    role_rows = source.execute(
        "SELECT role,COUNT(*) AS rows FROM members GROUP BY role ORDER BY role"
    ).fetchall()
    dm = _inspect_dm_groups(source)

    last_read_orphans = _count(source,
        "SELECT COUNT(*) FROM conversation_user_state cs "
        "WHERE cs.last_read_message_id<>0 AND NOT EXISTS "
        "(SELECT 1 FROM messages m WHERE m.id=cs.last_read_message_id)"
    )
    reply_orphans = _count(source,
        "SELECT COUNT(*) FROM messages m WHERE m.reply_to_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM messages target WHERE target.id=m.reply_to_id)"
    )
    forward_orphans = _count(source,
        "SELECT COUNT(*) FROM messages m WHERE m.forwarded_from_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM messages target WHERE target.id=m.forwarded_from_id)"
    )
    missing_file_rows = _count(source,
        "SELECT COUNT(*) FROM messages m WHERE m.file_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM files f WHERE f.id=m.file_id)"
    )
    distinct_referenced_files = _count(source,
        "SELECT COUNT(DISTINCT file_id) FROM messages WHERE file_id IS NOT NULL"
    )
    invalid_roles = _count(source, "SELECT COUNT(*) FROM members WHERE role NOT IN ('admin','member','readonly')")
    self_blocks = _count(source, "SELECT COUNT(*) FROM blocked_users WHERE blocker_id=blocked_id")
    missing_group_membership_for_dm = int(dm["invalid_participant_pairs"])

    return {
        "integrity": {"status": "passed" if integrity_ok else "failed", "messages": 0 if integrity_ok else len(integrity_rows)},
        "foreign_keys": {"status": "passed" if not fk_rows else "failed", "violations": len(fk_rows), "by_table": dict(sorted(fk_counts.items()))},
        "group_kinds": {str(row["kind"]): int(row["rows"]) for row in group_kind_rows},
        "membership_roles": {str(row["role"]): int(row["rows"]) for row in role_rows},
        "direct_messages": dm,
        "message_references": {
            "unresolved_replies": reply_orphans,
            "unresolved_forwards": forward_orphans,
            "unresolved_conversation_read_cursors": last_read_orphans,
            "messages_with_file_reference": _count(source, "SELECT COUNT(*) FROM messages WHERE file_id IS NOT NULL"),
            "distinct_referenced_files": distinct_referenced_files,
            "missing_referenced_file_rows": missing_file_rows,
        },
        "semantics": {
            "invalid_member_roles": invalid_roles,
            "self_block_rows": self_blocks,
            "expired_messages_preserved": _count(source, "SELECT COUNT(*) FROM messages WHERE expires_at IS NOT NULL AND expires_at<=CAST(strftime('%s','now') AS INTEGER)"),
            "message_user_deletion_rows": _count(source, "SELECT COUNT(*) FROM message_user_deletions"),
            "message_user_hidden_rows": _count(source, "SELECT COUNT(*) FROM message_user_hidden"),
        },
    }


def _source_inventory(source: sqlite3.Connection) -> dict[str, Any]:
    counts: dict[str, Any] = {}
    digests: dict[str, Any] = {}
    for spec in TABLE_SPECS:
        count, digest = _digest_source(source, spec)
        counts[spec.name] = count
        digests[spec.name] = {"rows": count, "sha256": digest}
    file_count, file_digest = _digest_source_files_dependency(source)
    counts["files_dependency"] = file_count
    digests["files_dependency"] = {"rows": file_count, "sha256": file_digest}
    counts["users"] = _count(source, "SELECT COUNT(*) FROM users")
    user_digest = hashlib.sha256()
    user_count = 0
    for row in source.execute("SELECT " + ",".join(USER_COLUMNS) + " FROM users ORDER BY id"):
        _hash_record(user_digest, tuple(row[column] for column in USER_COLUMNS))
        user_count += 1
    digests["users"] = {"rows": user_count, "sha256": user_digest.hexdigest()}
    counts["groups_by_kind"] = _source_group_counts(source)
    counts["messages_expired"] = _count(source, "SELECT COUNT(*) FROM messages WHERE expires_at IS NOT NULL AND expires_at<=CAST(strftime('%s','now') AS INTEGER)")
    counts["group_avatar_blobs"] = _count(source, "SELECT COUNT(*) FROM groups WHERE avatar_blob IS NOT NULL")
    counts["group_avatar_bytes"] = _count(source, "SELECT COALESCE(SUM(length(avatar_blob)),0) FROM groups")
    return {"counts": counts, "integrity_digests": digests}


def _source_group_counts(source: sqlite3.Connection) -> dict[str, int]:
    return {str(row["kind"]): int(row["rows"]) for row in source.execute(
        "SELECT kind,COUNT(*) AS rows FROM groups GROUP BY kind ORDER BY kind"
    )}


def _validate_prerequisite_report(path: Path, expected_phase: str, target_database: str, source_name: str, *, expected_mode: str | None = None) -> Mapping[str, Any]:
    safe = _safe_regular_file(path, f"{expected_phase} acceptance report")
    if safe.stat().st_size > MAX_REPORT_BYTES:
        raise PG5PreflightError(f"{expected_phase} report exceeds the permitted size.")
    try:
        report = json.loads(safe.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PG5PreflightError(f"{expected_phase} report is not valid readable JSON.") from exc
    if not isinstance(report, dict) or report.get("phase") != expected_phase or report.get("status") != "passed":
        raise PG5PreflightError(f"A passed {expected_phase} report is required.")
    try:
        generated = datetime.fromisoformat(str(report["generated_at"]).replace("Z", "+00:00"))
        if generated.tzinfo is None:
            raise ValueError("timezone missing")
        age_seconds = time.time() - generated.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise PG5PreflightError(f"The {expected_phase} report timestamp is missing or invalid.") from exc
    if age_seconds < -300 or age_seconds > 24 * 60 * 60:
        raise PG5PreflightError(f"The {expected_phase} report must be no more than 24 hours old; rerun its verification.")
    if expected_mode and report.get("mode") != expected_mode:
        raise PG5PreflightError(f"The {expected_phase} report must be from {expected_mode} mode.")
    if report.get("cutover_authorized", report.get("production_cutover_authorized")) is not False:
        raise PG5PreflightError(f"The {expected_phase} report does not preserve the no-cutover invariant.")
    source = report.get("source") or {}
    target = report.get("target") or report.get("postgresql_target") or {}
    if expected_phase != "PG-4.6":
        if source.get("backend") != "sqlite" or source.get("file_name") != source_name:
            raise PG5PreflightError(f"The {expected_phase} report refers to a different SQLite source.")
    if target.get("database") != target_database:
        raise PG5PreflightError(f"The {expected_phase} report refers to a different PostgreSQL target.")
    return report


def _inspect_source(path: Path) -> dict[str, Any]:
    source = open_source_readonly(path)
    try:
        present = _table_names(source)
        missing_tables = sorted(set(REQUIRED_SOURCE_COLUMNS) - present)
        missing_columns: dict[str, list[str]] = {}
        for table in sorted(set(REQUIRED_SOURCE_COLUMNS) & present):
            missing = sorted(REQUIRED_SOURCE_COLUMNS[table] - _columns(source, table))
            if missing:
                missing_columns[table] = missing
        if missing_tables or missing_columns:
            return {
                "status": "blocked",
                "schema": {"missing_tables": missing_tables, "missing_columns": missing_columns},
                "integrity": {"status": "not_checked"},
                "inventory": None,
                "validations": {},
                "issues": [{"severity": "error", "code": "sqlite_schema_drift", "message": "The SQLite source is missing one or more PG-5 tables or required columns."}],
            }
        validations = _source_validation(source)
        inventory = _source_inventory(source)
        issues: list[dict[str, str]] = []
        blockers: list[str] = []
        warnings: list[str] = []
        if validations["integrity"]["status"] != "passed":
            blockers.append("sqlite_integrity_check_failed")
        if validations["foreign_keys"]["status"] != "passed":
            blockers.append("sqlite_foreign_key_violations")
        dm = validations["direct_messages"]
        if dm["invalid_canonical_names"] or dm["invalid_participant_pairs"] or dm["invalid_group_kinds"]:
            blockers.append("direct_message_identity_anomalies")
        if validations["semantics"]["invalid_member_roles"] or validations["semantics"]["self_block_rows"]:
            blockers.append("membership_or_blocking_semantics_invalid")
        references = validations["message_references"]
        if references["unresolved_replies"] or references["missing_referenced_file_rows"]:
            blockers.append("message_dependency_reference_anomalies")
        if references["unresolved_forwards"]:
            warnings.append("unresolved_forward_references_preserved_verbatim")
        if references["unresolved_conversation_read_cursors"]:
            warnings.append("unresolved_conversation_read_cursors_preserved_verbatim")
        for code in blockers:
            issues.append({"severity": "error", "code": code, "message": "A PG-5 source integrity or relationship check failed; no records were changed."})
        for code in warnings:
            issues.append({"severity": "warning", "code": code, "message": "A historical reference anomaly was detected and will be preserved without rewriting."})
        return {
            "status": "blocked" if blockers else ("passed_with_warnings" if warnings else "passed"),
            "schema": {"status": "passed", "tables_checked": len(REQUIRED_SOURCE_COLUMNS), "missing_tables": [], "missing_columns": {}},
            "integrity": validations["integrity"],
            "foreign_keys": validations["foreign_keys"],
            "inventory": inventory,
            "validations": validations,
            "issues": issues,
        }
    finally:
        source.rollback()
        source.close()


def _target_app_privileges(connection: Any) -> dict[str, Any]:
    privileges: dict[str, Any] = {}
    missing: list[str] = []
    for table, required in RUNTIME_TABLE_PRIVILEGES.items():
        result = connection.execute(
            "SELECT " + ",".join(
                f"has_table_privilege('xaciona_app','xaciona.{table}','{privilege}') AS can_{privilege.lower()}"
                for privilege in required
            )
        ).fetchone()
        table_values = {privilege.lower(): bool(result[f"can_{privilege.lower()}"]) for privilege in required}
        privileges[table] = table_values
        for privilege, granted in table_values.items():
            if not granted:
                missing.append(f"{table}:{privilege.upper()}")
    sequence_result: dict[str, bool] = {}
    for sequence in RUNTIME_SEQUENCES:
        row = connection.execute(
            "SELECT has_sequence_privilege('xaciona_app', ?, 'USAGE') AS can_usage, "
            "has_sequence_privilege('xaciona_app', ?, 'SELECT') AS can_select",
            (f"xaciona.{sequence}", f"xaciona.{sequence}"),
        ).fetchone()
        sequence_result[sequence] = bool(row["can_usage"] and row["can_select"])
        if not sequence_result[sequence]:
            missing.append(f"sequence:{sequence}:USAGE+SELECT")
    role = connection.execute(
        "SELECT r.rolsuper, r.rolcreatedb, r.rolcreaterole, r.rolreplication, "
        "r.rolbypassrls, r.rolinherit, r.rolcanlogin, "
        "EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid) AS has_role_memberships "
        "FROM pg_catalog.pg_roles AS r WHERE r.rolname='xaciona_app'"
    ).fetchone()
    if role is None:
        raise PG5PreflightError("The xaciona_app PostgreSQL runtime role is missing.")
    restricted = bool(role["rolcanlogin"]) and not bool(role["has_role_memberships"]) and not any(
        bool(role[field]) for field in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit")
    )
    return {
        "role": "xaciona_app",
        "role_restricted": restricted,
        "status": "ready" if not missing else "grants_required_during_pg5_apply",
        "tables": privileges,
        "sequences": sequence_result,
        "missing_privileges": missing,
    }


def _digest_target(connection: Any, spec: TableSpec) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    for row in connection.execute(
        f"SELECT {spec.columns_sql} FROM xaciona.{spec.name} ORDER BY {spec.order_sql}"
    ):
        _hash_record(digest, tuple(row[column] for column in spec.columns))
        count += 1
    return count, digest.hexdigest()


def _digest_target_users(connection: Any) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    for row in connection.execute("SELECT " + ",".join(USER_COLUMNS) + " FROM xaciona.users ORDER BY id"):
        _hash_record(digest, tuple(row[column] for column in USER_COLUMNS))
        count += 1
    return count, digest.hexdigest()


def _inspect_target(settings: Any) -> dict[str, Any]:
    target_database = settings.postgres_database
    if not TARGET_DATABASE_RE.fullmatch(target_database):
        raise PG5PreflightError("PG-5 staging target must be named xaciona_pg42_<suffix>.")
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator":
        raise PG5PreflightError("PG-5 preflight requires the xaciona_migrator PostgreSQL identity.")
    if not settings.postgres_host or not settings.postgres_password:
        raise PG5PreflightError("PostgreSQL host and protected migrator credential must be configured.")

    backend = PostgreSQLBackend(settings)
    connection = None
    try:
        connection = backend.connect()
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL ROLE xaciona_owner")
        connection.execute("SET LOCAL search_path TO xaciona")
        identity = connection.execute(
            "SELECT current_database() AS database_name, session_user AS session_role, "
            "current_user AS effective_role, current_setting('transaction_read_only') AS read_only, "
            "has_schema_privilege('xaciona_app','xaciona','USAGE') AS app_schema_usage"
        ).fetchone()
        if identity is None or identity["database_name"] != target_database:
            raise PG5PreflightError("Connected PostgreSQL database does not match the configured isolated target.")
        if identity["session_role"] != "xaciona_migrator" or identity["effective_role"] != "xaciona_owner":
            raise PG5PreflightError("PostgreSQL role identity is not xaciona_migrator with SET ROLE xaciona_owner.")
        if str(identity["read_only"]).lower() != "on":
            raise PG5PreflightError("PostgreSQL inspection transaction is not read-only.")

        validation = validate_postgresql_schema(connection)
        if not validation.is_valid:
            raise PG5PreflightError("PostgreSQL application schema is incomplete; apply the approved PG-3 schema baseline first.")

        target_counts: dict[str, int] = {}
        for table in (*PG5_TABLES, "files"):
            target_counts[table] = int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])
        users_count, users_hash = _digest_target_users(connection)
        app_privileges = _target_app_privileges(connection)
        app_privileges["schema_usage"] = bool(identity["app_schema_usage"])
        if not app_privileges["schema_usage"]:
            app_privileges["missing_privileges"].append("schema:USAGE")
            app_privileges["status"] = "grants_required_during_pg5_apply"
        empty = all(value == 0 for value in target_counts.values())
        return {
            "status": "passed" if empty else "blocked",
            "database": target_database,
            "session_role": str(identity["session_role"]),
            "effective_role": str(identity["effective_role"]),
            "transaction_read_only": True,
            "schema_valid": True,
            "pg5_target_tables_empty": empty,
            "target_rows_before": target_counts,
            "users": {"rows": users_count, "sha256": users_hash},
            "application_schema_usage": bool(identity["app_schema_usage"]),
            "application_permissions": app_privileges,
        }
    except PG5PreflightError:
        raise
    except Exception as exc:
        raise PG5PreflightError(f"PostgreSQL PG-5 target inspection failed ({type(exc).__name__}).") from exc
    finally:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass
            connection.close()
        backend.close()


def _validate_pg4_reports(
    *, pg41_path: Path, pg42_path: Path, pg43_path: Path, pg46_path: Path,
    source_name: str, target_database: str,
) -> dict[str, Any]:
    pg41 = _validate_prerequisite_report(pg41_path, "PG-4.1", target_database, source_name)
    pg41_source = pg41.get("source") or {}
    if pg41_source.get("read_only") is not True or pg41_source.get("snapshot_started") is not True:
        raise PG5PreflightError("PG-4.1 prerequisite report did not certify a read-only SQLite snapshot.")
    pg41_target = pg41.get("postgresql_target") or {}
    if pg41_target.get("status") != "passed" or pg41_target.get("role") != "xaciona_app":
        raise PG5PreflightError("PG-4.1 prerequisite report did not pass PostgreSQL application-role checks.")

    pg42 = _validate_prerequisite_report(pg42_path, "PG-4.2", target_database, source_name, expected_mode="verify_only")
    if (pg42.get("source") or {}).get("read_only") is not True:
        raise PG5PreflightError("PG-4.2 verification did not certify the SQLite source as read-only.")
    if (pg42.get("target") or {}).get("session_role") != "xaciona_migrator":
        raise PG5PreflightError("PG-4.2 verification did not use the dedicated migration role.")
    if (pg42.get("reconciliation") or {}).get("users_match") is not True or pg42.get("writes_performed") is not False or pg42.get("sqlite_source_modified") is not False:
        raise PG5PreflightError("PG-4.2 user migration verification report is not reconciled or violates read-only invariants.")

    pg43 = _validate_prerequisite_report(pg43_path, "PG-4.3-4.6", target_database, source_name, expected_mode="verify_only")
    reconciliation = pg43.get("reconciliation") or {}
    subphases = pg43.get("subphases") or {}
    if (pg43.get("source") or {}).get("read_only") is not True:
        raise PG5PreflightError("PG-4.3–PG-4.6 verification did not certify a read-only SQLite source.")
    if (pg43.get("target") or {}).get("session_role") != "xaciona_migrator":
        raise PG5PreflightError("PG-4.3–PG-4.6 verification did not use the dedicated migration role.")
    if not all(reconciliation.get(key) is True for key in ("users_match", "bootstrap_marker_match", "all_account_state_tables_match")):
        raise PG5PreflightError("PG-4.3–PG-4.6 account-state verification report is not fully reconciled.")
    if not all((subphases.get(key) or {}).get("status") == "passed" for key in ("PG-4.3", "PG-4.4", "PG-4.5")):
        raise PG5PreflightError("PG-4.3, PG-4.4 and PG-4.5 must all be accepted before PG-5.")

    pg46 = _validate_prerequisite_report(pg46_path, "PG-4.6", target_database, source_name)
    if pg46.get("target", {}).get("application_role") != "xaciona_app":
        raise PG5PreflightError("PG-4.6 runtime acceptance must use xaciona_app.")
    pg46_checks = pg46.get("checks") or {}
    if not pg46_checks or not all(value is True for value in pg46_checks.values()):
        raise PG5PreflightError("PG-4.6 runtime report contains failed or missing acceptance checks.")
    pg46_probe = pg46.get("probe") or {}
    if (
        pg46_probe.get("temporary_sessions_remaining") != 0
        or pg46_probe.get("temporary_sessions_removed") != pg46_probe.get("temporary_sessions_created")
        or pg46_probe.get("raw_tokens_reported") is not False
    ):
        raise PG5PreflightError("PG-4.6 runtime probe fixtures were not safely cleaned up.")
    return {"PG-4.1": "passed", "PG-4.2": "passed", "PG-4.3-4.6": "passed", "PG-4.6-runtime": "passed"}


def run_pg5_preflight(
    *, sqlite_path: Path, pg41_report_path: Path, pg42_report_path: Path,
    pg43_report_path: Path, pg46_runtime_report_path: Path,
) -> dict[str, Any]:
    settings = load_database_settings()
    target_database = settings.postgres_database
    if not TARGET_DATABASE_RE.fullmatch(target_database):
        raise PG5PreflightError("PG-5 target must be an isolated xaciona_pg42_<suffix> database.")
    source_path = _safe_regular_file(sqlite_path, "SQLite source database")
    pg4_acceptance = _validate_pg4_reports(
        pg41_path=pg41_report_path, pg42_path=pg42_report_path,
        pg43_path=pg43_report_path, pg46_path=pg46_runtime_report_path,
        source_name=source_path.name, target_database=target_database,
    )
    source = _inspect_source(source_path)
    target = _inspect_target(settings)

    issues = list(source.get("issues") or [])
    if source.get("status") == "blocked":
        status = "blocked"
    elif target.get("status") != "passed":
        status = "blocked"
        issues.append({"severity": "error", "code": "pg5_target_not_empty", "message": "PG-5 target tables must be empty before the first import."})
    else:
        target_users = target.get("users") or {}
        source_users = ((source.get("inventory") or {}).get("integrity_digests") or {}).get("users") or {}
        if target_users.get("rows") != source_users.get("rows") or target_users.get("sha256") != source_users.get("sha256"):
            status = "blocked"
            issues.append({"severity": "error", "code": "pg4_users_not_reconciled", "message": "PG-4 users do not match the selected SQLite source; PG-5 cannot proceed."})
        else:
            app_permissions = target.get("application_permissions") or {}
            if source.get("status") == "passed_with_warnings" or app_permissions.get("status") != "ready":
                status = "ready_for_apply_with_warnings"
                if app_permissions.get("missing_privileges"):
                    issues.append({
                        "severity": "warning",
                        "code": "runtime_permissions_require_pg5_apply",
                        "message": "The application role is missing one or more PG-5 runtime grants; the implementation must grant only the enumerated table/sequence privileges before runtime acceptance.",
                    })
            else:
                status = "ready_for_apply"

    return {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "generated_at": _utc_now(),
        "status": status,
        "mode": "dry_run",
        "source": {"backend": "sqlite", "file_name": source_path.name, "read_only": True, "snapshot_started": True},
        "target": {"backend": "postgresql", "database": target_database, "session_role": "xaciona_migrator", "effective_role": "xaciona_owner"},
        "prerequisites": pg4_acceptance,
        "source_preflight": source,
        "postgresql_target": target,
        "issues": issues,
        "writes_performed": False,
        "sqlite_source_modified": False,
        "cutover_authorized": False,
        "redis": {"authoritative": False, "migration_uses_redis": False},
    }


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    path = path.expanduser().absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents a concurrent run from replacing prior evidence.
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise PG5PreflightError("The requested PG-5 report path already exists; choose a new report filename.") from exc
    except OSError as exc:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise PG5PreflightError("The sanitized PG-5 report could not be written.") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="XACIONA PG-5.1 read-only messaging/groups preflight")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--pg41-report", type=Path, required=True)
    parser.add_argument("--pg42-report", type=Path, required=True)
    parser.add_argument("--pg43-report", type=Path, required=True)
    parser.add_argument("--pg46-runtime-report", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_pg5_preflight(
            sqlite_path=args.sqlite_path,
            pg41_report_path=args.pg41_report,
            pg42_report_path=args.pg42_report,
            pg43_report_path=args.pg43_report,
            pg46_runtime_report_path=args.pg46_runtime_report,
        )
        _write_report(args.report, report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
        print(f"Report: {args.report}")
        print(f"PG-5.1 status: {report['status']}")
        return 0 if report["status"] in {"ready_for_apply", "ready_for_apply_with_warnings"} else 2
    except PG5PreflightError as exc:
        print(f"PG-5.1 preflight failed: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"PG-5.1 preflight failed safely ({type(exc).__name__}).", file=sys.stderr)
        return 2


__all__ = [
    "PG5PreflightError", "TABLE_SPECS", "REQUIRED_SOURCE_COLUMNS",
    "open_source_readonly", "run_pg5_preflight", "build_parser", "main",
]
