"""PG-4.2 atomic migration of core user/authentication records.

SQLite is opened read-only under one consistent read transaction. PostgreSQL is
restricted to a disposable xaciona_pg42_* target and the xaciona_migrator role.
The only application records copied by this subphase are users and the single
security_state.bootstrap_completed marker needed to preserve first-admin setup
protection. Join requests, preferences, sessions, challenges and Layer 4–7
records remain owned by their later PG-4/PG-7 subphases.

Reports contain counts and boolean reconciliation results only. No usernames,
password hashes, encrypted TOTP payloads, decrypted TOTP seeds, tokens, IPs,
user agents, or avatar bytes are emitted.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from .exclusive_publication import publish_exclusive

from .pg4_preflight import _open_source, run_preflight

PHASE = "PG-4.2"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
USER_COLUMNS: tuple[str, ...] = (
    "id", "username", "display_name", "bio", "avatar_mime", "avatar_blob",
    "password_hash", "is_admin", "is_active", "created_at",
    "username_updated_at", "deactivated_until", "totp_enabled",
    "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter",
)
TARGET_TABLES_MUST_BE_EMPTY: tuple[str, ...] = (
    "groups", "join_requests", "login_challenges", "sessions", "members",
    "conversation_user_state", "group_member_events", "blocked_users",
    "user_settings", "privacy_exceptions", "files", "messages",
    "message_reactions", "message_stars", "message_reports",
    "message_user_deletions", "message_user_hidden", "polls", "poll_options",
    "poll_votes", "uploads", "file_upload_approval_requests",
    "rate_limit_buckets", "security_events", "totp_recovery_codes",
    "security_verification_grants", "security_audit_events",
    "security_audit_checkpoints", "security_audit_chain_state",
    "security_audit_alerts", "server_settings",
)
INSERT_USERS_SQL = (
    "INSERT INTO xaciona.users (" + ",".join(USER_COLUMNS) + ") VALUES ("
    + ",".join("?" for _ in USER_COLUMNS) + ")"
)


class MigrationError(RuntimeError):
    """Sanitized PG-4.2 failure that is safe to display to an operator."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _reject_unsafe_path(path: Path, label: str) -> Path:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise MigrationError(f"{label} is unavailable.") from exc
    if stat.S_ISLNK(metadata.st_mode) or (int(getattr(metadata, "st_file_attributes", 0)) & 0x400):
        raise MigrationError(f"{label} must not be a symbolic link or reparse point.")
    if not stat.S_ISREG(metadata.st_mode):
        raise MigrationError(f"{label} must be a regular file.")
    return path.resolve(strict=True)


def _load_preflight_report(
    report_path: Path,
    *,
    source_path: Path,
    target_database: str,
    now_epoch: int | None = None,
) -> Mapping[str, Any]:
    path = _reject_unsafe_path(report_path, "PG-4.1 acceptance report")
    if path.stat().st_size > 2_000_000:
        raise MigrationError("PG-4.1 acceptance report exceeds the permitted size.")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MigrationError("PG-4.1 acceptance report is not valid readable JSON.") from exc

    accepted_statuses = {"passed"}
    if not isinstance(report, dict) or report.get("phase") != "PG-4.1":
        raise MigrationError("A valid PG-4.1 preflight report is required before PG-4.2.")
    if report.get("status") not in accepted_statuses:
        raise MigrationError("PG-4.1 is not accepted; resolve its blockers/warnings before PG-4.2.")
    if report.get("writes_performed") is not False or report.get("cutover_authorized") is not False:
        raise MigrationError("PG-4.1 report does not satisfy the read-only/no-cutover contract.")
    source = report.get("source") or {}
    if source.get("backend") != "sqlite" or source.get("read_only") is not True:
        raise MigrationError("PG-4.1 did not certify a read-only SQLite source.")
    if source.get("file_name") != source_path.name or source.get("snapshot_started") is not True:
        raise MigrationError("PG-4.1 report does not match the selected SQLite source file.")

    source_preflight = report.get("source_preflight") or {}
    target = report.get("postgresql_target") or {}
    if source_preflight.get("status") not in accepted_statuses:
        raise MigrationError("The PG-4.1 SQLite source preflight must have an accepted passed status.")
    if target.get("status") != "passed" or target.get("role") != "xaciona_app":
        raise MigrationError("PG-4.1 must confirm the isolated PostgreSQL target with xaciona_app.")
    if target.get("database") != target_database or target.get("transaction_read_only") is not True:
        raise MigrationError("PG-4.1 acceptance report is for a different PostgreSQL target.")
    schema = target.get("schema") or {}
    if schema.get("valid") is not True:
        raise MigrationError("PG-4.1 did not confirm the complete PostgreSQL application schema.")

    generated = report.get("generated_at")
    try:
        generated_dt = datetime.fromisoformat(str(generated).replace("Z", "+00:00"))
        if generated_dt.tzinfo is None:
            raise ValueError("naive timestamp")
        age = (int(time.time()) if now_epoch is None else int(now_epoch)) - int(generated_dt.timestamp())
    except (TypeError, ValueError, OverflowError) as exc:
        raise MigrationError("PG-4.1 report timestamp is missing or invalid.") from exc
    if age < -300 or age > 24 * 60 * 60:
        raise MigrationError("PG-4.1 report must be no more than 24 hours old; rerun preflight.")

    inventory = source_preflight.get("inventory") or {}
    users = inventory.get("users") or {}
    if not isinstance(users.get("total"), int) or users["total"] < 0:
        raise MigrationError("PG-4.1 report does not contain a valid user inventory count.")
    return report


def _hash_value(digest: Any, value: Any) -> None:
    """Feed one typed, length-delimited database value into a reconciliation hash."""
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


def _normalized_record(record: Sequence[Any]) -> tuple[Any, ...]:
    return tuple(value.tobytes() if isinstance(value, memoryview) else bytes(value)
                 if isinstance(value, bytearray) else value for value in record)


def _inspect_current_source(source_path: Path, totp_key_path: Path | None) -> Mapping[str, Any]:
    current = run_preflight(
        sqlite_path=source_path,
        totp_key_path=totp_key_path,
        check_postgresql=False,
    )
    source_report = current.get("source_preflight") or {}
    if current.get("status") != "passed" or source_report.get("status") != "passed":
        raise MigrationError("The current SQLite source no longer passes PG-4.1 checks; no import was started.")
    return source_report


def _source_bootstrap_marker(source: sqlite3.Connection) -> tuple[str, int] | None:
    row = source.execute(
        "SELECT value, updated_at FROM security_state WHERE key='bootstrap_completed'"
    ).fetchone()
    if row is None:
        return None
    return str(row["value"]), int(row["updated_at"])


def _target_identity(connection: Any, target_database: str) -> Mapping[str, Any]:
    row = connection.execute(
        "SELECT current_database() AS database_name, session_user AS session_role, "
        "current_user AS effective_role, current_setting('transaction_read_only') AS read_only"
    ).fetchone()
    if row is None:
        raise MigrationError("PostgreSQL did not return the connected role identity.")
    identity = {key: row[key] for key in ("database_name", "session_role", "effective_role", "read_only")}
    if identity["database_name"] != target_database:
        raise MigrationError("Connected PostgreSQL database does not match the explicitly selected target.")
    if identity["session_role"] != "xaciona_migrator" or identity["effective_role"] != "xaciona_owner":
        raise MigrationError("PG-4.2 requires xaciona_migrator with transaction-local SET ROLE xaciona_owner.")
    return identity


def _assert_target_is_clean(connection: Any, source_marker: tuple[str, int] | None, *, allow_users: bool) -> None:
    """Reject a reused PG-4.2 DB containing records owned by other phases."""
    for table in TARGET_TABLES_MUST_BE_EMPTY:
        count = int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])
        if count:
            raise MigrationError("PostgreSQL target is not a clean PG-4.2 staging database; another phase's records are present.")
    if not allow_users:
        count = int(connection.execute("SELECT COUNT(*) FROM xaciona.users").fetchone()[0])
        if count:
            raise MigrationError("PG-4.2 import requires an empty users table; use --verify-only for reconciliation.")

    rows = connection.execute(
        "SELECT key,value,updated_at FROM xaciona.security_state ORDER BY key"
    ).fetchall()
    if source_marker is None:
        if rows:
            raise MigrationError("PostgreSQL security state contains records not present in the SQLite source.")
    elif len(rows) > 1 or (rows and (
        str(rows[0]["key"]) != "bootstrap_completed"
        or str(rows[0]["value"]) != source_marker[0]
        or int(rows[0]["updated_at"]) != source_marker[1]
    )):
        raise MigrationError("PostgreSQL security state conflicts with the SQLite bootstrap marker or contains out-of-phase records.")


def _target_users_digest(connection: Any) -> tuple[int, str]:
    columns = ",".join(USER_COLUMNS)
    cursor = connection.execute(f"SELECT {columns} FROM xaciona.users ORDER BY id")
    digest = hashlib.sha256()
    count = 0
    for row in cursor:
        _hash_record(digest, _normalized_record(tuple(row)))
        count += 1
    return count, digest.hexdigest()


def _set_users_identity_sequence(connection: Any) -> None:
    connection.execute(
        "SELECT setval(pg_get_serial_sequence('xaciona.users','id'), "
        "COALESCE(MAX(id), 1), COUNT(*) > 0) FROM xaciona.users"
    )


def _read_source_and_import(
    source: sqlite3.Connection,
    target: Any,
) -> tuple[int, str]:
    columns = ",".join(USER_COLUMNS)
    cursor = source.execute(f"SELECT {columns} FROM users ORDER BY id")
    digest = hashlib.sha256()
    count = 0
    records: list[tuple[Any, ...]] = []
    batch_bytes = 0
    while True:
        row = cursor.fetchone()
        if row is None:
            break
        record = _normalized_record(tuple(row[column] for column in USER_COLUMNS))
        _hash_record(digest, record)
        records.append(record)
        count += 1
        batch_bytes += sum(len(value) for value in record if isinstance(value, bytes))
        # Bound batch memory even when avatar blobs are large. A single source
        # record is handled alone if it exceeds the budget.
        if len(records) >= 100 or batch_bytes >= 4 * 1024 * 1024:
            target.executemany(INSERT_USERS_SQL, records)
            records.clear()
            batch_bytes = 0
    if records:
        target.executemany(INSERT_USERS_SQL, records)
    return count, digest.hexdigest()


def _bootstrap_target_state(connection: Any, marker: tuple[str, int] | None, *, apply: bool) -> bool:
    if marker is None:
        existing = connection.execute(
            "SELECT value,updated_at FROM xaciona.security_state WHERE key=?", ("bootstrap_completed",)
        ).fetchone()
        if existing is not None:
            raise MigrationError("Target bootstrap marker exists but the SQLite source has no matching marker.")
        return True

    existing = connection.execute(
        "SELECT value,updated_at FROM xaciona.security_state WHERE key=?", ("bootstrap_completed",)
    ).fetchone()
    if existing is not None and (
        str(existing["value"]) != marker[0] or int(existing["updated_at"]) != marker[1]
    ):
        raise MigrationError("Target bootstrap marker conflicts with the SQLite source; refusing to overwrite it.")
    if existing is None and apply:
        connection.execute(
            "INSERT INTO xaciona.security_state (key,value,updated_at) VALUES (?,?,?)",
            ("bootstrap_completed", marker[0], marker[1]),
        )
    return True


def run_pg42_migration(
    *,
    sqlite_path: Path,
    totp_key_path: Path | None,
    preflight_report_path: Path,
    report_path: Path,
    apply: bool = False,
    verify_only: bool = False,
) -> dict[str, Any]:
    """Dry-run, atomically import users, or verify an already imported user set."""
    if apply and verify_only:
        raise MigrationError("Choose either --apply or --verify-only, not both.")
    settings = load_database_settings()
    if not TARGET_DATABASE_RE.fullmatch(settings.postgres_database):
        raise MigrationError("PG-4.2 target must be an isolated database named xaciona_pg42_<suffix>.")

    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator":
        raise MigrationError("PG-4.2 must connect to PostgreSQL using xaciona_migrator credentials.")
    if not settings.postgres_host or not settings.postgres_password:
        raise MigrationError("PostgreSQL host and protected migrator credential must be configured.")
    target_database = settings.postgres_database
    source_path = _reject_unsafe_path(sqlite_path, "SQLite source database")

    accepted = _load_preflight_report(
        preflight_report_path,
        source_path=source_path,
        target_database=target_database,
    )
    current_source = _inspect_current_source(source_path, totp_key_path)
    expected_users = int((accepted["source_preflight"]["inventory"]["users"])["total"])
    current_users = int((current_source["inventory"]["users"])["total"])
    if current_users != expected_users:
        raise MigrationError("SQLite user count changed after PG-4.1; rerun preflight against the current source.")

    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "generated_at": _utc_now(),
        "status": "blocked",
        "mode": "verify_only" if verify_only else ("apply" if apply else "dry_run"),
        "source": {"backend": "sqlite", "file_name": source_path.name, "read_only": True},
        "target": {"backend": "postgresql", "database": target_database, "session_role": "xaciona_migrator"},
        "tables": {"users": {"source_rows": current_users, "target_rows_before": None, "target_rows_after": None}},
        "reconciliation": {"users_match": False, "bootstrap_marker_match": False, "identity_sequence_reset": False},
        "writes_performed": False,
        "sqlite_source_modified": False,
        "cutover_authorized": False,
        "redis": {"migration_uses_redis": False, "runtime_auth_service": "optional", "authoritative": False},
        "issues": [],
    }

    source = _open_source(source_path)
    backend = PostgreSQLBackend(settings)
    connection = None
    transaction_open = False
    try:
        source_marker = _source_bootstrap_marker(source)
        connection = backend.connect()
        # Psycopg starts an implicit transaction on the first SQL statement.
        # Set its mode as that first statement; issuing BEGIN READ ONLY from a
        # non-autocommit Psycopg connection can otherwise nest inside an already
        # implicit transaction and fail to enforce read-only semantics.
        transaction_open = True
        if not apply:
            connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL ROLE xaciona_owner")
        connection.execute("SET LOCAL search_path TO xaciona")
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_database()), 42042)")
        identity = _target_identity(connection, target_database)
        expected_read_only = "off" if apply else "on"
        if str(identity["read_only"]).lower() != expected_read_only:
            raise MigrationError("PostgreSQL transaction mode does not match the requested PG-4.2 operation.")
        backend.validate_application_schema(connection)
        _assert_target_is_clean(connection, source_marker, allow_users=verify_only)

        target_before = int(connection.execute("SELECT COUNT(*) FROM xaciona.users").fetchone()[0])
        report["tables"]["users"]["target_rows_before"] = target_before
        if not verify_only and target_before != 0:
            raise MigrationError("PG-4.2 import requires an empty xaciona.users target table; use --verify-only for reconciliation.")
        _bootstrap_target_state(connection, source_marker, apply=False)

        if verify_only:
            source_digest = hashlib.sha256()
            source_cursor = source.execute("SELECT " + ",".join(USER_COLUMNS) + " FROM users ORDER BY id")
            source_count = 0
            for row in source_cursor:
                _hash_record(source_digest, _normalized_record(tuple(row[column] for column in USER_COLUMNS)))
                source_count += 1
            target_count, target_digest = _target_users_digest(connection)
            users_match = source_count == target_count and source_digest.hexdigest() == target_digest
            marker_row = connection.execute(
                "SELECT value,updated_at FROM xaciona.security_state WHERE key=?", ("bootstrap_completed",)
            ).fetchone()
            bootstrap_match = (source_marker is None and marker_row is None) or (
                source_marker is not None and marker_row is not None
                and str(marker_row["value"]) == source_marker[0]
                and int(marker_row["updated_at"]) == source_marker[1]
            )
            report["tables"]["users"]["target_rows_after"] = target_count
            report["reconciliation"] = {
                "users_match": users_match,
                "bootstrap_marker_match": bootstrap_match,
                "identity_sequence_reset": None,
            }
            report["status"] = "passed" if users_match and bootstrap_match else "blocked"
        elif not apply:
            source_count = int(source.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            _bootstrap_target_state(connection, source_marker, apply=False)
            report["tables"]["users"]["target_rows_after"] = target_before
            report["reconciliation"] = {
                "users_match": source_count == target_before == 0,
                "bootstrap_marker_match": True,
                "identity_sequence_reset": None,
            }
            report["status"] = "ready_for_apply" if source_count == current_users else "blocked"
        else:
            # All target inserts, bootstrap-marker copy and sequence alignment are
            # inside one PostgreSQL transaction. Any failure rolls back the full batch.
            source_count, source_digest = _read_source_and_import(source, connection)
            if source_count != expected_users:
                raise MigrationError("SQLite user inventory changed during the import snapshot.")
            _bootstrap_target_state(connection, source_marker, apply=True)
            _set_users_identity_sequence(connection)
            target_count, target_digest = _target_users_digest(connection)
            users_match = source_count == target_count and source_digest == target_digest
            marker_row = connection.execute(
                "SELECT value,updated_at FROM xaciona.security_state WHERE key=?", ("bootstrap_completed",)
            ).fetchone()
            bootstrap_match = (source_marker is None and marker_row is None) or (
                source_marker is not None and marker_row is not None
                and str(marker_row["value"]) == source_marker[0]
                and int(marker_row["updated_at"]) == source_marker[1]
            )
            if not users_match or not bootstrap_match:
                raise MigrationError("PostgreSQL user reconciliation failed; the transaction will be rolled back.")
            report["tables"]["users"]["target_rows_after"] = target_count
            report["reconciliation"] = {
                "users_match": True,
                "bootstrap_marker_match": True,
                "identity_sequence_reset": True,
            }
            report["status"] = "passed"
            report["writes_performed"] = True

        connection.rollback() if not apply or verify_only else connection.commit()
        transaction_open = False
    except MigrationError:
        if connection is not None and transaction_open:
            try:
                connection.rollback()
            except Exception:
                pass
        raise
    except Exception as exc:
        if connection is not None and transaction_open:
            try:
                connection.rollback()
            except Exception:
                pass
        # Do not expose driver diagnostics, SQL parameters or server details.
        raise MigrationError(f"PG-4.2 failed safely ({type(exc).__name__}); the target transaction was rolled back where possible.") from exc
    finally:
        try:
            source.rollback()
        except sqlite3.Error:
            pass
        source.close()
        if connection is not None:
            connection.close()
        backend.close()

    report["sqlite_source_modified"] = False
    report["cutover_authorized"] = False
    _write_report(report_path, report)
    return report


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise MigrationError("The PG-4.2 report destination already exists; choose a new filename.")
    temporary = destination.with_name(destination.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise MigrationError("A partial PG-4.2 report already exists; inspect it before retrying.")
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
        raise MigrationError("PG-4.2 report destination was created concurrently; no report was overwritten.") from exc
    except OSError as exc:
        raise MigrationError("PG-4.2 report could not be written securely.") from exc
    finally:
        try:
            if created:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass
