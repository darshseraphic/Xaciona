"""PG-5.2–PG-5.5 atomic messaging, groups and conversation data migration.

SQLite is an immutable read-only source.  The target is a disposable
xaciona_pg42_* PostgreSQL database.  All PG-5 application records and the
minimal metadata rows required by messages.file_id are imported in one target
transaction.  The module reuses PG-5.1's reviewed table specifications and
canonical digest encoding; it does not alter application routes or schema.
"""
from __future__ import annotations
from .exclusive_publication import publish_exclusive

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from app.database.backends.postgresql import PostgreSQLBackend
from app.database.config import load_database_settings
from app.database.backends.postgresql_schema import validate_postgresql_schema

from .pg5_preflight import (
    FILE_COLUMNS,
    PG5_TABLES,
    RUNTIME_SEQUENCES,
    RUNTIME_TABLE_PRIVILEGES,
    TABLE_SPECS,
    USER_COLUMNS,
    PG5PreflightError,
    _digest_source,
    _digest_source_files_dependency,
    _digest_target_users,
    _hash_record,
    _normalize_value,
    _safe_regular_file,
    open_source_readonly,
)

PHASE = "PG-5.2-5.6"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
MAX_REPORT_BYTES = 2_000_000
MAX_BATCH_ROWS = 200
MAX_BATCH_BYTES = 4 * 1024 * 1024


class MessagingMigrationError(RuntimeError):
    """Sanitized PG-5 migration/verification failure."""


@dataclass(frozen=True, slots=True)
class FileDependencySpec:
    name: str = "files_dependency"
    columns: tuple[str, ...] = FILE_COLUMNS
    order_by: tuple[str, ...] = ("id",)

    @property
    def columns_sql(self) -> str:
        return ",".join(self.columns)


FILE_SPEC = FileDependencySpec()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path, label: str) -> Mapping[str, Any]:
    safe = _safe_regular_file(path, label)
    if safe.stat().st_size > MAX_REPORT_BYTES:
        raise MessagingMigrationError(f"{label} exceeds the permitted size.")
    try:
        value = json.loads(safe.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MessagingMigrationError(f"{label} is not valid readable JSON.") from exc
    if not isinstance(value, dict):
        raise MessagingMigrationError(f"{label} must contain a JSON object.")
    return value


def _report_age(report: Mapping[str, Any], label: str, *, max_age_seconds: int = 24 * 60 * 60) -> None:
    try:
        generated = datetime.fromisoformat(str(report["generated_at"]).replace("Z", "+00:00"))
        if generated.tzinfo is None:
            raise ValueError("timezone missing")
        age = time.time() - generated.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise MessagingMigrationError(f"{label} timestamp is missing or invalid.") from exc
    if age < -300 or age > max_age_seconds:
        raise MessagingMigrationError(f"{label} must be no more than 24 hours old; rerun its verification.")


def _validate_preflight_report(
    path: Path, *, source_path: Path, target_database: str, require_fresh: bool = True,
) -> Mapping[str, Any]:
    report = _read_json(path, "PG-5.1 preflight report")
    if report.get("phase") != "PG-5.1" or report.get("status") not in {
        "ready_for_apply", "ready_for_apply_with_warnings"
    }:
        raise MessagingMigrationError("A ready PG-5.1 preflight report is required.")
    if report.get("mode") != "dry_run" or report.get("writes_performed") is not False:
        raise MessagingMigrationError("PG-5.1 prerequisite must be the read-only dry-run report.")
    if report.get("sqlite_source_modified") is not False or report.get("cutover_authorized") is not False:
        raise MessagingMigrationError("PG-5.1 report violates source-protection or no-cutover requirements.")
    source = report.get("source") or {}
    target = report.get("target") or {}
    source_preflight = report.get("source_preflight") or {}
    target_preflight = report.get("postgresql_target") or {}
    if (
        source.get("backend") != "sqlite"
        or source.get("file_name") != source_path.name
        or source.get("read_only") is not True
        or source.get("snapshot_started") is not True
    ):
        raise MessagingMigrationError("PG-5.1 report does not identify the selected read-only SQLite source.")
    if (
        target.get("backend") != "postgresql"
        or target.get("database") != target_database
        or target.get("session_role") != "xaciona_migrator"
        or target.get("effective_role") != "xaciona_owner"
    ):
        raise MessagingMigrationError("PG-5.1 report refers to a different PostgreSQL staging target or role.")
    if (
        target_preflight.get("status") != "passed"
        or target_preflight.get("database") != target_database
        or target_preflight.get("session_role") != "xaciona_migrator"
        or target_preflight.get("effective_role") != "xaciona_owner"
        or target_preflight.get("transaction_read_only") is not True
        or target_preflight.get("schema_valid") is not True
        or target_preflight.get("pg5_target_tables_empty") is not True
    ):
        raise MessagingMigrationError("PG-5.1 did not certify an empty, valid PostgreSQL staging target.")
    if source_preflight.get("status") not in {"passed", "passed_with_warnings"}:
        raise MessagingMigrationError("PG-5.1 source integrity checks are not accepted.")
    if report.get("prerequisites") != {
        "PG-4.1": "passed", "PG-4.2": "passed", "PG-4.3-4.6": "passed", "PG-4.6-runtime": "passed"
    }:
        raise MessagingMigrationError("PG-5.1 prerequisite acceptance does not match the completed PG-4 baseline.")
    issues = report.get("issues") or []
    allowed_warnings = {
        "runtime_permissions_require_pg5_apply",
        "unresolved_forward_references_preserved_verbatim",
        "unresolved_conversation_read_cursors_preserved_verbatim",
    }
    for issue in issues:
        if not isinstance(issue, dict) or issue.get("severity") == "error":
            raise MessagingMigrationError("PG-5.1 contains an unresolved error; no PG-5 data may be imported.")
        if issue.get("severity") == "warning" and issue.get("code") not in allowed_warnings:
            raise MessagingMigrationError("PG-5.1 contains a warning not covered by the approved PG-5 preservation rules.")
    validations = source_preflight.get("validations") or {}
    if (validations.get("integrity") or {}).get("status") != "passed":
        raise MessagingMigrationError("PG-5.1 SQLite integrity check did not pass.")
    if (validations.get("foreign_keys") or {}).get("status") != "passed":
        raise MessagingMigrationError("PG-5.1 SQLite foreign-key check did not pass.")
    refs = validations.get("message_references") or {}
    if refs.get("unresolved_replies") or refs.get("missing_referenced_file_rows"):
        raise MessagingMigrationError("PG-5.1 contains unresolved reply or file-metadata dependencies.")
    semantics = validations.get("semantics") or {}
    if semantics.get("invalid_member_roles") or semantics.get("self_block_rows"):
        raise MessagingMigrationError("PG-5.1 contains invalid membership or blocking semantics.")
    inventory = source_preflight.get("inventory") or {}
    digests = inventory.get("integrity_digests") or {}
    required_digests = {*PG5_TABLES, "files_dependency", "users"}
    if not required_digests.issubset(digests):
        raise MessagingMigrationError("PG-5.1 report is missing one or more source integrity digests.")
    for key in required_digests:
        item = digests.get(key) or {}
        if not isinstance(item.get("rows"), int) or item["rows"] < 0:
            raise MessagingMigrationError("PG-5.1 report contains an invalid row count.")
        if not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise MessagingMigrationError("PG-5.1 report contains an invalid source digest.")
    if require_fresh:
        _report_age(report, "PG-5.1 report")
    return report


def _source_file_rows(source: sqlite3.Connection) -> Iterable[tuple[Any, ...]]:
    query = (
        "SELECT " + ",".join(f"f.{column}" for column in FILE_COLUMNS)
        + " FROM files f WHERE EXISTS (SELECT 1 FROM messages m WHERE m.file_id=f.id) ORDER BY f.id"
    )
    for row in source.execute(query):
        yield tuple(_normalize_value(row[column]) for column in FILE_COLUMNS)


def _current_source_digests(source: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for spec in TABLE_SPECS:
        rows, digest = _digest_source(source, spec)
        result[spec.name] = {"rows": rows, "sha256": digest}
    rows, digest = _digest_source_files_dependency(source)
    result["files_dependency"] = {"rows": rows, "sha256": digest}
    from .pg5_preflight import TableSpec
    user_spec = TableSpec("users", USER_COLUMNS, ("id",))
    rows, digest = _digest_source(source, user_spec)
    result["users"] = {"rows": rows, "sha256": digest}
    return result


def _assert_source_matches_preflight(
    current: Mapping[str, Mapping[str, Any]], preflight: Mapping[str, Any],
) -> None:
    expected = ((preflight.get("source_preflight") or {}).get("inventory") or {}).get("integrity_digests") or {}
    for name, actual in current.items():
        previous = expected.get(name) or {}
        if int(previous.get("rows", -1)) != int(actual["rows"]) or previous.get("sha256") != actual["sha256"]:
            raise MessagingMigrationError(
                "SQLite PG-5 source data changed after preflight; rerun PG-5.1 and review a new report before applying."
            )


def _target_identity(connection: Any, target_database: str, *, read_only: bool) -> None:
    row = connection.execute(
        "SELECT current_database() AS database_name, session_user AS session_role, "
        "current_user AS effective_role, current_setting('transaction_read_only') AS read_only"
    ).fetchone()
    if (
        row is None
        or row["database_name"] != target_database
        or row["session_role"] != "xaciona_migrator"
        or row["effective_role"] != "xaciona_owner"
        or str(row["read_only"]).lower() != ("on" if read_only else "off")
    ):
        raise MessagingMigrationError("PostgreSQL connection identity or transaction mode does not match the PG-5 contract.")


def _target_count(connection: Any, table: str) -> int:
    if table not in {*PG5_TABLES, "files"}:
        raise MessagingMigrationError("Internal target table allowlist validation failed.")
    return int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])


def _target_table_digest(connection: Any, spec: Any) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    for row in connection.execute(
        f"SELECT {spec.columns_sql} FROM xaciona.{spec.name} ORDER BY {spec.order_sql}"
    ):
        _hash_record(digest, tuple(row[column] for column in spec.columns))
        count += 1
    return count, digest.hexdigest()


def _target_files_dependency_digest(connection: Any) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    columns = ",".join(f"f.{column}" for column in FILE_COLUMNS)
    query = (
        f"SELECT {columns} FROM xaciona.files f WHERE EXISTS "
        "(SELECT 1 FROM xaciona.messages m WHERE m.file_id=f.id) ORDER BY f.id"
    )
    for row in connection.execute(query):
        _hash_record(digest, tuple(row[column] for column in FILE_COLUMNS))
        count += 1
    return count, digest.hexdigest()


def _target_app_is_restricted(connection: Any) -> bool:
    row = connection.execute(
        "SELECT r.rolcanlogin,r.rolsuper,r.rolcreatedb,r.rolcreaterole,r.rolreplication,"
        "r.rolbypassrls,r.rolinherit,"
        "EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid) AS has_memberships "
        "FROM pg_catalog.pg_roles r WHERE r.rolname='xaciona_app'"
    ).fetchone()
    if row is None:
        return False
    return bool(row["rolcanlogin"]) and not bool(row["has_memberships"]) and not any(
        bool(row[name]) for name in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "rolinherit")
    )


def _assert_pg5_target_empty(connection: Any) -> None:
    nonempty = [table for table in (*PG5_TABLES, "files") if _target_count(connection, table) != 0]
    if nonempty:
        raise MessagingMigrationError(
            "PG-5 target tables are not empty. The data may already be committed; use -VerifyOnly with the original apply report."
        )


def _insert_rows(
    source: sqlite3.Connection,
    target: Any,
    *,
    table: str,
    columns: Sequence[str],
    order_by: Sequence[str],
    null_reply_reference: bool = False,
) -> tuple[int, str]:
    if table not in {*PG5_TABLES, "files"}:
        raise MessagingMigrationError("Internal source table allowlist validation failed.")
    columns_sql = ",".join(columns)
    order_sql = ",".join(order_by)
    digest = hashlib.sha256()
    count = 0
    batch: list[tuple[Any, ...]] = []
    batch_bytes = 0
    query = f"SELECT {columns_sql} FROM {table} ORDER BY {order_sql}"
    if table == "files":
        query = (
            "SELECT " + ",".join(f"f.{column}" for column in columns)
            + " FROM files f WHERE EXISTS (SELECT 1 FROM messages m WHERE m.file_id=f.id) ORDER BY f.id"
        )
    insert_sql = (
        f"INSERT INTO xaciona.{table} ({columns_sql}) VALUES ("
        + ",".join("?" for _ in columns) + ")"
    )
    for row in source.execute(query):
        record = tuple(_normalize_value(row[column]) for column in columns)
        _hash_record(digest, record)
        count += 1
        if null_reply_reference and table == "messages":
            mutable = list(record)
            mutable[columns.index("reply_to_id")] = None
            record = tuple(mutable)
        batch.append(record)
        for value in record:
            if isinstance(value, bytes):
                batch_bytes += len(value)
            elif isinstance(value, str):
                batch_bytes += len(value.encode("utf-8", "strict"))
            elif value is not None:
                batch_bytes += 16
        if len(batch) >= MAX_BATCH_ROWS or batch_bytes >= MAX_BATCH_BYTES:
            target.executemany(insert_sql, batch)
            batch.clear()
            batch_bytes = 0
    if batch:
        target.executemany(insert_sql, batch)
    return count, digest.hexdigest()


def _restore_reply_links(source: sqlite3.Connection, target: Any) -> int:
    restored = 0
    for row in source.execute("SELECT id,reply_to_id FROM messages WHERE reply_to_id IS NOT NULL ORDER BY id"):
        cursor = target.execute(
            "UPDATE xaciona.messages SET reply_to_id=? WHERE id=?",
            (int(row["reply_to_id"]), int(row["id"])),
        )
        if int(cursor.rowcount) != 1:
            raise MessagingMigrationError("A message reply reference could not be restored; PG-5 transaction must roll back.")
        restored += 1
    return restored


def _grant_runtime_privileges(connection: Any) -> dict[str, Any]:
    # Table-specific grants are explicit, not GRANT ALL. These are the exact
    # CRUD privileges PG-5.1 inventoried as needed by the existing XACIONA
    # messaging routes and the referenced files metadata lookups.
    tables = (*PG5_TABLES, "files")
    for table in tables:
        privileges = RUNTIME_TABLE_PRIVILEGES[table]
        privilege_sql = ",".join(privileges)
        connection.execute(f"GRANT {privilege_sql} ON TABLE xaciona.{table} TO xaciona_app")
    sequences = ("groups_id_seq", "messages_id_seq", "group_member_events_id_seq")
    connection.execute(
        "GRANT USAGE, SELECT ON SEQUENCE "
        + ",".join(f"xaciona.{name}" for name in sequences)
        + " TO xaciona_app"
    )
    connection.execute("GRANT USAGE ON SCHEMA xaciona TO xaciona_app")
    # Assert all required privileges through the same PostgreSQL catalog
    # functions used by PG-5.1. The role remains attribute- and membership-restricted.
    missing: list[str] = []
    for table, privileges in RUNTIME_TABLE_PRIVILEGES.items():
        row = connection.execute(
            "SELECT " + ",".join(
                f"has_table_privilege('xaciona_app','xaciona.{table}','{privilege}') AS p_{privilege.lower()}"
                for privilege in privileges
            )
        ).fetchone()
        for privilege in privileges:
            if not bool(row[f"p_{privilege.lower()}"]):
                missing.append(f"{table}:{privilege}")
    for sequence in sequences:
        row = connection.execute(
            "SELECT has_sequence_privilege('xaciona_app', ?, 'USAGE') AS can_usage, "
            "has_sequence_privilege('xaciona_app', ?, 'SELECT') AS can_select",
            (f"xaciona.{sequence}", f"xaciona.{sequence}"),
        ).fetchone()
        if not bool(row["can_usage"]) or not bool(row["can_select"]):
            missing.append(f"sequence:{sequence}")
    if not bool(connection.execute("SELECT has_schema_privilege('xaciona_app','xaciona','USAGE')").fetchone()[0]):
        missing.append("schema:USAGE")
    safety = connection.execute(
        "SELECT "
        "has_database_privilege('xaciona_app',current_database(),'CREATE') AS database_create, "
        "has_database_privilege('xaciona_app',current_database(),'TEMP') AS database_temp, "
        "has_schema_privilege('xaciona_app','xaciona','CREATE') AS schema_create, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','SELECT') AS ledger_select, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','INSERT') AS ledger_insert, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','UPDATE') AS ledger_update, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','DELETE') AS ledger_delete"
    ).fetchone()
    for key in ("database_create", "database_temp", "schema_create", "ledger_select", "ledger_insert", "ledger_update", "ledger_delete"):
        if bool(safety[key]):
            missing.append(f"forbidden:{key}")
    if missing:
        raise MessagingMigrationError("Required PG-5 privileges or forbidden-privilege checks did not satisfy the least-privilege contract.")
    if not _target_app_is_restricted(connection):
        raise MessagingMigrationError("xaciona_app role no longer satisfies the restricted runtime-role contract.")
    return {
        "tables": list(tables),
        "sequences": list(sequences),
        "explicit_privileges": ["SELECT", "INSERT", "UPDATE", "DELETE"],
        "forbidden_privileges_absent": True,
        "migration_ledger_access": False,
    }


def _reset_sequence(connection: Any, table: str) -> bool:
    if table not in {"groups", "messages", "group_member_events"}:
        raise MessagingMigrationError("Internal sequence table allowlist validation failed.")
    sequence = {"groups": "groups_id_seq", "messages": "messages_id_seq", "group_member_events": "group_member_events_id_seq"}[table]
    maximum = int(connection.execute(f"SELECT COALESCE(MAX(id),0) FROM xaciona.{table}").fetchone()[0])
    # ALTER TABLE ... RESTART is transactional for identity sequences, unlike
    # setval(). That keeps sequence changes inside the single PG-5 transaction
    # if a later reconciliation or COMMIT prerequisite fails.
    next_value = max(1, maximum + 1)
    connection.execute(f"ALTER TABLE xaciona.{table} ALTER COLUMN id RESTART WITH {next_value}")
    row = connection.execute(f"SELECT last_value,is_called FROM xaciona.{sequence}").fetchone()
    return int(row["last_value"]) >= next_value and not bool(row["is_called"])


def _sequence_is_safe(connection: Any, table: str) -> bool:
    sequence = {"groups": "groups_id_seq", "messages": "messages_id_seq", "group_member_events": "group_member_events_id_seq"}[table]
    maximum = int(connection.execute(f"SELECT COALESCE(MAX(id),0) FROM xaciona.{table}").fetchone()[0])
    row = connection.execute(f"SELECT last_value,is_called FROM xaciona.{sequence}").fetchone()
    if maximum == 0:
        return not bool(row["is_called"]) or int(row["last_value"]) >= 1
    return int(row["last_value"]) >= maximum and (int(row["last_value"]) > maximum or bool(row["is_called"]))


def _table_target_digests(connection: Any) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for spec in TABLE_SPECS:
        rows, digest = _target_table_digest(connection, spec)
        results[spec.name] = {"rows": rows, "sha256": digest}
    rows, digest = _target_files_dependency_digest(connection)
    results["files_dependency"] = {"rows": rows, "sha256": digest}
    return results


def _read_apply_reference(path: Path, *, source_path: Path, target_database: str) -> Mapping[str, Any]:
    report = _read_json(path, "PG-5 apply report")
    if report.get("phase") != PHASE or report.get("mode") != "apply" or report.get("status") != "passed":
        raise MessagingMigrationError("Verify-only requires the original successful PG-5 apply report.")
    if report.get("writes_performed") is not True or report.get("sqlite_source_modified") is not False or report.get("cutover_authorized") is not False:
        raise MessagingMigrationError("The PG-5 apply report does not satisfy the source-protection/no-cutover contract.")
    source = report.get("source") or {}
    target = report.get("target") or {}
    if source.get("backend") != "sqlite" or source.get("file_name") != source_path.name:
        raise MessagingMigrationError("The PG-5 apply report refers to a different SQLite source.")
    if target.get("backend") != "postgresql" or target.get("database") != target_database or target.get("session_role") != "xaciona_migrator":
        raise MessagingMigrationError("The PG-5 apply report refers to a different PostgreSQL target or role.")
    reference = report.get("integrity_reference") or {}
    tables = reference.get("tables") or {}
    required = {*PG5_TABLES, "files_dependency", "users"}
    if not required.issubset(tables):
        raise MessagingMigrationError("The PG-5 apply report is missing the integrity reference needed for verification.")
    for name in required:
        item = tables.get(name) or {}
        if not isinstance(item.get("rows"), int) or item["rows"] < 0 or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))):
            raise MessagingMigrationError("The PG-5 apply report contains an invalid integrity reference.")
    return report


def _compare_current_source(current: Mapping[str, Mapping[str, Any]], expected: Mapping[str, Any]) -> None:
    for name, actual in current.items():
        prior = expected.get(name) or {}
        if int(prior.get("rows", -1)) != int(actual["rows"]) or prior.get("sha256") != actual["sha256"]:
            raise MessagingMigrationError("SQLite PG-5 source changed after the original apply snapshot; source and target cannot be reconciled safely.")


def _verify_target_against_reference(connection: Any, expected: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    target_digests = _table_target_digests(connection)
    checks: dict[str, Any] = {}
    all_match = True
    for name, actual in target_digests.items():
        prior = expected.get(name) or {}
        matches = int(prior.get("rows", -1)) == int(actual["rows"]) and prior.get("sha256") == actual["sha256"]
        checks[name] = {**actual, "matches_source_snapshot": matches}
        all_match = all_match and matches
    for table in ("groups", "messages", "group_member_events"):
        checks[f"sequence_{table}"] = {"safe": _sequence_is_safe(connection, table)}
        all_match = all_match and checks[f"sequence_{table}"]["safe"]
    return checks, all_match


def _assert_users_match(connection: Any, expected: Mapping[str, Any]) -> None:
    rows, digest = _digest_target_users(connection)
    prior = expected.get("users") or {}
    if int(prior.get("rows", -1)) != rows or prior.get("sha256") != digest:
        raise MessagingMigrationError("PG-4 users no longer match the accepted PG-5.1 source snapshot.")


def _report_base(mode: str, source_path: Path, target_database: str) -> dict[str, Any]:
    return {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "generated_at": _utc_now(),
        "status": "blocked",
        "mode": mode,
        "source": {"backend": "sqlite", "file_name": source_path.name, "read_only": True},
        "target": {"backend": "postgresql", "database": target_database, "session_role": "xaciona_migrator"},
        "subphases": {
            "PG-5.2": {"status": "pending", "tables": ["groups", "members", "conversation_user_state", "group_member_events", "blocked_users"]},
            "PG-5.3": {"status": "pending", "tables": ["messages", "reply_to_id", "forwarded_from_id", "files_dependency"]},
            "PG-5.4": {"status": "pending", "tables": ["message_reactions", "message_stars", "message_reports", "message_user_deletions", "message_user_hidden"]},
            "PG-5.5": {"status": "pending", "acceptance": "atomic reconciliation, foreign keys, identities and sequences"},
            "PG-5.6": {"status": "pending", "acceptance": "real HTTP and WebSocket application runtime"},
        },
        "tables": {},
        "reconciliation": {"all_pg5_tables_match": False, "files_dependency_match": False, "users_match": False, "sequences_safe": False},
        "runtime_acceptance": {},
        "integrity_reference": None,
        "preflight_reference": None,
        "writes_performed": False,
        "sqlite_source_modified": False,
        "cutover_authorized": False,
        "redis": {"authoritative": False, "migration_uses_redis": False},
        "issues": [],
    }


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise MessagingMigrationError("The PG-5 report destination already exists; choose a new filename.")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise MessagingMigrationError("A partial PG-5 report already exists; inspect it before retrying.")
    payload = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    created = False
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        created = publish_exclusive(temporary, destination)
    except FileExistsError as exc:
        raise MessagingMigrationError("The PG-5 report destination was created concurrently; no report was overwritten.") from exc
    except OSError as exc:
        raise MessagingMigrationError("The sanitized PG-5 report could not be written securely.") from exc
    finally:
        try:
            if created:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass


def run_pg5_migration(
    *, sqlite_path: Path, preflight_report_path: Path, report_path: Path,
    apply: bool = False, verify_only: bool = False, state_migration_report_path: Path | None = None,
) -> dict[str, Any]:
    if apply and verify_only:
        raise MessagingMigrationError("Choose either --apply or --verify-only, not both.")
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator" or not settings.postgres_password:
        raise MessagingMigrationError("PG-5 requires the protected xaciona_migrator PostgreSQL identity.")
    target_database = settings.postgres_database
    if not TARGET_DATABASE_RE.fullmatch(target_database):
        raise MessagingMigrationError("PG-5 target must be an isolated xaciona_pg42_<suffix> database.")
    source_path = _safe_regular_file(sqlite_path, "SQLite source database")
    preflight = _validate_preflight_report(
        preflight_report_path, source_path=source_path, target_database=target_database,
        require_fresh=not verify_only,
    )
    state_report = None
    state_reference: Mapping[str, Any] | None = None
    if verify_only:
        if state_migration_report_path is None:
            raise MessagingMigrationError("Verify-only requires --state-migration-report pointing to the original successful PG-5 apply report.")
        state_report = _read_apply_reference(state_migration_report_path, source_path=source_path, target_database=target_database)
        state_reference = (state_report.get("integrity_reference") or {}).get("tables") or {}

    source = open_source_readonly(source_path)
    backend = PostgreSQLBackend(settings)
    connection = None
    committed = False
    report = _report_base("verify_only" if verify_only else ("apply" if apply else "dry_run"), source_path, target_database)
    try:
        if int(source.execute("PRAGMA query_only").fetchone()[0]) != 1:
            raise MessagingMigrationError("SQLite read-only enforcement could not be confirmed.")
        source_validation = source.execute("PRAGMA integrity_check").fetchall()
        if len(source_validation) != 1 or str(source_validation[0][0]).lower() != "ok":
            raise MessagingMigrationError("The current SQLite source no longer passes integrity_check.")
        fk_rows = source.execute("PRAGMA foreign_key_check").fetchall()
        if fk_rows:
            raise MessagingMigrationError("The current SQLite source contains foreign-key violations.")
        current_digests = _current_source_digests(source)
        _assert_source_matches_preflight(current_digests, preflight)
        if state_reference is not None:
            _compare_current_source(current_digests, state_reference)
        report["preflight_reference"] = {
            "phase": "PG-5.1",
            "generated_at": preflight.get("generated_at"),
            "report_file_name": Path(preflight_report_path).name,
        }
        report["integrity_reference"] = {
            "reference_version": 1,
            "source_file_name": source_path.name,
            "snapshot_cutoff_epoch": int(time.time()),
            "tables": current_digests,
        }
        report["source"]["snapshot_started"] = True

        connection = backend.connect()
        connection.execute("BEGIN")
        if not apply:
            connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL ROLE xaciona_owner")
        connection.execute("SET LOCAL search_path TO xaciona")
        connection.execute("SET LOCAL lock_timeout TO '5s'")
        connection.execute("SET LOCAL statement_timeout TO '15min'")
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_database()), 42050)")
        _target_identity(connection, target_database, read_only=not apply)
        schema_validation = validate_postgresql_schema(connection)
        if not schema_validation.is_valid:
            raise MessagingMigrationError("The current PostgreSQL staging schema no longer passes the PG-3.3 schema contract.")
        _assert_users_match(connection, current_digests)
        if not _target_app_is_restricted(connection):
            raise MessagingMigrationError("xaciona_app does not satisfy the restricted runtime-role contract.")

        if not verify_only:
            _assert_pg5_target_empty(connection)
            if not apply:
                report["tables"] = {
                    name: {"source_rows": int(value["rows"]), "source_sha256": value["sha256"], "target_rows_before": 0, "target_rows_after": 0}
                    for name, value in current_digests.items()
                }
                report["subphases"] = {
                    "PG-5.2": {**report["subphases"]["PG-5.2"], "status": "ready_for_apply"},
                    "PG-5.3": {**report["subphases"]["PG-5.3"], "status": "ready_for_apply"},
                    "PG-5.4": {**report["subphases"]["PG-5.4"], "status": "ready_for_apply"},
                    "PG-5.5": {**report["subphases"]["PG-5.5"], "status": "ready_for_apply"},
                    "PG-5.6": {**report["subphases"]["PG-5.6"], "status": "ready_for_acceptance"},
                }
                report["reconciliation"] = {"all_pg5_tables_match": False, "files_dependency_match": False, "users_match": True, "sequences_safe": False}
                report["target_rows_before"] = {table: 0 for table in (*PG5_TABLES, "files")}
                report["status"] = "ready_for_apply"
                connection.rollback()
            else:
                # One transaction covers every PG-5 table, the referenced file
                # metadata dependency, application-role grants and sequences.
                before = {table: _target_count(connection, table) for table in (*PG5_TABLES, "files")}
                report["target_rows_before"] = before
                if any(before.values()):
                    raise MessagingMigrationError("PG-5 target rows appeared after preflight; refusing to overwrite or merge them.")

                specs_by_name = {spec.name: spec for spec in TABLE_SPECS}
                # Parent entities and conversation state first.
                for table in ("groups", "members", "conversation_user_state", "group_member_events", "blocked_users"):
                    spec = specs_by_name[table]
                    rows, digest = _insert_rows(source, connection, table=spec.name, columns=spec.columns, order_by=spec.order_by)
                    expected = current_digests[spec.name]
                    if rows != expected["rows"] or digest != expected["sha256"]:
                        raise MessagingMigrationError(f"Source snapshot changed while importing {spec.name}; the transaction will roll back.")

                # Only file metadata referenced by messages is copied at PG-5.
                rows, digest = _insert_rows(source, connection, table="files", columns=FILE_COLUMNS, order_by=("id",))
                expected = current_digests["files_dependency"]
                if rows != expected["rows"] or digest != expected["sha256"]:
                    raise MessagingMigrationError("Referenced file metadata changed while importing; the transaction will roll back.")

                # Base messages are inserted with reply_to_id NULL, then their
                # self-references are restored after every message ID exists.
                messages_spec = specs_by_name["messages"]
                rows, digest = _insert_rows(
                    source, connection, table="messages", columns=messages_spec.columns,
                    order_by=messages_spec.order_by, null_reply_reference=True,
                )
                expected = current_digests["messages"]
                if rows != expected["rows"] or digest != expected["sha256"]:
                    raise MessagingMigrationError("Message source changed while importing; the transaction will roll back.")
                restored_replies = _restore_reply_links(source, connection)
                report["reply_references_restored"] = restored_replies

                # Message-dependent per-user interaction and moderation state.
                for table in ("message_reactions", "message_stars", "message_reports", "message_user_deletions", "message_user_hidden"):
                    spec = specs_by_name[table]
                    rows, digest = _insert_rows(source, connection, table=spec.name, columns=spec.columns, order_by=spec.order_by)
                    expected = current_digests[spec.name]
                    if rows != expected["rows"] or digest != expected["sha256"]:
                        raise MessagingMigrationError(f"Source snapshot changed while importing {spec.name}; the transaction will roll back.")

                # Verify all table digests and the referenced files subset before commit.
                target_digests = _table_target_digests(connection)
                table_results: dict[str, Any] = {}
                all_tables_match = True
                for name, actual in target_digests.items():
                    expected = current_digests[name]
                    matches = int(actual["rows"]) == int(expected["rows"]) and actual["sha256"] == expected["sha256"]
                    table_results[name] = {
                        "source_rows": int(expected["rows"]),
                        "target_rows_after": int(actual["rows"]),
                        "source_sha256": expected["sha256"],
                        "target_sha256": actual["sha256"],
                        "records_match": matches,
                    }
                    all_tables_match = all_tables_match and matches
                if not all_tables_match:
                    raise MessagingMigrationError("PG-5 table reconciliation failed before commit; the transaction will roll back.")

                sequence_results = {table: _reset_sequence(connection, table) for table in ("groups", "messages", "group_member_events")}
                if not all(sequence_results.values()):
                    raise MessagingMigrationError("One or more PG-5 identity sequences could not be reset safely; the transaction will roll back.")
                runtime_grants = _grant_runtime_privileges(connection)
                # FK/relationship anti-joins are repeated inside the write transaction.
                fk_checks = {
                    "groups_creators": int(connection.execute("SELECT COUNT(*) FROM xaciona.groups g LEFT JOIN xaciona.users u ON u.id=g.created_by WHERE g.created_by IS NOT NULL AND u.id IS NULL").fetchone()[0]),
                    "members_groups": int(connection.execute("SELECT COUNT(*) FROM xaciona.members m LEFT JOIN xaciona.groups g ON g.id=m.group_id WHERE g.id IS NULL").fetchone()[0]),
                    "members_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.members m LEFT JOIN xaciona.users u ON u.id=m.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "conversation_state_groups": int(connection.execute("SELECT COUNT(*) FROM xaciona.conversation_user_state s LEFT JOIN xaciona.groups g ON g.id=s.group_id WHERE g.id IS NULL").fetchone()[0]),
                    "conversation_state_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.conversation_user_state s LEFT JOIN xaciona.users u ON u.id=s.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "group_events_groups": int(connection.execute("SELECT COUNT(*) FROM xaciona.group_member_events e LEFT JOIN xaciona.groups g ON g.id=e.group_id WHERE g.id IS NULL").fetchone()[0]),
                    "group_events_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.group_member_events e LEFT JOIN xaciona.users u ON u.id=e.user_id WHERE e.user_id IS NOT NULL AND u.id IS NULL").fetchone()[0]),
                    "group_events_actors": int(connection.execute("SELECT COUNT(*) FROM xaciona.group_member_events e LEFT JOIN xaciona.users u ON u.id=e.actor_user_id WHERE e.actor_user_id IS NOT NULL AND u.id IS NULL").fetchone()[0]),
                    "blocked_blockers": int(connection.execute("SELECT COUNT(*) FROM xaciona.blocked_users b LEFT JOIN xaciona.users u ON u.id=b.blocker_id WHERE u.id IS NULL").fetchone()[0]),
                    "blocked_targets": int(connection.execute("SELECT COUNT(*) FROM xaciona.blocked_users b LEFT JOIN xaciona.users u ON u.id=b.blocked_id WHERE u.id IS NULL").fetchone()[0]),
                    "messages_groups": int(connection.execute("SELECT COUNT(*) FROM xaciona.messages m LEFT JOIN xaciona.groups g ON g.id=m.group_id WHERE g.id IS NULL").fetchone()[0]),
                    "messages_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.messages m LEFT JOIN xaciona.users u ON u.id=m.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "messages_files": int(connection.execute("SELECT COUNT(*) FROM xaciona.messages m LEFT JOIN xaciona.files f ON f.id=m.file_id WHERE m.file_id IS NOT NULL AND f.id IS NULL").fetchone()[0]),
                    "messages_replies": int(connection.execute("SELECT COUNT(*) FROM xaciona.messages m LEFT JOIN xaciona.messages p ON p.id=m.reply_to_id WHERE m.reply_to_id IS NOT NULL AND p.id IS NULL").fetchone()[0]),
                    "reactions_messages": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_reactions r LEFT JOIN xaciona.messages m ON m.id=r.message_id WHERE m.id IS NULL").fetchone()[0]),
                    "reactions_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_reactions r LEFT JOIN xaciona.users u ON u.id=r.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "stars_messages": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_stars r LEFT JOIN xaciona.messages m ON m.id=r.message_id WHERE m.id IS NULL").fetchone()[0]),
                    "stars_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_stars r LEFT JOIN xaciona.users u ON u.id=r.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "reports_messages": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_reports r LEFT JOIN xaciona.messages m ON m.id=r.message_id WHERE m.id IS NULL").fetchone()[0]),
                    "reports_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_reports r LEFT JOIN xaciona.users u ON u.id=r.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "deletions_messages": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_user_deletions r LEFT JOIN xaciona.messages m ON m.id=r.message_id WHERE m.id IS NULL").fetchone()[0]),
                    "deletions_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_user_deletions r LEFT JOIN xaciona.users u ON u.id=r.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "hidden_messages": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_user_hidden r LEFT JOIN xaciona.messages m ON m.id=r.message_id WHERE m.id IS NULL").fetchone()[0]),
                    "hidden_users": int(connection.execute("SELECT COUNT(*) FROM xaciona.message_user_hidden r LEFT JOIN xaciona.users u ON u.id=r.user_id WHERE u.id IS NULL").fetchone()[0]),
                    "direct_message_anomalies": int(connection.execute(
                        "SELECT COUNT(*) FROM xaciona.groups g WHERE g.kind='dm' AND ("
                        "g.name <> 'dm:' || (SELECT MIN(m.user_id) FROM xaciona.members m WHERE m.group_id=g.id) || ':' || "
                        "(SELECT MAX(m.user_id) FROM xaciona.members m WHERE m.group_id=g.id) OR "
                        "(SELECT COUNT(*) FROM xaciona.members m WHERE m.group_id=g.id) <> 2)"
                    ).fetchone()[0]),
                }
                if any(fk_checks.values()):
                    raise MessagingMigrationError("PG-5 relationship reconciliation found orphaned references; the transaction will roll back.")
                connection.commit()
                committed = True
                report["tables"] = table_results
                report["sequences"] = sequence_results
                report["runtime_privileges"] = runtime_grants
                report["foreign_key_checks"] = fk_checks
                report["reconciliation"] = {"all_pg5_tables_match": True, "files_dependency_match": True, "users_match": True, "sequences_safe": True}
                report["target_rows_before"] = before
                report["writes_performed"] = True
                report["status"] = "passed"
                for key in ("PG-5.2", "PG-5.3", "PG-5.4", "PG-5.5"):
                    report["subphases"][key]["status"] = "passed"
                report["subphases"]["PG-5.6"]["status"] = "ready_for_acceptance"
        else:
            assert state_reference is not None
            target_results, all_match = _verify_target_against_reference(connection, state_reference)
            users_match = True
            _assert_users_match(connection, state_reference)
            files_match = bool(target_results.get("files_dependency", {}).get("matches_source_snapshot"))
            table_checks = [target_results[name]["matches_source_snapshot"] for name in PG5_TABLES]
            sequences_safe = all(target_results[f"sequence_{table}"]["safe"] for table in ("groups", "messages", "group_member_events"))
            report["tables"] = target_results
            report["reconciliation"] = {
                "all_pg5_tables_match": bool(all(table_checks)),
                "files_dependency_match": files_match,
                "users_match": users_match,
                "sequences_safe": sequences_safe,
            }
            report["target_rows_before"] = {table: _target_count(connection, table) for table in (*PG5_TABLES, "files")}
            if not all_match:
                raise MessagingMigrationError("PG-5 verify-only reconciliation failed; inspect the per-table digest results.")
            report["status"] = "passed"
            report["writes_performed"] = False
            for key in ("PG-5.2", "PG-5.3", "PG-5.4", "PG-5.5"):
                report["subphases"][key]["status"] = "passed"
            report["subphases"]["PG-5.6"]["status"] = "ready_for_acceptance"
            connection.rollback()

        report["sqlite_source_modified"] = False
        report["cutover_authorized"] = False
        return report
    except MessagingMigrationError:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass
        raise
    except Exception as exc:
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass
        raise MessagingMigrationError(
            f"PG-5 {report['mode']} failed safely ({type(exc).__name__}); the target transaction was rolled back where possible."
        ) from exc
    finally:
        cleanup = {
            "sqlite_snapshot_rollback": False,
            "sqlite_source_closed": False,
            "postgresql_connection_closed": connection is None,
            "postgresql_pool_closed": False,
            "data_transaction_committed": bool(committed),
        }
        cleanup_errors: list[str] = []
        try:
            source.rollback()
            cleanup["sqlite_snapshot_rollback"] = True
        except sqlite3.Error:
            cleanup_errors.append("sqlite_snapshot_rollback")
        try:
            source.close()
            cleanup["sqlite_source_closed"] = True
        except sqlite3.Error:
            cleanup_errors.append("sqlite_source_close")
        if connection is not None:
            try:
                connection.close()
                cleanup["postgresql_connection_closed"] = True
            except Exception:
                cleanup_errors.append("postgresql_connection_close")
        try:
            backend.close()
            cleanup["postgresql_pool_closed"] = True
        except Exception:
            cleanup_errors.append("postgresql_pool_close")
        report["cleanup"] = cleanup
        if cleanup_errors:
            report.setdefault("issues", []).append({
                "severity": "error",
                "code": "pg5_resource_cleanup_incomplete",
                "message": "One or more database resources did not close cleanly; inspect the report. If the data transaction committed, do not rerun Apply; use VerifyOnly with the original apply report.",
            })
            report["cleanup"]["failed_steps"] = cleanup_errors
            report["status"] = "cleanup_warning" if committed else "blocked"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="XACIONA PG-5.2–PG-5.5 atomic messaging migration")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--preflight-report", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    parser.add_argument("--state-migration-report", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_pg5_migration(
            sqlite_path=args.sqlite_path,
            preflight_report_path=args.preflight_report,
            report_path=args.report,
            apply=args.apply,
            verify_only=args.verify_only,
            state_migration_report_path=args.state_migration_report,
        )
        _write_report(args.report, result)
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        print(f"PG-5 status: {result['status']}")
        return 0 if result["status"] in {"ready_for_apply", "passed"} else 2
    except (MessagingMigrationError, PG5PreflightError) as exc:
        print(f"PG-5 migration blocked: {exc}", file=__import__("sys").stderr)
        return 2
    except Exception as exc:
        print(f"PG-5 migration failed safely ({type(exc).__name__}).", file=__import__("sys").stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
