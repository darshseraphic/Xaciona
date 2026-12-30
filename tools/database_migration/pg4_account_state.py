"""Combined PG-4.3 through PG-4.6 account-state migration and acceptance.

This one-shot orchestrator imports the remaining account-owned records after
PG-4.2 has successfully migrated users. It migrates join requests, preferences,
privacy exceptions, unexpired durable sessions, and unexpired login challenges
in one PostgreSQL transaction. SQLite remains a read-only source.

The report contains counts and boolean checks only. It never includes usernames,
password hashes, request/session/challenge token hashes, IP addresses, user agents,
TOTP ciphertext/plaintext, or profile/avatar bytes.
"""
from __future__ import annotations
from .exclusive_publication import publish_exclusive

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

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from .pg4_preflight import _open_source, run_preflight
from .pg4_accounts import TARGET_TABLES_MUST_BE_EMPTY, USER_COLUMNS

PHASE = "PG-4.3-4.6"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
MAX_REPORT_BYTES = 2_000_000
MAX_BATCH_ROWS = 100
MAX_BATCH_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    order_by: tuple[str, ...]
    expires_at: bool = False

    @property
    def order_sql(self) -> str:
        return ",".join(self.order_by)

    @property
    def columns_sql(self) -> str:
        return ",".join(self.columns)

    @property
    def insert_sql(self) -> str:
        return (
            f"INSERT INTO xaciona.{self.name} ({self.columns_sql}) VALUES ("
            + ",".join("?" for _ in self.columns)
            + ")"
        )


TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec(
        "join_requests",
        (
            "id", "username", "password_hash", "display_name", "bio",
            "avatar_mime", "avatar_blob", "request_token_hash", "status",
            "denied_count", "data_purged", "created_at", "updated_at",
        ),
        ("id",),
    ),
    TableSpec(
        "user_settings",
        (
            "user_id", "show_activity", "avatar_visibility", "about_visibility",
            "activity_visibility", "default_disappearing_seconds",
        ),
        ("user_id",),
    ),
    TableSpec(
        "privacy_exceptions",
        ("user_id", "setting", "excluded_user_id"),
        ("user_id", "setting", "excluded_user_id"),
    ),
    TableSpec(
        "sessions",
        (
            "token_hash", "user_id", "created_at", "expires_at", "session_id",
            "last_seen_at", "user_agent", "ip_address", "csrf_token_hash",
        ),
        ("token_hash",),
        expires_at=True,
    ),
    TableSpec(
        "login_challenges",
        ("token_hash", "user_id", "created_at", "expires_at", "attempts"),
        ("token_hash",),
        expires_at=True,
    ),
)

TABLE_BY_NAME = {spec.name: spec for spec in TABLE_SPECS}
BATCH_TABLE_NAMES = frozenset(TABLE_BY_NAME)


class AccountStateMigrationError(RuntimeError):
    """Sanitized PG-4.3–PG-4.6 migration or acceptance failure."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_regular_file(path: Path, label: str) -> Path:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise AccountStateMigrationError(f"{label} is unavailable.") from exc
    if stat.S_ISLNK(metadata.st_mode) or (int(getattr(metadata, "st_file_attributes", 0)) & 0x400):
        raise AccountStateMigrationError(f"{label} must not be a symbolic link or reparse point.")
    if not stat.S_ISREG(metadata.st_mode):
        raise AccountStateMigrationError(f"{label} must be a regular file.")
    return path.resolve(strict=True)


def _age_seconds(report: Mapping[str, Any], label: str) -> int:
    try:
        generated = datetime.fromisoformat(str(report["generated_at"]).replace("Z", "+00:00"))
        if generated.tzinfo is None:
            raise ValueError("timezone missing")
        age = int(time.time() - generated.timestamp())
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise AccountStateMigrationError(f"{label} timestamp is missing or invalid.") from exc
    if age < -300 or age > 24 * 60 * 60:
        raise AccountStateMigrationError(f"{label} must be no more than 24 hours old; rerun its acceptance step.")
    return age


def _read_json_report(path: Path, label: str) -> Mapping[str, Any]:
    safe = _safe_regular_file(path, label)
    try:
        if safe.stat().st_size > MAX_REPORT_BYTES:
            raise AccountStateMigrationError(f"{label} exceeds the permitted size.")
        payload = json.loads(safe.read_text(encoding="utf-8"))
    except AccountStateMigrationError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AccountStateMigrationError(f"{label} is not valid readable JSON.") from exc
    if not isinstance(payload, dict):
        raise AccountStateMigrationError(f"{label} must contain a JSON object.")
    return payload


def _load_prerequisites(
    *,
    preflight_report_path: Path,
    user_migration_report_path: Path,
    sqlite_path: Path,
    target_database: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    pg41 = _read_json_report(preflight_report_path, "PG-4.1 acceptance report")
    pg42 = _read_json_report(user_migration_report_path, "PG-4.2 user verification report")

    if pg41.get("phase") != "PG-4.1" or pg41.get("status") != "passed":
        raise AccountStateMigrationError("A passed PG-4.1 preflight report is required.")
    if pg41.get("writes_performed") is not False or pg41.get("cutover_authorized") is not False:
        raise AccountStateMigrationError("PG-4.1 report violates the read-only/no-cutover contract.")
    source41 = pg41.get("source") or {}
    target41 = pg41.get("postgresql_target") or {}
    if (
        source41.get("backend") != "sqlite"
        or source41.get("file_name") != sqlite_path.name
        or source41.get("read_only") is not True
        or source41.get("snapshot_started") is not True
    ):
        raise AccountStateMigrationError("PG-4.1 report does not certify the selected read-only SQLite source.")
    if (
        target41.get("status") != "passed"
        or target41.get("database") != target_database
        or target41.get("role") != "xaciona_app"
        or target41.get("transaction_read_only") is not True
        or (target41.get("schema") or {}).get("valid") is not True
    ):
        raise AccountStateMigrationError("PG-4.1 report does not certify this PostgreSQL target and schema.")
    _age_seconds(pg41, "PG-4.1 report")

    if pg42.get("phase") != "PG-4.2" or pg42.get("status") != "passed":
        raise AccountStateMigrationError("A passed PG-4.2 user migration report is required.")
    if pg42.get("mode") != "verify_only":
        raise AccountStateMigrationError("Use the PG-4.2 verify-only report, not the apply or dry-run report.")
    if (
        pg42.get("writes_performed") is not False
        or pg42.get("sqlite_source_modified") is not False
        or pg42.get("cutover_authorized") is not False
    ):
        raise AccountStateMigrationError("PG-4.2 verification report violates source-protection/cutover invariants.")
    source42 = pg42.get("source") or {}
    target42 = pg42.get("target") or {}
    users42 = (pg42.get("tables") or {}).get("users") or {}
    reconcile42 = pg42.get("reconciliation") or {}
    if (
        source42.get("backend") != "sqlite"
        or source42.get("file_name") != sqlite_path.name
        or source42.get("read_only") is not True
        or target42.get("backend") != "postgresql"
        or target42.get("database") != target_database
        or target42.get("session_role") != "xaciona_migrator"
        or reconcile42.get("users_match") is not True
        or reconcile42.get("bootstrap_marker_match") is not True
        or users42.get("source_rows") != users42.get("target_rows_after")
    ):
        raise AccountStateMigrationError("PG-4.2 user migration is not reconciled for this source and target.")
    _age_seconds(pg42, "PG-4.2 verification report")
    return pg41, pg42


def _load_state_migration_reference(
    path: Path, *, source_path: Path, target_database: str
) -> Mapping[str, Any]:
    reference = _read_json_report(path, "PG-4.3–PG-4.6 apply report")
    if (
        reference.get("phase") != PHASE
        or reference.get("mode") != "apply"
        or reference.get("status") not in {"passed", "blocked_after_commit"}
        or reference.get("writes_performed") is not True
        or reference.get("sqlite_source_modified") is not False
        or reference.get("cutover_authorized") is not False
    ):
        raise AccountStateMigrationError("A completed PG-4.3–PG-4.6 apply report is required for verify-only.")
    source = reference.get("source") or {}
    target = reference.get("target") or {}
    integrity = reference.get("integrity_reference") or {}
    table_refs = integrity.get("tables") or {}
    if (
        source.get("backend") != "sqlite"
        or source.get("file_name") != source_path.name
        or target.get("backend") != "postgresql"
        or target.get("database") != target_database
        or not isinstance(integrity.get("snapshot_cutoff_epoch"), int)
        or not isinstance(integrity.get("users"), dict)
        or set(table_refs) != set(TABLE_BY_NAME)
    ):
        raise AccountStateMigrationError("PG-4.3–PG-4.6 apply report does not contain a matching integrity reference.")
    for name, item in table_refs.items():
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("eligible_rows"), int)
            or not isinstance(item.get("source_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", item["source_sha256"])
        ):
            raise AccountStateMigrationError("PG-4.3–PG-4.6 apply report contains an invalid table integrity reference.")
    users_ref = integrity["users"]
    if (
        not isinstance(users_ref.get("rows"), int)
        or not isinstance(users_ref.get("source_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", users_ref["source_sha256"])
    ):
        raise AccountStateMigrationError("PG-4.3–PG-4.6 apply report contains an invalid users integrity reference.")
    return reference


def _hash_value(digest: Any, value: Any) -> None:
    if value is None:
        digest.update(b"N\x00")
        return
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, bytearray):
        value = bytes(value)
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


def _normalize_record(record: Sequence[Any]) -> tuple[Any, ...]:
    return tuple(
        value.tobytes() if isinstance(value, memoryview)
        else bytes(value) if isinstance(value, bytearray)
        else value
        for value in record
    )


def _predicate(spec: TableSpec) -> str:
    return " WHERE expires_at > ?" if spec.expires_at else ""


def _source_rows(source: sqlite3.Connection, spec: TableSpec, now_epoch: int) -> Iterable[tuple[Any, ...]]:
    sql = (
        f"SELECT {spec.columns_sql} FROM {spec.name}"
        f"{_predicate(spec)} ORDER BY {spec.order_sql}"
    )
    params = (now_epoch,) if spec.expires_at else ()
    for row in source.execute(sql, params):
        yield _normalize_record(tuple(row[column] for column in spec.columns))


def _source_counts(source: sqlite3.Connection, spec: TableSpec, now_epoch: int) -> dict[str, int]:
    total = int(source.execute(f"SELECT COUNT(*) FROM {spec.name}").fetchone()[0])
    if spec.expires_at:
        eligible = int(source.execute(
            f"SELECT COUNT(*) FROM {spec.name} WHERE expires_at > ?", (now_epoch,)
        ).fetchone()[0])
    else:
        eligible = total
    return {"source_rows": total, "eligible_rows": eligible, "intentionally_excluded_rows": total - eligible}


def _digest_source(source: sqlite3.Connection, spec: TableSpec, now_epoch: int) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    for row in _source_rows(source, spec, now_epoch):
        _hash_record(digest, row)
        count += 1
    return count, digest.hexdigest()


def _digest_target(connection: Any, spec: TableSpec) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    cursor = connection.execute(
        f"SELECT {spec.columns_sql} FROM xaciona.{spec.name} ORDER BY {spec.order_sql}"
    )
    for row in cursor:
        _hash_record(digest, _normalize_record(tuple(row[column] for column in spec.columns)))
        count += 1
    return count, digest.hexdigest()


def _target_identity(connection: Any, target_database: str, *, expected_read_only: bool) -> None:
    row = connection.execute(
        "SELECT current_database() AS database_name, session_user AS session_role, "
        "current_user AS effective_role, current_setting('transaction_read_only') AS read_only"
    ).fetchone()
    if row is None or row["database_name"] != target_database:
        raise AccountStateMigrationError("Connected PostgreSQL database does not match the explicitly selected target.")
    if row["session_role"] != "xaciona_migrator" or row["effective_role"] != "xaciona_owner":
        raise AccountStateMigrationError("The combined migration requires xaciona_migrator with transaction-local SET ROLE xaciona_owner.")
    actual_read_only = str(row["read_only"]).lower() == "on"
    if actual_read_only != expected_read_only:
        raise AccountStateMigrationError("PostgreSQL transaction mode does not match the requested operation.")


def _source_bootstrap_marker(source: sqlite3.Connection) -> tuple[str, int] | None:
    row = source.execute(
        "SELECT value,updated_at FROM security_state WHERE key='bootstrap_completed'"
    ).fetchone()
    if row is None:
        return None
    return str(row["value"]), int(row["updated_at"])


def _users_digest_source(source: sqlite3.Connection) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    query = "SELECT " + ",".join(USER_COLUMNS) + " FROM users ORDER BY id"
    for row in source.execute(query):
        _hash_record(digest, _normalize_record(tuple(row[column] for column in USER_COLUMNS)))
        count += 1
    return count, digest.hexdigest()


def _users_digest_target(connection: Any) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    query = "SELECT " + ",".join(USER_COLUMNS) + " FROM xaciona.users ORDER BY id"
    for row in connection.execute(query):
        _hash_record(digest, _normalize_record(tuple(row[column] for column in USER_COLUMNS)))
        count += 1
    return count, digest.hexdigest()


def _verify_bootstrap_marker(connection: Any, source_marker: tuple[str, int] | None) -> bool:
    row = connection.execute(
        "SELECT value,updated_at FROM xaciona.security_state WHERE key=?", ("bootstrap_completed",)
    ).fetchone()
    if source_marker is None:
        return row is None
    return bool(
        row is not None
        and str(row["value"]) == source_marker[0]
        and int(row["updated_at"]) == source_marker[1]
    )


def _assert_security_state_clean(connection: Any, source_marker: tuple[str, int] | None) -> None:
    """Allow only the already-migrated PG-4.2 bootstrap marker in this target."""
    rows = connection.execute(
        "SELECT key,value,updated_at FROM xaciona.security_state ORDER BY key"
    ).fetchall()
    if source_marker is None:
        if rows:
            raise AccountStateMigrationError(
                "The staging database contains security_state records outside the PG-4.2 source marker."
            )
        return
    if len(rows) != 1 or (
        str(rows[0]["key"]) != "bootstrap_completed"
        or str(rows[0]["value"]) != source_marker[0]
        or int(rows[0]["updated_at"]) != source_marker[1]
    ):
        raise AccountStateMigrationError(
            "The staging database security_state does not contain only the matching PG-4.2 bootstrap marker."
        )


def _assert_out_of_phase_tables_empty(connection: Any) -> None:
    excluded = BATCH_TABLE_NAMES
    for table in TARGET_TABLES_MUST_BE_EMPTY:
        if table in excluded:
            continue
        count = int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])
        if count:
            raise AccountStateMigrationError(
                "The PG-4.2 staging database contains records owned by another migration phase; refusing to mix phases."
            )


def _assert_users_match_source(connection: Any, source: sqlite3.Connection) -> None:
    source_count, source_hash = _users_digest_source(source)
    target_count, target_hash = _users_digest_target(connection)
    if source_count != target_count or source_hash != target_hash:
        raise AccountStateMigrationError("PG-4.2 users no longer reconcile with the selected SQLite source.")


def _target_counts(connection: Any) -> dict[str, int]:
    return {
        spec.name: int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{spec.name}").fetchone()[0])
        for spec in TABLE_SPECS
    }


def _source_plan(source: sqlite3.Connection, now_epoch: int) -> dict[str, dict[str, int]]:
    return {spec.name: _source_counts(source, spec, now_epoch) for spec in TABLE_SPECS}


def _assert_target_batch_empty(connection: Any) -> None:
    for spec in TABLE_SPECS:
        count = int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{spec.name}").fetchone()[0])
        if count:
            raise AccountStateMigrationError(
                "One or more PG-4.3–PG-4.5 target tables are not empty; use verify-only instead of applying again."
            )


def _insert_table(source: sqlite3.Connection, target: Any, spec: TableSpec, now_epoch: int) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    batch: list[tuple[Any, ...]] = []
    batch_bytes = 0
    for record in _source_rows(source, spec, now_epoch):
        _hash_record(digest, record)
        count += 1
        batch.append(record)
        batch_bytes += sum(len(value) for value in record if isinstance(value, bytes))
        if len(batch) >= MAX_BATCH_ROWS or batch_bytes >= MAX_BATCH_BYTES:
            target.executemany(spec.insert_sql, batch)
            batch.clear()
            batch_bytes = 0
    if batch:
        target.executemany(spec.insert_sql, batch)
    return count, digest.hexdigest()


def _reset_join_request_sequence(connection: Any) -> None:
    connection.execute(
        "SELECT setval(pg_get_serial_sequence('xaciona.join_requests','id'), "
        "COALESCE(MAX(id), 1), COUNT(*) > 0) FROM xaciona.join_requests"
    )


def _argon2id_hashes_are_well_formed(connection: Any) -> bool:
    try:
        from argon2 import extract_parameters
        from argon2.low_level import Type
    except ImportError as exc:
        raise AccountStateMigrationError("argon2-cffi is required for PG-4.6 credential-format acceptance.") from exc
    for row in connection.execute("SELECT password_hash FROM xaciona.users"):
        encoded = row["password_hash"]
        if not isinstance(encoded, str) or not encoded.startswith("$argon2id$"):
            return False
        try:
            params = extract_parameters(encoded)
        except Exception:
            return False
        if params.type != Type.ID:
            return False
    return True


def _runtime_contract_checks(connection: Any, now_epoch: int) -> dict[str, bool]:
    """Exercise the account/authentication SELECT contracts without exposing values."""
    checks: dict[str, bool] = {}

    # These are the same data shapes used by signup review/status routes.
    pending = int(connection.execute(
        "SELECT COUNT(*) FROM xaciona.join_requests WHERE status='pending' AND data_purged=0"
    ).fetchone()[0])
    checks["join_request_admin_query"] = pending >= 0
    connection.execute(
        "SELECT status,denied_count,data_purged,updated_at FROM xaciona.join_requests "
        "WHERE request_token_hash=?", ("0" * 64,)
    ).fetchone()
    checks["join_request_status_query"] = True

    # Profile settings and privacy exception lookup contracts.
    connection.execute(
        "SELECT * FROM xaciona.user_settings WHERE user_id=?", (-1,)
    ).fetchone()
    connection.execute(
        "SELECT excluded_user_id FROM xaciona.privacy_exceptions "
        "WHERE user_id=? AND setting=? ORDER BY excluded_user_id", (-1, "avatar_visibility")
    ).fetchall()
    checks["profile_settings_query"] = True
    checks["privacy_exception_query"] = True

    # Exercise exactly the session-to-user lookup used by auth_context.py.
    session = connection.execute(
        "SELECT s.session_id,s.token_hash,s.user_id,s.created_at,s.expires_at,s.last_seen_at,"
        "s.user_agent,s.ip_address,s.csrf_token_hash,u.id AS resolved_user_id,u.is_active "
        "FROM xaciona.sessions s JOIN xaciona.users u ON u.id=s.user_id "
        "WHERE s.token_hash=? AND s.expires_at>? LIMIT 1",
        ("0" * 64, now_epoch),
    ).fetchone()
    checks["session_lookup_query"] = session is None or int(session["resolved_user_id"]) > 0

    # Exercise the login challenge resolution query used by /api/login/2fa.
    challenge = connection.execute(
        "SELECT lc.user_id,lc.expires_at,u.is_active,u.totp_enabled "
        "FROM xaciona.login_challenges lc JOIN xaciona.users u ON u.id=lc.user_id "
        "WHERE lc.token_hash=? AND lc.expires_at>? LIMIT 1",
        ("0" * 64, now_epoch),
    ).fetchone()
    checks["login_challenge_lookup_query"] = challenge is None or int(challenge["user_id"]) > 0

    # Foreign-key anti-joins for every table imported in PG-4.3–PG-4.5.
    orphan_counts = {
        "user_settings": int(connection.execute(
            "SELECT COUNT(*) FROM xaciona.user_settings s LEFT JOIN xaciona.users u ON u.id=s.user_id WHERE u.id IS NULL"
        ).fetchone()[0]),
        "privacy_owner": int(connection.execute(
            "SELECT COUNT(*) FROM xaciona.privacy_exceptions p LEFT JOIN xaciona.users u ON u.id=p.user_id WHERE u.id IS NULL"
        ).fetchone()[0]),
        "privacy_excluded": int(connection.execute(
            "SELECT COUNT(*) FROM xaciona.privacy_exceptions p LEFT JOIN xaciona.users u ON u.id=p.excluded_user_id WHERE u.id IS NULL"
        ).fetchone()[0]),
        "sessions": int(connection.execute(
            "SELECT COUNT(*) FROM xaciona.sessions s LEFT JOIN xaciona.users u ON u.id=s.user_id WHERE u.id IS NULL"
        ).fetchone()[0]),
        "login_challenges": int(connection.execute(
            "SELECT COUNT(*) FROM xaciona.login_challenges l LEFT JOIN xaciona.users u ON u.id=l.user_id WHERE u.id IS NULL"
        ).fetchone()[0]),
    }
    checks["account_foreign_keys"] = all(value == 0 for value in orphan_counts.values())

    app_access = connection.execute(
        "SELECT has_table_privilege('xaciona_app','xaciona.users','SELECT') AS users_select, "
        "has_table_privilege('xaciona_app','xaciona.join_requests','SELECT') AS requests_select, "
        "has_table_privilege('xaciona_app','xaciona.sessions','SELECT') AS sessions_select, "
        "has_table_privilege('xaciona_app','xaciona.login_challenges','SELECT') AS challenges_select, "
        "has_table_privilege('xaciona_app','xaciona.user_settings','SELECT') AS settings_select, "
        "has_table_privilege('xaciona_app','xaciona.privacy_exceptions','SELECT') AS privacy_select, "
        "has_table_privilege('xaciona_app','xaciona.xaciona_schema_migrations','SELECT') AS ledger_select"
    ).fetchone()
    checks["runtime_select_privileges"] = bool(
        app_access["users_select"] and app_access["requests_select"] and app_access["sessions_select"]
        and app_access["challenges_select"] and app_access["settings_select"]
        and app_access["privacy_select"] and not app_access["ledger_select"]
    )
    checks["argon2id_password_hash_format"] = _argon2id_hashes_are_well_formed(connection)
    return checks


def _verify_table_digests(
    source: sqlite3.Connection,
    connection: Any,
    now_epoch: int,
) -> tuple[dict[str, dict[str, Any]], bool]:
    table_reports: dict[str, dict[str, Any]] = {}
    all_match = True
    for spec in TABLE_SPECS:
        source_counts = _source_counts(source, spec, now_epoch)
        source_count, source_hash = _digest_source(source, spec, now_epoch)
        target_count, target_hash = _digest_target(connection, spec)
        matches = source_count == target_count and source_hash == target_hash
        all_match = all_match and matches
        table_reports[spec.name] = {
            **source_counts,
            "target_rows": target_count,
            "records_match": matches,
        }
    return table_reports, all_match


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise AccountStateMigrationError("The PG-4.3–PG-4.6 report destination already exists; choose a new path.")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise AccountStateMigrationError("A partial PG-4.3–PG-4.6 report already exists; inspect it before retrying.")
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
        raise AccountStateMigrationError("The report destination was created concurrently; no report was overwritten.") from exc
    except OSError as exc:
        raise AccountStateMigrationError("The PG-4.3–PG-4.6 report could not be written securely.") from exc
    finally:
        try:
            if created:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass


def run_account_state_migration(
    *,
    sqlite_path: Path,
    totp_key_path: Path | None,
    preflight_report_path: Path,
    user_migration_report_path: Path,
    report_path: Path,
    state_migration_report_path: Path | None = None,
    apply: bool = False,
    verify_only: bool = False,
) -> dict[str, Any]:
    """Dry-run, atomically import PG-4.3–PG-4.5 records, or verify PG-4.6."""
    if apply and verify_only:
        raise AccountStateMigrationError("Choose either --apply or --verify-only, not both.")
    settings = load_database_settings()
    if not TARGET_DATABASE_RE.fullmatch(settings.postgres_database):
        raise AccountStateMigrationError("Target must be an isolated database named xaciona_pg42_<suffix>.")
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator":
        raise AccountStateMigrationError("PG-4.3–PG-4.6 requires the PostgreSQL xaciona_migrator identity.")
    if not settings.postgres_host or not settings.postgres_password:
        raise AccountStateMigrationError("PostgreSQL host and protected migrator credential are required.")

    source_path = _safe_regular_file(sqlite_path, "SQLite source database")
    _pg41, _pg42 = _load_prerequisites(
        preflight_report_path=preflight_report_path,
        user_migration_report_path=user_migration_report_path,
        sqlite_path=source_path,
        target_database=settings.postgres_database,
    )
    state_reference = None
    if verify_only:
        if state_migration_report_path is None:
            raise AccountStateMigrationError("Verify-only requires the PG-4.3–PG-4.6 apply report so session expiry is reconciled against the original import snapshot.")
        state_reference = _load_state_migration_reference(
            state_migration_report_path, source_path=source_path, target_database=settings.postgres_database
        )

    # Re-run source preflight immediately before the combined migration. This
    # catches SQLite changes since the report was generated and revalidates TOTP.
    current_preflight = run_preflight(
        sqlite_path=source_path,
        totp_key_path=totp_key_path,
        check_postgresql=False,
    )
    current_source_status = (current_preflight.get("source_preflight") or {}).get("status")
    if current_preflight.get("status") != "passed" or current_source_status != "passed":
        raise AccountStateMigrationError("The current SQLite source no longer passes PG-4.1 checks; no import was started.")

    now_epoch = (
        int(state_reference["integrity_reference"]["snapshot_cutoff_epoch"])
        if state_reference is not None else int(time.time())
    )
    source = _open_source(source_path)
    if int(source.execute("PRAGMA query_only").fetchone()[0]) != 1:
        source.close()
        raise AccountStateMigrationError("SQLite read-only enforcement could not be confirmed.")

    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "generated_at": _utc_now(),
        "status": "blocked",
        "mode": "verify_only" if verify_only else ("apply" if apply else "dry_run"),
        "source": {"backend": "sqlite", "file_name": source_path.name, "read_only": True},
        "target": {"backend": "postgresql", "database": settings.postgres_database, "session_role": "xaciona_migrator"},
        "snapshot_cutoff_epoch": now_epoch,
        "subphases": {
            "PG-4.3": {"status": "pending", "tables": ["join_requests"]},
            "PG-4.4": {"status": "pending", "tables": ["user_settings", "privacy_exceptions"]},
            "PG-4.5": {"status": "pending", "tables": ["sessions", "login_challenges"]},
            "PG-4.6": {"status": "pending", "acceptance": "full reconciliation and authentication/account query-contract checks"},
        },
        "tables": {},
        "reconciliation": {
            "users_match": False,
            "bootstrap_marker_match": False,
            "all_account_state_tables_match": False,
            "join_request_identity_sequence_reset": None,
        },
        "runtime_acceptance": {},
        "integrity_reference": None,
        "writes_performed": False,
        "sqlite_source_modified": False,
        "cutover_authorized": False,
        "redis": {"authoritative": False, "migration_uses_redis": False},
        "issues": [],
    }

    backend = PostgreSQLBackend(settings)
    connection = None
    committed = False
    try:
        source_marker = _source_bootstrap_marker(source)
        plan = _source_plan(source, now_epoch)
        report["tables"] = plan

        connection = backend.connect()
        transaction_open = True
        if not apply:
            connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL ROLE xaciona_owner")
        connection.execute("SET LOCAL search_path TO xaciona")
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_database()), 42043)")
        _target_identity(connection, settings.postgres_database, expected_read_only=not apply)
        backend.validate_application_schema(connection)
        _assert_out_of_phase_tables_empty(connection)
        _assert_security_state_clean(connection, source_marker)
        _assert_users_match_source(connection, source)
        if not _verify_bootstrap_marker(connection, source_marker):
            raise AccountStateMigrationError("The PG-4.2 bootstrap marker does not match the current SQLite source.")

        before_counts = _target_counts(connection)
        report["target_rows_before"] = before_counts
        if not verify_only:
            _assert_target_batch_empty(connection)

        if not apply and not verify_only:
            # Dry-run only validates source/target readiness; no records are changed.
            report["tables"] = {
                name: {**values, "target_rows_before": before_counts[name], "target_rows_after": before_counts[name]}
                for name, values in plan.items()
            }
            all_empty = all(value == 0 for value in before_counts.values())
            report["reconciliation"] = {
                "users_match": True,
                "bootstrap_marker_match": True,
                "all_account_state_tables_match": all_empty,
                "join_request_identity_sequence_reset": None,
            }
            if not all_empty:
                raise AccountStateMigrationError("PG-4.3–PG-4.5 target tables are not empty; use verify-only or inspect the target.")
            report["subphases"] = {
                key: {**value, "status": "ready_for_apply"}
                for key, value in report["subphases"].items()
                if key != "PG-4.6"
            } | {"PG-4.6": {**report["subphases"]["PG-4.6"], "status": "ready_for_acceptance"}}
            report["status"] = "ready_for_apply"
            connection.rollback()
            transaction_open = False
        else:
            if verify_only:
                assert state_reference is not None
                reference = state_reference["integrity_reference"]
                table_reports = {}
                all_match = True
                for spec in TABLE_SPECS:
                    target_count, target_hash = _digest_target(connection, spec)
                    expected = reference["tables"][spec.name]
                    matches = target_count == int(expected["eligible_rows"]) and target_hash == expected["source_sha256"]
                    all_match = all_match and matches
                    table_reports[spec.name] = {
                        "source_rows": int(expected["source_rows"]),
                        "eligible_rows": int(expected["eligible_rows"]),
                        "intentionally_excluded_rows": int(expected["intentionally_excluded_rows"]),
                        "target_rows": target_count,
                        "records_match": matches,
                        "reference_snapshot": "original_apply_report",
                    }
                runtime = _runtime_contract_checks(connection, int(time.time()))
                users_count, users_hash = _users_digest_source(source)
                target_users_count, target_users_hash = _users_digest_target(connection)
                users_match = (
                    users_count == target_users_count
                    and users_hash == target_users_hash
                    and target_users_count == int(reference["users"]["rows"])
                    and target_users_hash == reference["users"]["source_sha256"]
                )
                bootstrap_match = _verify_bootstrap_marker(connection, source_marker)
                acceptance_passed = all(runtime.values())
                report["runtime_acceptance"] = runtime
                report["reconciliation"] = {
                    "users_match": users_match,
                    "bootstrap_marker_match": bootstrap_match,
                    "all_account_state_tables_match": all_match,
                    "join_request_identity_sequence_reset": None,
                }
                passed = users_match and bootstrap_match and all_match and acceptance_passed
                report["status"] = "passed" if passed else "blocked"
                report["subphases"] = {
                    "PG-4.3": {"status": "passed" if table_reports["join_requests"]["records_match"] else "blocked", "tables": ["join_requests"]},
                    "PG-4.4": {"status": "passed" if table_reports["user_settings"]["records_match"] and table_reports["privacy_exceptions"]["records_match"] else "blocked", "tables": ["user_settings", "privacy_exceptions"]},
                    "PG-4.5": {"status": "passed" if table_reports["sessions"]["records_match"] and table_reports["login_challenges"]["records_match"] else "blocked", "tables": ["sessions", "login_challenges"]},
                    "PG-4.6": {"status": "data_contracts_passed" if passed else "blocked", "runtime_acceptance": runtime},
                }
                connection.rollback()
                transaction_open = False
            else:
                insert_results: dict[str, tuple[int, str]] = {}
                for spec in TABLE_SPECS:
                    inserted_count, inserted_hash = _insert_table(source, connection, spec, now_epoch)
                    insert_results[spec.name] = (inserted_count, inserted_hash)
                _reset_join_request_sequence(connection)

                table_reports: dict[str, dict[str, Any]] = {}
                all_match = True
                for spec in TABLE_SPECS:
                    source_counts = plan[spec.name]
                    source_count, source_hash = insert_results[spec.name]
                    target_count, target_hash = _digest_target(connection, spec)
                    matches = source_count == target_count and source_hash == target_hash
                    all_match = all_match and matches
                    table_reports[spec.name] = {
                        **source_counts,
                        "target_rows": target_count,
                        "records_match": matches,
                        "source_sha256": source_hash,
                    }
                runtime = _runtime_contract_checks(connection, now_epoch)
                users_count, users_hash = _users_digest_source(source)
                target_users_count, target_users_hash = _users_digest_target(connection)
                users_match = users_count == target_users_count and users_hash == target_users_hash
                bootstrap_match = _verify_bootstrap_marker(connection, source_marker)
                if not all_match or not users_match or not bootstrap_match or not all(runtime.values()):
                    raise AccountStateMigrationError("PG-4.3–PG-4.6 reconciliation or runtime acceptance failed; the transaction will be rolled back.")

                report["tables"] = table_reports
                report["runtime_acceptance"] = runtime
                report["integrity_reference"] = {
                    "snapshot_cutoff_epoch": now_epoch,
                    "users": {"rows": users_count, "source_sha256": users_hash},
                    "tables": {
                        name: {
                            "source_rows": int(values["source_rows"]),
                            "eligible_rows": int(values["eligible_rows"]),
                            "intentionally_excluded_rows": int(values["intentionally_excluded_rows"]),
                            "source_sha256": str(values["source_sha256"]),
                        }
                        for name, values in table_reports.items()
                    },
                }
                report["reconciliation"] = {
                    "users_match": users_match,
                    "bootstrap_marker_match": bootstrap_match,
                    "all_account_state_tables_match": all_match,
                    "join_request_identity_sequence_reset": True,
                }
                report["subphases"] = {
                    "PG-4.3": {"status": "passed", "tables": ["join_requests"]},
                    "PG-4.4": {"status": "passed", "tables": ["user_settings", "privacy_exceptions"]},
                    "PG-4.5": {"status": "passed", "tables": ["sessions", "login_challenges"]},
                    "PG-4.6": {"status": "data_contracts_passed", "runtime_acceptance": runtime},
                }
                connection.commit()
                transaction_open = False
                committed = True
                report["writes_performed"] = True
                report["status"] = "passed"

                # Verify persistence using a fresh read-only connection after commit.
                connection.close()
                connection = backend.connect()
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute("SET LOCAL ROLE xaciona_owner")
                connection.execute("SET LOCAL search_path TO xaciona")
                _target_identity(connection, settings.postgres_database, expected_read_only=True)
                backend.validate_application_schema(connection)
                persisted_tables, persisted_match = _verify_table_digests(source, connection, now_epoch)
                persisted_runtime = _runtime_contract_checks(connection, now_epoch)
                persisted_users_count, persisted_users_hash = _users_digest_target(connection)
                report["post_commit_verification"] = {
                    "tables_match": persisted_match,
                    "users_match": persisted_users_count == users_count and persisted_users_hash == users_hash,
                    "runtime_acceptance_passed": all(persisted_runtime.values()),
                }
                if not persisted_match or not report["post_commit_verification"]["users_match"] or not all(persisted_runtime.values()):
                    report["status"] = "blocked_after_commit"
                    report["issues"].append({
                        "severity": "error",
                        "code": "post_commit_verification_failed",
                        "message": "Data was committed, but fresh-connection verification did not pass. Run verify-only and do not reapply.",
                    })
                else:
                    report["tables"] = persisted_tables
                    report["runtime_acceptance"] = persisted_runtime
                connection.rollback()
                transaction_open = False

        report["cutover_authorized"] = False
        report["sqlite_source_modified"] = False
        report["writes_performed"] = bool(apply and committed)
        report["redis"] = {"authoritative": False, "migration_uses_redis": False}
        return report
    except AccountStateMigrationError:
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
        raise AccountStateMigrationError(
            f"PG-4.3–PG-4.6 migration failed ({type(exc).__name__}). No production cutover was authorized."
        ) from exc
    finally:
        source.rollback()
        source.close()
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
        backend.close()

