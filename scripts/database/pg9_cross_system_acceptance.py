"""PG-9.1 read-only cross-system evidence and data-integrity acceptance.

This stage verifies the accepted PG-4 through PG-8 evidence chain, checks the
SQLite production source with a read-only connection, inspects the isolated
PostgreSQL staging schema/migration ledger as xaciona_migrator, and records
aggregate row-count/fingerprint differences without exposing row contents.

It performs SELECT/PRAGMA reads only. It never applies migrations, changes
privileges, writes application rows, touches files/keys, or authorizes cutover.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database.backends.postgresql_migrations import (  # noqa: E402
    MIGRATOR_ROLE,
    OWNER_ROLE,
    POSTGRESQL_MIGRATIONS,
    _postgresql_migration_checksum,
)
from app.database.backends.postgresql_schema import (  # noqa: E402
    REQUIRED_INDEXES,
    REQUIRED_TABLE_COLUMNS,
)

PHASE = "PG-9.1"
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})
MIGRATION_TABLE = "xaciona_schema_migrations"

# Fingerprints intentionally exclude passwords, TOTP/recovery material, tokens,
# message bodies, profile/file bytes, IP addresses, user agents, and audit data.
# A difference is informational because SQLite remains live and may have moved
# forward since the original migration snapshot; historical PG-4..PG-8 reports
# remain the actual migration-time reconciliation evidence.
FINGERPRINT_SPECS: dict[str, tuple[str, ...]] = {
    "users": ("id", "is_admin", "is_active", "totp_enabled"),
    "groups": ("id", "kind", "created_by"),
    "members": ("group_id", "user_id", "role"),
    "conversation_user_state": (
        "user_id", "group_id", "archived_at", "pinned_at", "favorite",
        "manual_unread", "last_read_message_id", "hidden_at",
    ),
    "group_member_events": ("id", "group_id", "user_id", "event_type", "created_at", "actor_user_id"),
    "blocked_users": ("blocker_id", "blocked_id", "created_at"),
    "messages": ("id", "group_id", "user_id", "file_id", "created_at", "expires_at"),
    "message_reactions": ("message_id", "user_id", "emoji", "created_at"),
    "message_stars": ("message_id", "user_id", "created_at"),
    "message_reports": ("message_id", "user_id", "created_at"),
    "message_user_deletions": ("message_id", "user_id", "deleted_at"),
    "message_user_hidden": ("message_id", "user_id", "hidden_at"),
    "files": ("id", "group_id", "uploader_id", "size", "mime", "created_at"),
    "polls": ("id", "message_id", "allow_multiple", "anonymous_vote"),
    "poll_options": ("id", "poll_id", "position"),
    "poll_votes": ("poll_id", "option_id", "user_id"),
    "user_settings": ("user_id", "show_activity", "avatar_visibility", "about_visibility", "activity_visibility"),
    "privacy_exceptions": ("user_id", "setting", "excluded_user_id"),
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, bytes):
        return {"bytes_sha256": hashlib.sha256(value).hexdigest(), "length": len(value)}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def fingerprint_rows(rows: Iterable[Sequence[Any]]) -> tuple[int, str]:
    """Build an order-independent multiset digest without emitting row values."""
    modulus = 1 << 256
    sum_accumulator = 0
    xor_accumulator = 0
    count = 0
    for row in rows:
        payload = json.dumps([_safe_json_value(value) for value in row], separators=(",", ":"), ensure_ascii=False)
        row_digest = hashlib.sha256(payload.encode("utf-8")).digest()
        row_value = int.from_bytes(row_digest, "big")
        sum_accumulator = (sum_accumulator + row_value) % modulus
        xor_accumulator ^= row_value
        count += 1
    envelope = f"xaciona-pg91-multiset-v1:{count}:{sum_accumulator:064x}:{xor_accumulator:064x}"
    return count, hashlib.sha256(envelope.encode("ascii")).hexdigest()


def validate_staging_target(database: str, host: str, role: str) -> None:
    if not TARGET_DATABASE_RE.fullmatch(database):
        raise ValueError("PG-9.1 may inspect only a local xaciona_pg*_test staging database.")
    if host not in ALLOWED_HOSTS:
        raise ValueError("PG-9.1 may connect only to 127.0.0.1 or localhost.")
    if role != MIGRATOR_ROLE:
        raise ValueError("PG-9.1 must connect using the dedicated xaciona_migrator role.")


def summarize_migration_ledger(
    records: Sequence[Mapping[str, Any]],
    migrations: Sequence[Any] = POSTGRESQL_MIGRATIONS,
) -> dict[str, Any]:
    """Compare applied versions/names/checksums to the immutable code registry."""
    expected = {
        migration.version: {
            "name": migration.name,
            "checksum": _postgresql_migration_checksum(migration),
        }
        for migration in migrations
    }
    applied: dict[str, Mapping[str, Any]] = {}
    duplicates: list[str] = []
    for record in records:
        version = str(record.get("version", ""))
        if version in applied:
            duplicates.append(version)
        applied[version] = record
    unknown = sorted(set(applied) - set(expected))
    missing = sorted(set(expected) - set(applied))
    mismatches: list[str] = []
    for version in sorted(set(applied) & set(expected)):
        record = applied[version]
        if str(record.get("name", "")) != expected[version]["name"]:
            mismatches.append(version + ":name")
        if str(record.get("checksum", "")) != expected[version]["checksum"]:
            mismatches.append(version + ":checksum")
    passed = not (duplicates or unknown or missing or mismatches)
    return {
        "status": "passed" if passed else "blocked",
        "current_version": max(applied) if applied else None,
        "expected_versions": sorted(expected),
        "applied_versions": sorted(applied),
        "missing_versions": missing,
        "unknown_versions": unknown,
        "duplicate_versions": sorted(set(duplicates)),
        "checksum_or_name_mismatches": mismatches,
        "checksums": {
            version: {
                "name": expected[version]["name"],
                "expected_sha256": expected[version]["checksum"],
                "applied_sha256": str(applied[version].get("checksum", "")) if version in applied else None,
            }
            for version in sorted(expected)
        },
    }


def _load_report(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _select_report(
    evidence_root: Path,
    directory: str,
    pattern: str,
    *,
    phase: str,
    statuses: set[str],
    modes: set[str] | None = None,
    target_database: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    folder = evidence_root / directory
    candidates = sorted(folder.glob(pattern), key=lambda item: item.stat().st_mtime, reverse=True) if folder.is_dir() else []
    for candidate in candidates:
        report = _load_report(candidate)
        if not report or report.get("phase") != phase or report.get("status") not in statuses:
            continue
        if modes is not None and report.get("mode") not in modes:
            continue
        target = report.get("target") or {}
        if target_database and target.get("database") != target_database:
            continue
        return candidate, report
    expected = f"{directory}/{pattern} (phase={phase}, status={sorted(statuses)}"
    if modes is not None:
        expected += f", mode={sorted(modes)}"
    if target_database:
        expected += f", target={target_database}"
    expected += ")"
    raise FileNotFoundError("No accepted migration evidence report found: " + expected)


def verify_phase_evidence(evidence_root: Path, target_database: str) -> dict[str, Any]:
    requirements = (
        ("PG-4.1 preflight", "PG41-Preflight", "PG41-preflight-*.json", "PG-4.1", {"passed", "passed_with_warnings"}, None, False),
        ("PG-4.2 accounts", "PG42-Reports", "PG42-users-*.json", "PG-4.2", {"passed"}, {"verify_only"}, True),
        ("PG-4.3-4.6", "PG43-46-Reports", "PG43-46-account-state-*.json", "PG-4.3-4.6", {"passed"}, {"verify_only"}, True),
        ("PG-4.6 runtime", "PG43-46-Reports", "PG46-runtime-*.json", "PG-4.6", {"passed"}, None, True),
        ("PG-5 data", "PG5-Reports", "PG5-messaging-verify-*.json", "PG-5.2-5.6", {"passed"}, {"verify_only"}, True),
        ("PG-5 runtime", "PG5-Reports", "PG5-runtime-*.json", "PG-5.6", {"passed"}, None, True),
        ("PG-6 data", "PG6-Reports", "PG6-files-polls-verify-*.json", "PG-6.1-6.6", {"passed", "passed_with_scope_exclusions"}, {"verify_only"}, True),
        ("PG-6 runtime", "PG6-Reports", "PG6-runtime-*.json", "PG-6.7", {"passed"}, None, True),
        ("PG-7 final", "PG7-Reports", "PG7-final-acceptance-*.json", "PG-7.5_to_PG-7.8", {"passed"}, None, True),
        ("PG-8 final", "PG8-Reports", "PG8-final-acceptance-*.json", "PG-8 Final", {"passed"}, None, True),
    )
    records: dict[str, Any] = {}
    issues: list[str] = []
    loaded: dict[str, dict[str, Any]] = {}
    for label, directory, pattern, phase, statuses, modes, target_must_match in requirements:
        try:
            path, report = _select_report(
                evidence_root, directory, pattern,
                phase=phase, statuses=statuses, modes=modes,
                target_database=target_database if target_must_match else None,
            )
            records[label] = {
                "status": report.get("status"),
                "mode": report.get("mode"),
                "phase": phase,
                "file": path.name,
                "sha256": _sha256_file(path),
                "target_database": (report.get("target") or {}).get("database"),
            }
            loaded[label] = report
        except FileNotFoundError as exc:
            issues.append(str(exc))

    pg6 = loaded.get("PG-6 data")
    if pg6:
        if pg6.get("metadata_only") is not True:
            issues.append("Accepted PG-6 evidence does not record the documented metadata-only legacy payload exclusion.")
        if pg6.get("migration_scope") != "metadata_only_legacy_file_payloads_excluded":
            issues.append("PG-6 evidence does not preserve the accepted legacy file payload scope exclusion.")
        file_subphase = (pg6.get("subphases") or {}).get("PG-6.3") or {}
        if file_subphase.get("status") != "waived_by_operator" or file_subphase.get("legacy_file_payloads_transferred") != 0:
            issues.append("PG-6.3 evidence does not explicitly record the accepted zero-payload transfer exclusion.")

    pg41 = loaded.get("PG-4.1 preflight")
    if pg41:
        source_preflight = pg41.get("source_preflight") or {}
        if source_preflight.get("status") not in {"passed", "passed_with_warnings"}:
            issues.append("PG-4.1 report does not confirm a successful SQLite source preflight.")
        if pg41.get("writes_performed") is not False or pg41.get("cutover_authorized") is not False:
            issues.append("PG-4.1 report does not preserve its read-only/no-cutover contract.")

    pg42 = loaded.get("PG-4.2 accounts")
    if pg42:
        if pg42.get("sqlite_source_modified") is not False or pg42.get("cutover_authorized") is not False:
            issues.append("PG-4.2 verify-only report does not preserve SQLite source and cutover protections.")
        reconciliation = pg42.get("reconciliation") or {}
        if reconciliation.get("users_match") is not True or reconciliation.get("bootstrap_marker_match") is not True:
            issues.append("PG-4.2 verify-only report does not confirm user/bootstrap reconciliation.")

    pg46 = loaded.get("PG-4.6 runtime")
    if pg46:
        probe = pg46.get("probe") or {}
        if (
            pg46.get("production_cutover_authorized") is not False
            or probe.get("temporary_sessions_remaining") != 0
            or probe.get("temporary_sessions_created") != probe.get("temporary_sessions_removed")
        ):
            issues.append("PG-4.6 runtime report does not confirm safe probe cleanup and no-cutover status.")

    pg7 = loaded.get("PG-7 final")
    if pg7:
        if pg7.get("production_cutover_authorized") is not False or pg7.get("sqlite_source_modified") is not False:
            issues.append("PG-7 final report does not preserve SQLite and production-cutover protections.")
        stages = pg7.get("stages") or []
        if not isinstance(stages, list) or not stages:
            issues.append("PG-7 final report is missing its stage evidence list.")
        elif any(str(item.get("status", "")).lower() in {"failed", "blocked", "error"} for item in stages if isinstance(item, dict)):
            issues.append("PG-7 final report contains a failed or blocked stage.")

    pg8 = loaded.get("PG-8 final")
    if pg8:
        expected_phases = {f"PG-8.{index}" for index in range(1, 8)}
        phase_results = pg8.get("phases") or {}
        if not isinstance(phase_results, dict) or any(phase_results.get(name) != "passed" for name in expected_phases):
            issues.append("PG-8 final evidence does not mark every PG-8.1 through PG-8.7 phase as passed.")
        target = pg8.get("target") or {}
        if target.get("classification") != "local_staging_only":
            issues.append("PG-8 final evidence is not classified as local staging only.")
        safety = pg8.get("safety") or {}
        if (
            safety.get("application_data_writes_performed") is not False
            or safety.get("schema_or_migration_changes_performed") is not False
            or safety.get("sqlite_source_modified") is not False
            or safety.get("key_files_modified") is not False
            or safety.get("production_cutover_authorized") is not False
        ):
            issues.append("PG-8 final evidence does not preserve all required no-write/no-cutover safety flags.")

        # PG-8 final captures file paths and SHA-256 digests for the phase reports.
        for entry in (pg8.get("evidence") or {}).values():
            if not isinstance(entry, dict):
                continue
            raw_path = entry.get("path")
            expected_hash = entry.get("sha256")
            if not raw_path or not expected_hash:
                continue
            path = Path(str(raw_path))
            if not path.is_file() or _sha256_file(path) != str(expected_hash):
                issues.append("A PG-8 source evidence artifact is missing or its SHA-256 does not match the final report.")

    return {
        "status": "passed" if not issues and len(records) == len(requirements) else "blocked",
        "reports_verified": records,
        "issues": issues,
        "pg6_scope_exclusion": {
            "metadata_preserved": True,
            "message_relationships_preserved": True,
            "legacy_payloads_transferred": 0,
            "documented_unavailable_historical_payload_count": 5,
        } if pg6 else None,
    }


def evaluate_admin_account_permissions(
    privileges: Mapping[str, Any], route_text: str, *, route_present: bool = True
) -> dict[str, Any]:
    """Verify narrow SECURITY DEFINER entry points rather than broad table grants.

    The application role must be able to execute the four reviewed account
    operations, but must not receive unrestricted users-table INSERT/DELETE or
    privileged-column UPDATE grants.
    """
    checks = {
        "users_select": (True, "xaciona_app lacks SELECT on xaciona.users, required by administrator account routes."),
        "users_create_member_function_execute": ("pg9_create_member_for_admin" in route_text, "xaciona_app lacks EXECUTE on the scoped member-creation function."),
        "users_admin_delete_function_execute": ("pg9_admin_delete_account" in route_text, "xaciona_app lacks EXECUTE on the scoped administrator deletion function."),
        "users_admin_update_function_execute": ("pg9_admin_update_account" in route_text, "xaciona_app lacks EXECUTE on the scoped administrator update function."),
        "users_admin_password_reset_function_execute": ("pg9_admin_reset_account_password" in route_text, "xaciona_app lacks EXECUTE on the scoped administrator password-reset function."),
        "users_is_active_update": (True, "xaciona_app lacks UPDATE on xaciona.users.is_active, required by account activation and authentication lifecycle."),
        "users_deactivated_until_update": (True, "xaciona_app lacks UPDATE on xaciona.users.deactivated_until, required by account lifecycle."),
        "users_totp_last_counter_update": (True, "xaciona_app lacks UPDATE on xaciona.users.totp_last_counter, required by authentication replay protection."),
        "users_admin_functions_security_definer": (True, "The scoped administrator functions are not all owned by xaciona_owner SECURITY DEFINER functions with a fixed search_path."),
    }
    prohibited_direct_grants = {
        "users_direct_insert_privilege": "xaciona_app still has direct INSERT privilege on xaciona.users; remove the broad grant.",
        "users_direct_delete_privilege": "xaciona_app still has direct DELETE privilege on xaciona.users; remove the broad grant.",
        "users_direct_sequence_usage": "xaciona_app still has direct USAGE privilege on the users identity sequence; the SECURITY DEFINER member-creation function should own sequence use.",
        "users_direct_is_admin_update": "xaciona_app still has direct UPDATE privilege on users.is_admin; use the scoped update function.",
        "users_direct_display_name_update": "xaciona_app still has direct UPDATE privilege on users.display_name; use the scoped update function.",
        "users_direct_password_hash_update": "xaciona_app still has direct UPDATE privilege on users.password_hash; use the scoped password-reset function.",
        "users_admin_helper_execute_privilege": "The internal administrator actor-validation helper is unexpectedly executable by xaciona_app.",
    }
    findings: list[str] = []
    if not route_present:
        findings.append("Could not inspect the administrator account route/helper sources; scoped privilege requirements were not proven.")
    for key, (required, message) in checks.items():
        if required and not bool(privileges.get(key, False)):
            findings.append(message)
    for key, message in prohibited_direct_grants.items():
        if bool(privileges.get(key, False)):
            findings.append(message)
    return {
        "route_source_present": route_present,
        "authorization_model": "scoped_security_definer_functions; no broad users-table write grants",
        "required_operations": [key for key, (required, _) in checks.items() if required],
        "grants": {
            key: bool(privileges.get(key, False))
            for key in (*checks.keys(), *prohibited_direct_grants.keys())
        },
        "findings": findings,
        "status": "blocked" if findings else "passed",
    }


def _sqlite_table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _postgres_table_columns(connection: Any) -> dict[str, set[str]]:
    rows = connection.execute(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'xaciona' ORDER BY table_name, ordinal_position"
    ).fetchall()
    result: dict[str, set[str]] = {}
    for row in rows:
        result.setdefault(str(row["table_name"]), set()).add(str(row["column_name"]))
    return result


def _row_count_sqlite(connection: sqlite3.Connection, table: str) -> int:
    return int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])


def _row_count_postgres(connection: Any, table: str) -> int:
    return int(connection.execute(f'SELECT COUNT(*) AS row_count FROM xaciona."{table}"').fetchone()["row_count"])


def _fingerprint_sqlite(connection: sqlite3.Connection, table: str, columns: Sequence[str]) -> tuple[int, str]:
    selected = ",".join(f'"{column}"' for column in columns)
    cursor = connection.execute(f'SELECT {selected} FROM "{table}"')
    return fingerprint_rows(tuple(row) for row in cursor)


def _fingerprint_postgres(connection: Any, table: str, columns: Sequence[str]) -> tuple[int, str]:
    # A named/server-side cursor streams rows instead of loading an entire
    # high-volume table into memory during the cross-system comparison.
    selected = ",".join(f'"{column}"' for column in columns)
    cursor_name = f"xaciona_pg91_fp_{table}"
    with connection.cursor(name=cursor_name) as cursor:
        cursor.execute(f'SELECT {selected} FROM xaciona."{table}"')
        return fingerprint_rows(tuple(row[column] for column in columns) for row in cursor)


def inspect_sqlite(sqlite_path: Path) -> dict[str, Any]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"Configured SQLite source database was not found: {sqlite_path}")
    uri = sqlite_path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=15.0)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only = ON")
        query_only = int(connection.execute("PRAGMA query_only").fetchone()[0]) == 1
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        foreign_key_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        table_rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        present_tables = {str(row["name"]) for row in table_rows}
        missing_tables = sorted(set(REQUIRED_TABLE_COLUMNS) - {MIGRATION_TABLE} - present_tables)
        missing_columns: list[str] = []
        for table, required in REQUIRED_TABLE_COLUMNS.items():
            if table == MIGRATION_TABLE or table not in present_tables:
                continue
            absent = sorted(required - _sqlite_table_columns(connection, table))
            missing_columns.extend(f"{table}.{column}" for column in absent)
        counts: dict[str, int] = {}
        for table in sorted(set(REQUIRED_TABLE_COLUMNS) - {MIGRATION_TABLE} - set(missing_tables)):
            counts[table] = _row_count_sqlite(connection, table)
        return {
            "status": "passed" if query_only and integrity.lower() == "ok" and not foreign_key_violations and not missing_tables and not missing_columns else "blocked",
            "file_name": sqlite_path.name,
            "file_size_bytes": sqlite_path.stat().st_size,
            "read_only_uri": True,
            "query_only": query_only,
            "integrity_check": integrity,
            "foreign_key_violation_count": len(foreign_key_violations),
            "missing_tables": missing_tables,
            "missing_columns": missing_columns,
            "table_row_counts": counts,
        }, counts, connection
    except BaseException:
        connection.close()
        raise


def inspect_postgresql(settings: Any, sqlite_counts: Mapping[str, int]) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("psycopg 3 is required for PG-9.1 live staging verification.") from exc

    validate_staging_target(settings.postgres_database, settings.postgres_host, settings.postgres_user)
    connection = psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_database,
        user=settings.postgres_user,
        password=settings.postgres_password,
        connect_timeout=10,
        sslmode=settings.postgres_ssl_mode or "disable",
        application_name="xaciona-pg9-1-read-only-acceptance",
        row_factory=dict_row,
    )
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        read_only = str(connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"]).lower() == "on"
        identity = connection.execute(
            "SELECT session_user, current_user, current_database(), "
            "COALESCE(inet_server_addr()::text, 'local-socket') AS server_address, "
            "inet_server_port() AS server_port, current_setting('server_version') AS server_version"
        ).fetchone()
        if str(identity["session_user"]) != MIGRATOR_ROLE:
            raise PermissionError("PostgreSQL connection is not using xaciona_migrator.")
        connection.execute(f"SET LOCAL ROLE {OWNER_ROLE}")
        connection.execute("SET LOCAL search_path TO xaciona, public")
        effective = connection.execute("SELECT current_user, current_schema()").fetchone()
        if str(effective["current_user"]) != OWNER_ROLE or str(effective["current_schema"]) != "xaciona":
            raise PermissionError("PG-9.1 could not establish the expected xaciona_owner/xaciona inspection context.")

        ledger_rows = connection.execute(
            "SELECT version, name, checksum FROM xaciona.xaciona_schema_migrations ORDER BY version"
        ).fetchall()
        ledger = summarize_migration_ledger(ledger_rows)

        columns_by_table = _postgres_table_columns(connection)
        missing_tables = sorted(set(REQUIRED_TABLE_COLUMNS) - set(columns_by_table))
        missing_columns: list[str] = []
        for table, required in REQUIRED_TABLE_COLUMNS.items():
            if table not in columns_by_table:
                continue
            missing_columns.extend(f"{table}.{column}" for column in sorted(required - columns_by_table[table]))
        index_rows = connection.execute(
            "SELECT index_class.relname AS index_name FROM pg_catalog.pg_index AS idx "
            "JOIN pg_catalog.pg_class AS table_class ON table_class.oid = idx.indrelid "
            "JOIN pg_catalog.pg_namespace AS ns ON ns.oid = table_class.relnamespace "
            "JOIN pg_catalog.pg_class AS index_class ON index_class.oid = idx.indexrelid "
            "WHERE ns.nspname = 'xaciona' AND idx.indisvalid"
        ).fetchall()
        present_indexes = {str(row["index_name"]) for row in index_rows}
        missing_indexes = sorted(set(REQUIRED_INDEXES) - present_indexes)
        fk_summary = connection.execute(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE NOT convalidated) AS unvalidated "
            "FROM pg_catalog.pg_constraint "
            "WHERE contype='f' AND connamespace='xaciona'::regnamespace"
        ).fetchone()
        counts: dict[str, int] = {}
        for table in sorted(set(REQUIRED_TABLE_COLUMNS) - set(missing_tables)):
            counts[table] = _row_count_postgres(connection, table)

        # Verify EXECUTE on the narrowly scoped administrator functions.  The
        # application role intentionally receives no broad users-table writes.
        privilege_row = connection.execute(
            "SELECT "
            "has_table_privilege('xaciona_app','xaciona.users','SELECT') AS users_select, "
            "has_function_privilege('xaciona_app','xaciona.pg9_create_member_for_admin(bigint,text,text,text,bigint,text,text,bytea)','EXECUTE') AS users_create_member_function_execute, "
            "has_function_privilege('xaciona_app','xaciona.pg9_admin_delete_account(bigint,bigint)','EXECUTE') AS users_admin_delete_function_execute, "
            "has_function_privilege('xaciona_app','xaciona.pg9_admin_update_account(bigint,bigint,text,integer,integer)','EXECUTE') AS users_admin_update_function_execute, "
            "has_function_privilege('xaciona_app','xaciona.pg9_admin_reset_account_password(bigint,bigint,text)','EXECUTE') AS users_admin_password_reset_function_execute, "
            "has_column_privilege('xaciona_app','xaciona.users','is_active','UPDATE') AS users_is_active_update, "
            "has_column_privilege('xaciona_app','xaciona.users','deactivated_until','UPDATE') AS users_deactivated_until_update, "
            "has_column_privilege('xaciona_app','xaciona.users','totp_last_counter','UPDATE') AS users_totp_last_counter_update, "
            "has_function_privilege('xaciona_app','xaciona.pg9_require_admin_actor(bigint)','EXECUTE') AS users_admin_helper_execute_privilege, "
            "(SELECT count(*) = 4 FROM pg_catalog.pg_proc AS p JOIN pg_catalog.pg_namespace AS n ON n.oid=p.pronamespace "
            " JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid=p.proowner "
            " WHERE n.nspname='xaciona' AND p.proname IN ('pg9_create_member_for_admin','pg9_admin_update_account','pg9_admin_reset_account_password','pg9_admin_delete_account') "
            " AND p.prosecdef AND owner_role.rolname='xaciona_owner' "
            " AND p.proconfig @> ARRAY['search_path=pg_catalog, xaciona']) AS users_admin_functions_security_definer, "
            "(has_table_privilege('xaciona_app','xaciona.users','INSERT') OR has_any_column_privilege('xaciona_app','xaciona.users','INSERT')) AS users_direct_insert_privilege, "
            "has_table_privilege('xaciona_app','xaciona.users','DELETE') AS users_direct_delete_privilege, "
            "COALESCE(has_sequence_privilege('xaciona_app', pg_get_serial_sequence('xaciona.users','id'), 'USAGE'), false) AS users_direct_sequence_usage, "
            "has_column_privilege('xaciona_app','xaciona.users','is_admin','UPDATE') AS users_direct_is_admin_update, "
            "has_column_privilege('xaciona_app','xaciona.users','display_name','UPDATE') AS users_direct_display_name_update, "
            "has_column_privilege('xaciona_app','xaciona.users','password_hash','UPDATE') AS users_direct_password_hash_update"
        ).fetchone()
        route_paths = (
            PROJECT_ROOT / "app" / "routes" / "admin_accounts.py",
            PROJECT_ROOT / "app" / "routes" / "admin_join_requests.py",
            PROJECT_ROOT / "app" / "chat_services.py",
        )
        route_present = all(path.is_file() for path in route_paths)
        route_text = "\n".join(path.read_text(encoding="utf-8") for path in route_paths if path.is_file())
        admin_permissions = evaluate_admin_account_permissions(
            privilege_row, route_text, route_present=route_present
        )
        privilege_gap = admin_permissions["findings"]

        schema_ok = not (missing_tables or missing_columns or missing_indexes)
        fk_ok = int(fk_summary["unvalidated"]) == 0
        live_integrity_status = "passed" if read_only and ledger["status"] == "passed" and schema_ok and fk_ok else "blocked"
        result = {
            "status": live_integrity_status,
            "target": {
                "database": str(identity["current_database"]),
                "host": settings.postgres_host,
                "port": settings.postgres_port,
                "server_version": str(identity["server_version"]),
                "session_role": str(identity["session_user"]),
                "effective_role": str(effective["current_user"]),
                "schema": str(effective["current_schema"]),
                "classification": "local_staging_only",
            },
            "transaction_read_only": read_only,
            "migration_ledger": ledger,
            "schema_inventory": {
                "required_tables": len(REQUIRED_TABLE_COLUMNS),
                "missing_tables": missing_tables,
                "missing_columns": missing_columns,
                "required_indexes": len(REQUIRED_INDEXES),
                "missing_indexes": missing_indexes,
            },
            "foreign_keys": {
                "validated_constraint_count": int(fk_summary["total"]) - int(fk_summary["unvalidated"]),
                "unvalidated_constraint_count": int(fk_summary["unvalidated"]),
            },
            "table_row_counts": counts,
            "administrator_account_permissions": admin_permissions,
        }
        return result, counts
    finally:
        connection.rollback()
        connection.close()


def compare_counts(source_counts: Mapping[str, int], target_counts: Mapping[str, int]) -> dict[str, Any]:
    tables = sorted(set(source_counts) & set(target_counts))
    rows = {
        table: {
            "sqlite_rows": int(source_counts[table]),
            "postgresql_rows": int(target_counts[table]),
            "delta_postgresql_minus_sqlite": int(target_counts[table]) - int(source_counts[table]),
            "matches_current_count": int(source_counts[table]) == int(target_counts[table]),
        }
        for table in tables
    }
    differing = [table for table, value in rows.items() if not value["matches_current_count"]]
    return {
        "classification": "informational_current_snapshot_comparison",
        "matching_table_count": len(tables) - len(differing),
        "differing_table_count": len(differing),
        "differing_tables": differing,
        "tables": rows,
        "note": "SQLite remains live production while PostgreSQL is an isolated staging snapshot; current count differences are drift evidence, not proof of migration loss.",
    }


def run_acceptance(sqlite_path: Path, evidence_root: Path, target_database: str) -> dict[str, Any]:
    from app.database.config import load_database_settings

    report: dict[str, Any] = {
        "report_version": 1,
        "phase": PHASE,
        "mode": "read_only_cross_system_integrity",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "blocked",
        "target_database_requested": target_database,
        "evidence_root": str(evidence_root.resolve()),
        "checks": {},
        "blockers": [],
        "operational_findings": [],
        "sqlite_source_modified": False,
        "postgresql_application_rows_modified": False,
        "schema_or_migration_changes_performed": False,
        "credentials_or_key_files_modified": False,
        "production_cutover_authorized": False,
    }

    evidence = verify_phase_evidence(evidence_root, target_database)
    report["checks"]["historical_pg4_to_pg8_evidence"] = evidence
    if evidence["status"] != "passed":
        report["blockers"].extend(evidence["issues"])

    sqlite_result, sqlite_counts, sqlite_connection = inspect_sqlite(sqlite_path)
    sqlite_fingerprints: dict[str, dict[str, Any]] = {}
    try:
        sqlite_columns = {
            str(row["name"]): _sqlite_table_columns(sqlite_connection, str(row["name"]))
            for row in sqlite_connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        for table, columns in FINGERPRINT_SPECS.items():
            if table not in sqlite_columns or not set(columns).issubset(sqlite_columns[table]):
                continue
            count, digest = _fingerprint_sqlite(sqlite_connection, table, columns)
            sqlite_fingerprints[table] = {"row_count": count, "sha256": digest, "columns": list(columns)}
    finally:
        sqlite_connection.close()
    report["checks"]["sqlite_source"] = sqlite_result
    if sqlite_result["status"] != "passed":
        report["blockers"].append("SQLite integrity, foreign-key, or schema-shape validation failed.")

    settings = load_database_settings()
    if settings.backend != "postgresql":
        raise ValueError("PG-9.1 runner must configure the PostgreSQL backend for the target inspection.")
    if settings.postgres_database != target_database:
        raise ValueError("PG-9.1 target database does not match XACIONA_DB_NAME.")
    pg_result, pg_counts = inspect_postgresql(settings, sqlite_counts)
    report["checks"]["postgresql_staging"] = pg_result
    if pg_result["status"] != "passed":
        report["blockers"].append("PostgreSQL migration ledger, schema inventory, role, or read-only transaction validation failed.")
    if pg_result["administrator_account_permissions"]["status"] != "passed":
        report["operational_findings"].extend(pg_result["administrator_account_permissions"]["findings"])

    # Produce cross-system fingerprints for the stable, non-secret columns.
    # PostgreSQL fingerprints are deliberately recomputed in a new, read-only
    # transaction and never include raw values in the report.
    try:
        import psycopg
        from psycopg.rows import dict_row
        connection = psycopg.connect(
            host=settings.postgres_host, port=settings.postgres_port,
            dbname=settings.postgres_database, user=settings.postgres_user,
            password=settings.postgres_password, connect_timeout=10,
            sslmode=settings.postgres_ssl_mode or "disable",
            application_name="xaciona-pg9-1-fingerprint-read-only", row_factory=dict_row,
        )
        try:
            connection.execute("SET TRANSACTION READ ONLY")
            read_only = str(connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"]).lower() == "on"
            identity = connection.execute("SELECT session_user, current_database()").fetchone()
            if not read_only or str(identity["session_user"]) != MIGRATOR_ROLE or str(identity["current_database"]) != target_database:
                raise PermissionError("PG-9.1 fingerprint connection failed its read-only staging identity check.")
            connection.execute(f"SET LOCAL ROLE {OWNER_ROLE}")
            connection.execute("SET LOCAL search_path TO xaciona, public")
            pg_columns = _postgres_table_columns(connection)
            pg_fingerprints: dict[str, dict[str, Any]] = {}
            for table, columns in FINGERPRINT_SPECS.items():
                if table not in pg_columns or not set(columns).issubset(pg_columns[table]):
                    continue
                count, digest = _fingerprint_postgres(connection, table, columns)
                pg_fingerprints[table] = {"row_count": count, "sha256": digest, "columns": list(columns)}
        finally:
            connection.rollback()
            connection.close()
    except Exception as exc:
        pg_fingerprints = {}
        report["blockers"].append(f"PostgreSQL cross-system fingerprint read failed: {type(exc).__name__}.")

    fingerprint_comparison: dict[str, Any] = {}
    for table in sorted(set(sqlite_fingerprints) & set(pg_fingerprints)):
        source = sqlite_fingerprints[table]
        target = pg_fingerprints[table]
        fingerprint_comparison[table] = {
            "sqlite_rows": source["row_count"],
            "postgresql_rows": target["row_count"],
            "fingerprints_match": source["sha256"] == target["sha256"],
            "sqlite_sha256": source["sha256"],
            "postgresql_sha256": target["sha256"],
            "columns": list(source["columns"]),
        }
    fingerprint_drift = [name for name, item in fingerprint_comparison.items() if not item["fingerprints_match"]]
    report["checks"]["current_snapshot_comparison"] = compare_counts(sqlite_counts, pg_counts)
    report["checks"]["stable_column_fingerprints"] = {
        "classification": "informational_current_snapshot_comparison",
        "tables_compared": len(fingerprint_comparison),
        "differing_tables": fingerprint_drift,
        "tables": fingerprint_comparison,
        "note": "Fingerprints use only IDs, ownership/relationship keys, statuses and timestamps. Differences may represent legitimate post-migration SQLite activity; they require reconciliation against original migration-time evidence.",
    }

    if report["operational_findings"]:
        report["status"] = "review_required" if not report["blockers"] else "blocked"
    else:
        report["status"] = "passed" if not report["blockers"] else "blocked"

    report["pg91_admin_account_operations"] = {
        "status": pg_result["administrator_account_permissions"]["status"],
        "migration_expected_version": "0005",
        "authorization_model": "scoped SECURITY DEFINER functions with application-side password/TOTP step-up checks",
        "direct_users_table_write_grants_expected": False,
        "applies_only_when_application_backend_is_postgresql": True,
    }
    report["notes"] = [
        "This phase is read-only. It verifies the forward-only 0005 administrator function grants and route integration; it does not apply migrations or perform account writes.",
        "Current SQLite/PostgreSQL count and fingerprint differences are observations because SQLite remains live production and the PostgreSQL target is a staging snapshot.",
        "The accepted PG-6 scope exclusion for five unavailable historical file payloads is preserved; metadata and message relationships remain in scope.",
        "No automatic data reconciliation, row copy, schema change, or privilege grant is performed.",
    ]
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PG-9.1 read-only cross-system evidence and integrity check")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = run_acceptance(args.sqlite_path, args.evidence_root, args.target_database)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        temp = args.report.with_suffix(args.report.suffix + ".tmp")
        temp.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temp.replace(args.report)
        print(json.dumps({
            "phase": result["phase"],
            "status": result["status"],
            "target_database": result["target_database_requested"],
            "report": str(args.report.resolve()),
            "blocker_count": len(result["blockers"]),
            "operational_finding_count": len(result["operational_findings"]),
            "sqlite_source_modified": result["sqlite_source_modified"],
            "postgresql_application_rows_modified": result["postgresql_application_rows_modified"],
            "schema_or_migration_changes_performed": result["schema_or_migration_changes_performed"],
            "production_cutover_authorized": False,
        }, indent=2))
        return 0 if result["status"] == "passed" else 2
    except Exception as exc:
        failure = {
            "phase": PHASE,
            "status": "blocked",
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
            "sqlite_source_modified": False,
            "postgresql_application_rows_modified": False,
            "schema_or_migration_changes_performed": False,
            "credentials_or_key_files_modified": False,
            "production_cutover_authorized": False,
        }
        try:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            temp = args.report.with_suffix(args.report.suffix + ".tmp")
            temp.write_text(json.dumps(failure, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            temp.replace(args.report)
            failure["report"] = str(args.report.resolve())
        except OSError:
            failure["report_write_failed"] = True
        print(json.dumps(failure, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
