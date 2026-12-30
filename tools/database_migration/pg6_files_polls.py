"""PG-6.1--PG-6.6 secure migration of file metadata/blobs, upload workflows and polls.

SQLite is opened read-only and held in one snapshot. PostgreSQL is accessed as
xaciona_migrator with SET LOCAL ROLE xaciona_owner. Blob bytes are streamed to
private staging storage before their metadata transaction is committed. Redis is
not used. Production cutover is never authorized by this migration.
"""
from __future__ import annotations
from .exclusive_publication import publish_exclusive

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import quote

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend

PHASE = "PG-6.1-6.6"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
BLOB_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
COPY_CHUNK_BYTES = 4 * 1024 * 1024
MAX_REPORT_BYTES = 5_000_000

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
    TableSpec("files", ("id", "group_id", "uploader_id", "name", "size", "mime", "created_at"), ("id",)),
    TableSpec("uploads", ("id", "user_id", "group_id", "name", "size", "received", "created_at"), ("id",)),
    TableSpec("file_upload_approval_requests", (
        "id", "user_id", "group_id", "name", "size", "extension", "declared_mime",
        "reason_code", "reason", "status", "created_at", "request_expires_at",
        "decided_at", "decided_by_user_id", "decision_note", "upload_expires_at",
        "consumed_at", "upload_id",
    ), ("id",)),
    TableSpec("polls", ("id", "message_id", "question", "allow_multiple", "anonymous_vote", "created_at"), ("id",)),
    TableSpec("poll_options", ("id", "poll_id", "label", "position"), ("id",)),
    TableSpec("poll_votes", ("poll_id", "option_id", "user_id", "created_at"), ("poll_id", "option_id", "user_id")),
)
TABLE_BY_NAME = {spec.name: spec for spec in TABLE_SPECS}
PG6_TABLES = tuple(spec.name for spec in TABLE_SPECS)
PG6_IDENTITY_TABLES = ("polls", "poll_options")
PG5_REQUIRED_TABLES = (
    "groups", "members", "conversation_user_state", "group_member_events", "blocked_users",
    "messages", "message_reactions", "message_stars", "message_reports",
    "message_user_deletions", "message_user_hidden",
)
RUNTIME_PRIVILEGES = ("files", "uploads", "file_upload_approval_requests", "polls", "poll_options", "poll_votes")
APP_FORBIDDEN_TABLES = (
    "security_events", "security_audit_events", "security_audit_checkpoints",
    "security_audit_chain_state", "security_audit_alerts", "xaciona_schema_migrations",
)

class PG6MigrationError(RuntimeError):
    """Sanitized PG-6 failure safe to show in operator output."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_regular_file(path: Path, label: str) -> Path:
    _reject_reparse_components(path, label)
    try:
        info = path.lstat()
    except OSError as exc:
        raise PG6MigrationError(f"{label} is unavailable.") from exc
    if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
        raise PG6MigrationError(f"{label} must not be a symbolic link or Windows reparse point.")
    if not stat.S_ISREG(info.st_mode):
        raise PG6MigrationError(f"{label} must be a regular file.")
    return path.resolve(strict=True)


def _reject_reparse_components(path: Path, label: str) -> None:
    """Reject symlinks/junctions in every existing path component."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    components = [absolute, *absolute.parents]
    for component in reversed(components):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise PG6MigrationError(f"{label} path could not be inspected safely.") from exc
        if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
            raise PG6MigrationError(f"{label} contains a symbolic link or Windows reparse point.")


def _safe_directory(path: Path, label: str, *, must_exist: bool = True) -> Path:
    absolute = Path(os.path.abspath(os.fspath(path)))
    _reject_reparse_components(absolute, label)
    if not absolute.exists():
        if must_exist:
            raise PG6MigrationError(f"{label} is unavailable.")
        return absolute
    try:
        info = absolute.lstat()
    except OSError as exc:
        raise PG6MigrationError(f"{label} is unavailable.") from exc
    if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
        raise PG6MigrationError(f"{label} must not be a symbolic link or Windows reparse point.")
    if not stat.S_ISDIR(info.st_mode):
        raise PG6MigrationError(f"{label} must be a directory.")
    return absolute.resolve(strict=True)


def _assert_disjoint_storage(source_dirs: Sequence[Path], target_dirs: Sequence[Path]) -> None:
    src = [p.resolve(strict=True) for p in source_dirs]
    tgt = [p.resolve(strict=False) for p in target_dirs]
    for index, left in enumerate(tgt):
        for right in tgt[index + 1:]:
            if left == right or left in right.parents or right in left.parents:
                raise PG6MigrationError("Destination file and temporary-upload storage roots must be separate.")
    for left in src:
        for right in tgt:
            if left == right or left in right.parents or right in left.parents:
                raise PG6MigrationError("Source and destination storage roots must be separate and non-overlapping.")


def _readonly_uri(path: Path) -> str:
    return f"file:{quote(path.resolve(strict=True).as_posix(), safe='/:')}?mode=ro"


def open_source_readonly(path: Path) -> sqlite3.Connection:
    safe = _safe_regular_file(path, "SQLite source database")
    try:
        connection = sqlite3.connect(_readonly_uri(safe), uri=True, timeout=30.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        if int(connection.execute("PRAGMA query_only").fetchone()[0]) != 1:
            connection.close()
            raise PG6MigrationError("SQLite read-only enforcement could not be confirmed.")
        connection.execute("BEGIN")
        return connection
    except PG6MigrationError:
        raise
    except sqlite3.Error as exc:
        raise PG6MigrationError("SQLite source could not be opened in a read-only snapshot.") from exc


def _normalize(value: Any) -> Any:
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, bytearray):
        return bytes(value)
    return value


def _hash_value(digest: Any, value: Any) -> None:
    value = _normalize(value)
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


def _table_digest(connection: Any, spec: TableSpec, *, schema: str | None = None) -> tuple[int, str]:
    digest = hashlib.sha256()
    count = 0
    prefix = f"{schema}." if schema else ""
    for row in connection.execute(f"SELECT {spec.columns_sql} FROM {prefix}{spec.name} ORDER BY {spec.order_sql}"):
        _hash_record(digest, tuple(row[column] for column in spec.columns))
        count += 1
    return count, digest.hexdigest()


def _table_columns(source: sqlite3.Connection, table: str) -> set[str]:
    if table not in TABLE_BY_NAME:
        raise PG6MigrationError("Internal PG-6 table allowlist validation failed.")
    return {str(row["name"]) for row in source.execute(f'PRAGMA table_info("{table}")')}


def _open_regular_nofollow(path: Path):
    _reject_reparse_components(path, "Storage object")
    try:
        before = path.lstat()
    except OSError as exc:
        raise PG6MigrationError("A storage object is unavailable.") from exc
    if stat.S_ISLNK(before.st_mode) or (int(getattr(before, "st_file_attributes", 0)) & 0x400) or not stat.S_ISREG(before.st_mode):
        raise PG6MigrationError("A storage object is not a regular non-reparse file.")
    flags = os.O_RDONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or (int(getattr(metadata, "st_file_attributes", 0)) & 0x400):
            raise PG6MigrationError("A storage object is not a regular file.")
        return os.fdopen(descriptor, "rb", buffering=0)
    except BaseException:
        os.close(descriptor)
        raise


def _file_sha256(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    with _open_regular_nofollow(path) as stream:
        while True:
            chunk = stream.read(COPY_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return total, digest.hexdigest()


def _safe_blob_path(directory: Path, blob_id: str, *, label: str) -> Path:
    if not BLOB_ID_RE.fullmatch(blob_id):
        raise PG6MigrationError(f"{label} contains an identifier that is not a safe opaque file key.")
    candidate = directory / blob_id
    try:
        info = candidate.lstat()
    except OSError as exc:
        raise PG6MigrationError(f"{label} is missing one or more stored objects.") from exc
    if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
        raise PG6MigrationError(f"{label} contains a symbolic link or Windows reparse point.")
    if not stat.S_ISREG(info.st_mode):
        raise PG6MigrationError(f"{label} entries must be regular files.")
    return candidate


def _blob_inventory(
    source: sqlite3.Connection,
    files_dir: Path,
    temp_dir: Path,
    *,
    metadata_only: bool = False,
) -> dict[str, Any]:
    """Inventory attachment/upload storage.

    In metadata-only mode the files table is migrated but legacy file payloads
    are deliberately not read or copied. Existing/missing file paths are
    inspected with lstat only; active upload fragments remain strict because
    their received-byte offsets cannot be resumed safely without the bytes.
    """
    file_digest = hashlib.sha256()
    temp_digest = hashlib.sha256()
    file_count = 0
    file_bytes = 0
    temp_count = 0
    temp_bytes = 0
    file_hashes: dict[str, tuple[int, str]] = {}
    temp_hashes: dict[str, tuple[int, str]] = {}
    known_file_ids: set[str] = set()
    missing_file_ids: list[str] = []
    present_file_ids: list[str] = []
    size_mismatch_file_ids: list[str] = []
    metadata_file_bytes = 0

    for row in source.execute("SELECT id,size FROM files ORDER BY id"):
        key = str(row["id"])
        if not BLOB_ID_RE.fullmatch(key):
            raise PG6MigrationError("A file record has an unsafe storage identifier; no storage path was accessed.")
        expected = int(row["size"])
        known_file_ids.add(key)
        metadata_file_bytes += expected
        path = files_dir / key

        if metadata_only:
            # Do not open/read legacy attachment content in metadata-only mode.
            # lstat is sufficient to distinguish absent objects from unsafe paths.
            try:
                info = path.lstat()
            except FileNotFoundError:
                missing_file_ids.append(key)
                continue
            except OSError as exc:
                raise PG6MigrationError("Source file storage could not be inspected safely.") from exc
            if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
                raise PG6MigrationError("Source file storage contains a symbolic link or Windows reparse point.")
            if not stat.S_ISREG(info.st_mode):
                raise PG6MigrationError("Source file storage entries must be regular files.")
            present_file_ids.append(key)
            if int(info.st_size) != expected:
                size_mismatch_file_ids.append(key)
            continue

        path = _safe_blob_path(files_dir, key, label="Source file storage")
        size, sha = _file_sha256(path)
        if size != expected:
            raise PG6MigrationError("A source file's stored byte length does not match its PostgreSQL/SQLite metadata.")
        file_hashes[key] = (size, sha)
        _hash_record(file_digest, (key, size, sha))
        file_count += 1
        file_bytes += size

    for row in source.execute("SELECT id,size,received FROM uploads ORDER BY id"):
        key = str(row["id"])
        if not BLOB_ID_RE.fullmatch(key):
            raise PG6MigrationError("An active upload has an unsafe storage identifier; no storage path was accessed.")
        path = _safe_blob_path(temp_dir, key, label="Source temporary upload storage")
        size, sha = _file_sha256(path)
        declared_size, received = int(row["size"]), int(row["received"])
        if received < 0 or received > declared_size or size != received:
            raise PG6MigrationError("An active upload's received byte count does not match its stored partial contents.")
        temp_hashes[key] = (size, sha)
        _hash_record(temp_digest, (key, size, sha))
        temp_count += 1
        temp_bytes += size

    known_temps = set(temp_hashes)
    orphan_files = orphan_temps = 0
    unsafe_unreferenced = 0
    for entry in files_dir.iterdir():
        try:
            info = entry.lstat()
            if entry.name not in known_file_ids:
                if stat.S_ISREG(info.st_mode):
                    orphan_files += 1
                elif stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
                    unsafe_unreferenced += 1
                else:
                    unsafe_unreferenced += 1
            elif stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400) or not stat.S_ISREG(info.st_mode):
                unsafe_unreferenced += 1
        except OSError:
            unsafe_unreferenced += 1
    for entry in temp_dir.iterdir():
        try:
            info = entry.lstat()
            if entry.name not in known_temps:
                if stat.S_ISREG(info.st_mode):
                    orphan_temps += 1
                elif stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
                    unsafe_unreferenced += 1
                else:
                    unsafe_unreferenced += 1
        except OSError:
            unsafe_unreferenced += 1
    if unsafe_unreferenced:
        raise PG6MigrationError("Storage contains unreadable or unsafe unreferenced entries; inspect storage before migration.")

    return {
        # These are the content objects actually selected for transfer. In
        # metadata-only mode the expected target inventory is intentionally empty.
        "files": {"rows": file_count, "total_bytes": file_bytes, "sha256": file_digest.hexdigest()},
        "active_upload_blobs": {"rows": temp_count, "total_bytes": temp_bytes, "sha256": temp_digest.hexdigest()},
        "file_blob_policy": {
            "mode": "metadata_only" if metadata_only else "copy_and_verify",
            "file_metadata_rows": len(known_file_ids),
            "metadata_declared_bytes": metadata_file_bytes,
            "source_objects_present_not_copied": len(present_file_ids) if metadata_only else 0,
            "source_objects_missing_not_copied": len(missing_file_ids) if metadata_only else 0,
            "source_objects_size_mismatch_not_copied": len(size_mismatch_file_ids) if metadata_only else 0,
            "legacy_file_payloads_transferred": 0 if metadata_only else file_count,
            "missing_file_ids": sorted(missing_file_ids) if metadata_only else [],
            "size_mismatch_file_ids": sorted(size_mismatch_file_ids) if metadata_only else [],
        },
        "orphan_file_objects_not_migrated": orphan_files,
        "orphan_temporary_objects_not_migrated": orphan_temps,
        "_known_file_ids": known_file_ids,
        "_file_hashes": file_hashes,
        "_temp_hashes": temp_hashes,
    }


def _validate_source_semantics(source: sqlite3.Connection) -> dict[str, int]:
    checks = {
        "invalid_file_sizes": int(source.execute("SELECT COUNT(*) FROM files WHERE size < 0").fetchone()[0]),
        "invalid_upload_sizes": int(source.execute("SELECT COUNT(*) FROM uploads WHERE size < 0 OR received < 0 OR received > size").fetchone()[0]),
        "invalid_approval_statuses": int(source.execute("SELECT COUNT(*) FROM file_upload_approval_requests WHERE status NOT IN ('pending','approved','rejected','expired','consumed')").fetchone()[0]),
        "invalid_poll_flags": int(source.execute("SELECT COUNT(*) FROM polls WHERE allow_multiple NOT IN (0,1) OR anonymous_vote NOT IN (0,1)").fetchone()[0]),
        "polls_with_missing_message": int(source.execute("SELECT COUNT(*) FROM polls p LEFT JOIN messages m ON m.id=p.message_id WHERE m.id IS NULL").fetchone()[0]),
        "options_with_missing_poll": int(source.execute("SELECT COUNT(*) FROM poll_options o LEFT JOIN polls p ON p.id=o.poll_id WHERE p.id IS NULL").fetchone()[0]),
        "votes_with_missing_option": int(source.execute("SELECT COUNT(*) FROM poll_votes v LEFT JOIN poll_options o ON o.id=v.option_id AND o.poll_id=v.poll_id WHERE o.id IS NULL").fetchone()[0]),
        "votes_with_missing_user": int(source.execute("SELECT COUNT(*) FROM poll_votes v LEFT JOIN users u ON u.id=v.user_id WHERE u.id IS NULL").fetchone()[0]),
        "single_choice_polls_with_multiple_votes": int(source.execute(
            "SELECT COUNT(*) FROM (SELECT p.id,v.user_id FROM polls p JOIN poll_votes v ON v.poll_id=p.id "
            "WHERE p.allow_multiple=0 GROUP BY p.id,v.user_id HAVING COUNT(*)>1) q"
        ).fetchone()[0]),
    }
    return checks


def _digest_source(source: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for spec in TABLE_SPECS:
        count, sha = _table_digest(source, spec)
        result[spec.name] = {"rows": count, "sha256": sha}
    return result


def _read_json(path: Path, label: str) -> dict[str, Any]:
    safe = _safe_regular_file(path, label)
    if safe.stat().st_size > MAX_REPORT_BYTES:
        raise PG6MigrationError(f"{label} is unexpectedly large.")
    try:
        payload = json.loads(safe.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PG6MigrationError(f"{label} is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise PG6MigrationError(f"{label} has an invalid structure.")
    return payload


def _validate_pg5_acceptance(data_report_path: Path, runtime_report_path: Path, database: str) -> dict[str, Any]:
    data = _read_json(data_report_path, "PG-5 data verification report")
    runtime = _read_json(runtime_report_path, "PG-5 runtime acceptance report")
    if data.get("phase") != "PG-5.2-5.6" or data.get("status") != "passed" or data.get("target", {}).get("database") != database:
        raise PG6MigrationError("A successful PG-5 data verification report for this staging target is required.")
    if data.get("sqlite_source_modified") is not False or data.get("cutover_authorized") is not False:
        raise PG6MigrationError("The PG-5 data report does not preserve SQLite and no-cutover invariants.")
    if runtime.get("phase") != "PG-5.6" or runtime.get("status") != "passed" or runtime.get("target", {}).get("database") != database:
        raise PG6MigrationError("A successful PG-5.6 runtime acceptance report for this staging target is required.")
    if runtime.get("production_cutover_authorized") is not False:
        raise PG6MigrationError("The PG-5 runtime report violates the no-cutover requirement.")
    tables = ((data.get("integrity_reference") or {}).get("tables") or {})
    missing = [name for name in PG5_REQUIRED_TABLES if name not in tables]
    if missing or "files_dependency" not in tables or "users" not in tables:
        raise PG6MigrationError("The PG-5 verification report is missing required source integrity references.")
    return data


def _target_connect(*, read_only: bool):
    settings = load_database_settings()
    if settings.backend != "postgresql" or not TARGET_DATABASE_RE.fullmatch(settings.postgres_database):
        raise PG6MigrationError("PG-6 requires an isolated xaciona_pg42_* PostgreSQL staging database.")
    if settings.postgres_user != "xaciona_migrator" or not settings.postgres_password:
        raise PG6MigrationError("PG-6 database work must use the protected xaciona_migrator identity.")
    backend = PostgreSQLBackend(settings)
    connection = backend.connect()
    try:
        if read_only:
            connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL ROLE xaciona_owner")
        identity = connection.execute(
            "SELECT current_database() AS database_name,session_user AS session_role,current_user AS effective_role,"
            "current_setting('transaction_read_only') AS read_only"
        ).fetchone()
        expected_readonly = "on" if read_only else "off"
        if (identity is None or identity["database_name"] != settings.postgres_database
                or identity["session_role"] != "xaciona_migrator" or identity["effective_role"] != "xaciona_owner"
                or str(identity["read_only"]).lower() != expected_readonly):
            raise PG6MigrationError("PostgreSQL role identity or transaction mode failed the PG-6 security gate.")
        return settings, backend, connection
    except BaseException:
        try:
            connection.rollback()
        finally:
            connection.close()
            backend.close()
        raise


def _target_table_count(connection: Any, table: str) -> int:
    if table not in {*PG6_TABLES, *PG5_REQUIRED_TABLES}:
        raise PG6MigrationError("Internal PostgreSQL table allowlist validation failed.")
    return int(connection.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])


def _target_digest(connection: Any, spec: TableSpec) -> tuple[int, str]:
    return _table_digest(connection, spec, schema="xaciona")


def _target_pg5_ready(connection: Any, pg5_report: Mapping[str, Any]) -> dict[str, Any]:
    expected = ((pg5_report.get("integrity_reference") or {}).get("tables") or {})
    checks: dict[str, Any] = {}
    from tools.database_migration.pg5_preflight import USER_COLUMNS
    user_spec = TableSpec("users", tuple(USER_COLUMNS), ("id",))
    user_rows, user_digest = _target_digest_pg5(connection, user_spec)
    user_ref = expected.get("users") or {}
    if user_rows != int(user_ref.get("rows", -1)) or user_digest != user_ref.get("sha256"):
        raise PG6MigrationError("The PostgreSQL user/account records no longer match the accepted PG-5/PG-4 snapshot.")
    for table in PG5_REQUIRED_TABLES:
        spec = TableSpec(table, tuple(_pg5_columns(table)), tuple(_pg5_order(table)))
        rows, digest = _target_digest_pg5(connection, spec)
        source_ref = expected.get(table) or {}
        matches = rows == int(source_ref.get("rows", -1)) and digest == source_ref.get("sha256")
        checks[table] = {"rows": rows, "matches_pg5_source": bool(matches)}
        if not matches:
            raise PG6MigrationError("The committed PG-5 PostgreSQL tables do not match their accepted source snapshot.")
    return checks


def _pg5_columns(table: str) -> tuple[str, ...]:
    from tools.database_migration.pg5_preflight import TABLE_BY_NAME
    return TABLE_BY_NAME[table].columns


def _pg5_order(table: str) -> tuple[str, ...]:
    from tools.database_migration.pg5_preflight import TABLE_BY_NAME
    return TABLE_BY_NAME[table].order_by


def _target_digest_pg5(connection: Any, spec: TableSpec) -> tuple[int, str]:
    # A narrow local TableSpec supports the PG-5 schema's own checked allowlist.
    digest = hashlib.sha256()
    count = 0
    for row in connection.execute(f"SELECT {spec.columns_sql} FROM xaciona.{spec.name} ORDER BY {spec.order_sql}"):
        _hash_record(digest, tuple(row[column] for column in spec.columns))
        count += 1
    return count, digest.hexdigest()


def _check_pg6_schema_migration(connection: Any, backend: Any, *, apply: bool,
                               rehearsal_boundary: bool = False) -> dict[str, Any]:
    from app.database.backends.postgresql_migrations import (
        PG6_REQUIRED_INDEXES, POSTGRESQL_MIGRATIONS,
        initialize_postgresql_schema_and_migrations,
        postgresql_migration_status,
    )

    registry = POSTGRESQL_MIGRATIONS[:2] if rehearsal_boundary else POSTGRESQL_MIGRATIONS
    if apply:
        status = initialize_postgresql_schema_and_migrations(connection, backend, migrations=registry)
    else:
        status = postgresql_migration_status(connection, backend, migrations=registry)
    rows = connection.execute(
        "SELECT indexname FROM pg_catalog.pg_indexes WHERE schemaname='xaciona'"
    ).fetchall()
    present = {str(row[0]) for row in rows}
    indexes = {name: name in present for name in PG6_REQUIRED_INDEXES}
    pending_versions = [migration.version for migration in status.pending]
    if apply and (not status.is_up_to_date or not all(indexes.values())):
        raise PG6MigrationError("PG-6 forward-only PostgreSQL workload-index migration did not complete.")
    if not apply and status.is_up_to_date and not all(indexes.values()):
        raise PG6MigrationError("The PostgreSQL migration ledger is current but one or more PG-6 workload indexes are missing.")
    return {
        "current_version": status.current_version,
        "pending_versions": pending_versions,
        "required_indexes": indexes,
        "migration_applied_transactionally": bool(apply),
    }


def _target_preflight(connection: Any, source_digests: Mapping[str, Mapping[str, Any]], pg5_report: Mapping[str, Any], *, verify: bool) -> dict[str, Any]:
    role = connection.execute(
        "SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit,"
        "EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid) AS has_memberships "
        "FROM pg_catalog.pg_roles r WHERE r.rolname='xaciona_app'"
    ).fetchone()
    database_name = connection.execute("SELECT current_database() AS name").fetchone()["name"]
    app_connect = bool(connection.execute(
        "SELECT has_database_privilege('xaciona_app', ?, 'CONNECT')", (database_name,)
    ).fetchone()[0])
    app_temp = bool(connection.execute(
        "SELECT has_database_privilege('xaciona_app', ?, 'TEMP')", (database_name,)
    ).fetchone()[0])
    app_schema_usage = bool(connection.execute(
        "SELECT has_schema_privilege('xaciona_app','xaciona','USAGE')"
    ).fetchone()[0])
    app_schema_create = bool(connection.execute(
        "SELECT has_schema_privilege('xaciona_app','xaciona','CREATE')"
    ).fetchone()[0])
    app_owns_objects = bool(connection.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_catalog.pg_roles r ON r.oid=c.relowner WHERE n.nspname='xaciona' AND r.rolname='xaciona_app')"
    ).fetchone()[0])
    if role is None or not bool(role["rolcanlogin"]) or bool(role["has_memberships"]) or any(
        bool(role[name]) for name in ("rolsuper","rolcreatedb","rolcreaterole","rolreplication","rolbypassrls","rolinherit")
    ) or not app_connect or app_temp or not app_schema_usage or app_schema_create or app_owns_objects:
        raise PG6MigrationError("The xaciona_app role does not satisfy the restricted runtime-role security contract.")
    forbidden_privileges: dict[str, bool] = {}
    for table in APP_FORBIDDEN_TABLES:
        rows = connection.execute(
            "SELECT has_table_privilege('xaciona_app', ?, 'SELECT') OR "
            "has_table_privilege('xaciona_app', ?, 'INSERT') OR "
            "has_table_privilege('xaciona_app', ?, 'UPDATE') OR "
            "has_table_privilege('xaciona_app', ?, 'DELETE') OR "
            "has_table_privilege('xaciona_app', ?, 'TRUNCATE') OR "
            "has_table_privilege('xaciona_app', ?, 'REFERENCES') OR "
            "has_table_privilege('xaciona_app', ?, 'TRIGGER')",
            (f"xaciona.{table}",) * 7,
        ).fetchone()
        forbidden_privileges[table] = bool(rows[0])
    if any(forbidden_privileges.values()):
        raise PG6MigrationError("xaciona_app has a forbidden PG-7 or migration-ledger table privilege.")
    app_security = {"login": True, "superuser": False, "createdb": False, "createrole": False,
                    "replication": False, "bypass_rls": False, "inherit": False,
                    "role_memberships": False, "database_connect": True, "database_temp": False,
                    "schema_usage": True, "schema_create": False, "owns_schema_objects": False,
                    "forbidden_pg7_or_ledger_privileges": forbidden_privileges}
    existence = connection.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='xaciona'"
    ).fetchall()
    existing_tables = {str(row[0]) for row in existence}
    missing = [*PG6_TABLES, *PG5_REQUIRED_TABLES]
    missing = [name for name in missing if name not in existing_tables]
    if missing:
        raise PG6MigrationError("The PostgreSQL target schema is missing one or more PG-5/PG-6 tables.")
    pg5 = _target_pg5_ready(connection, pg5_report)
    target = {name: _target_table_count(connection, name) for name in PG6_TABLES}
    # PG-5 already imported the exact files referenced by PG-5 messages.
    source_file_ids = {str(row[0]) for row in connection.execute("SELECT id FROM xaciona.files ORDER BY id")}
    if verify:
        for spec in TABLE_SPECS:
            rows, digest = _target_digest(connection, spec)
            expected = source_digests[spec.name]
            if rows != int(expected["rows"]) or digest != expected["sha256"]:
                raise PG6MigrationError(f"PG-6 verify-only reconciliation failed for {spec.name}.")
    else:
        if any(target[name] != 0 for name in PG6_TABLES if name != "files"):
            raise PG6MigrationError("PG-6 target tables already contain data; use VerifyOnly with the original PG-6 apply report.")
        file_expected = ((pg5_report.get("integrity_reference") or {}).get("tables") or {}).get("files_dependency") or {}
        if target["files"] != int(file_expected.get("rows", -1)):
            raise PG6MigrationError("The pre-existing files table does not contain exactly the PG-5 file dependency subset.")
        src_file_rows = connection.execute("SELECT id,group_id,uploader_id,name,size,mime,created_at FROM xaciona.files ORDER BY id").fetchall()
        # Target's metadata subset must still match the immutable PG-5 snapshot.
        from tools.database_migration.pg5_preflight import FILE_COLUMNS
        digest = hashlib.sha256()
        for row in src_file_rows:
            _hash_record(digest, tuple(row[c] for c in FILE_COLUMNS))
        if digest.hexdigest() != file_expected.get("sha256"):
            raise PG6MigrationError("Existing PG-5 file metadata dependencies differ from the accepted PG-5 snapshot.")
    return {"tables": target, "pg5_tables": pg5, "schema_tables_present": True,
            "application_role_security": app_security}


def _check_target_file_dependencies(connection: Any, source: sqlite3.Connection) -> None:
    # Every source message attachment must be resolvable after PG-5; all file rows
    # are imported in PG-6. This check also proves PG-5 references still exist.
    missing = int(connection.execute(
        "SELECT COUNT(*) FROM xaciona.messages m LEFT JOIN xaciona.files f ON f.id=m.file_id "
        "WHERE m.file_id IS NOT NULL AND f.id IS NULL"
    ).fetchone()[0])
    if missing:
        raise PG6MigrationError("PostgreSQL contains unresolved PG-5 message attachment references.")
    source_messages = int(source.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
    target_messages = _target_table_count(connection, "messages")
    if source_messages != target_messages:
        raise PG6MigrationError("PG-5 message count changed since its accepted migration snapshot.")


def _validate_destination_directory(directory: Path, expected_ids: set[str], *, require_exact: bool, label: str) -> dict[str, int]:
    """Allow only expected opaque regular-file keys; never adopt unknown entries."""
    if not directory.exists():
        if require_exact:
            raise PG6MigrationError(f"{label} is missing during VerifyOnly.")
        return {"existing_expected_objects": 0, "missing_expected_objects": len(expected_ids)}
    _safe_directory(directory, label)
    found: set[str] = set()
    for entry in directory.iterdir():
        try:
            info = entry.lstat()
        except OSError as exc:
            raise PG6MigrationError(f"{label} contains an unreadable object.") from exc
        if stat.S_ISLNK(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400) or not stat.S_ISREG(info.st_mode):
            raise PG6MigrationError(f"{label} contains a non-regular or reparse-point object.")
        if entry.name not in expected_ids:
            raise PG6MigrationError(f"{label} contains an unexpected object; no destination data was overwritten.")
        found.add(entry.name)
    if require_exact and found != expected_ids:
        raise PG6MigrationError(f"{label} does not contain the exact expected object inventory.")
    return {"existing_expected_objects": len(found), "missing_expected_objects": len(expected_ids - found)}


def _storage_capacity_preflight(target_dirs: tuple[Path, Path], blob_inventory: Mapping[str, Any]) -> dict[str, Any]:
    """Check free space per destination volume with a 10%/1-GiB safety reserve."""
    required_by_device: dict[int, int] = {}
    representative: dict[int, Path] = {}
    for directory, inventory_key in ((target_dirs[0], "files"), (target_dirs[1], "active_upload_blobs")):
        probe = directory
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        if not probe.exists():
            raise PG6MigrationError("Destination storage has no existing parent from which free capacity can be measured.")
        _reject_reparse_components(probe, "Destination storage volume")
        device = int(probe.stat().st_dev)
        required = int(blob_inventory[inventory_key]["total_bytes"])
        required_by_device[device] = required_by_device.get(device, 0) + required
        representative[device] = probe
    results: list[dict[str, int]] = []
    for device, required in required_by_device.items():
        reserve = max(1024**3, required // 10)
        available = int(shutil.disk_usage(representative[device]).free)
        if available < required + reserve:
            raise PG6MigrationError("Destination storage volume lacks required free space plus the PG-6 safety reserve.")
        results.append({"required_bytes": required, "safety_reserve_bytes": reserve, "available_bytes": available})
    return {"volumes": results, "passed": True}


def _copy_blob(source_dir: Path, target_dir: Path, blob_id: str, expected_size: int, expected_sha: str) -> str:
    source_path = _safe_blob_path(source_dir, blob_id, label="Source blob storage")
    target_path = target_dir / blob_id
    if target_path.exists() or target_path.is_symlink():
        target_resolved = _safe_blob_path(target_dir, blob_id, label="Destination blob storage")
        size, sha = _file_sha256(target_resolved)
        if size != expected_size or sha != expected_sha:
            raise PG6MigrationError("A destination blob already exists but fails source integrity verification; it was not overwritten.")
        return "already_verified"
    part = target_dir / (".pg6-part-" + blob_id)
    if part.exists() or part.is_symlink():
        raise PG6MigrationError("A previous partial blob-copy artifact exists; inspect it before retrying.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(part, flags, 0o600)
    copied = 0
    digest = hashlib.sha256()
    try:
        with os.fdopen(descriptor, "wb", buffering=0) as out, _open_regular_nofollow(source_path) as inp:
            while True:
                chunk = inp.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        if copied != expected_size or digest.hexdigest() != expected_sha:
            raise PG6MigrationError("A source blob changed while being copied; the unverified copy was not activated.")
        # Recheck the directory entry before atomic promotion.
        if target_path.exists() or target_path.is_symlink():
            raise PG6MigrationError("A destination blob appeared concurrently; refusing to overwrite it.")
        # Publication is atomic and cannot overwrite a concurrent destination.
        if publish_exclusive(part, target_path):
            part.unlink()
        try:
            os.chmod(target_path, 0o600)
        except OSError:
            pass
        return "copied_and_verified"
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _copy_storage(
    source_dirs: tuple[Path, Path], target_dirs: tuple[Path, Path], blob_inventory: Mapping[str, Any]
) -> dict[str, Any]:
    target_files, target_tmp = target_dirs
    for directory in target_dirs:
        directory.mkdir(parents=True, exist_ok=True)
        _safe_directory(directory, "Destination storage directory")
    copied_files = verified_files = copied_uploads = verified_uploads = 0
    file_hashes = blob_inventory["_file_hashes"]
    temp_hashes = blob_inventory["_temp_hashes"]
    for blob_id in sorted(file_hashes):
        size, sha = file_hashes[blob_id]
        result = _copy_blob(source_dirs[0], target_files, blob_id, size, sha)
        if result == "copied_and_verified": copied_files += 1
        else: verified_files += 1
    for blob_id in sorted(temp_hashes):
        size, sha = temp_hashes[blob_id]
        result = _copy_blob(source_dirs[1], target_tmp, blob_id, size, sha)
        if result == "copied_and_verified": copied_uploads += 1
        else: verified_uploads += 1
    return {
        "files_copied_and_verified": copied_files,
        "files_preexisting_and_verified": verified_files,
        "active_upload_blobs_copied_and_verified": copied_uploads,
        "active_upload_blobs_preexisting_and_verified": verified_uploads,
        "source_deleted": False,
    }


def _sequence_state(connection: Any) -> dict[str, bool]:
    result: dict[str, bool] = {}
    sequence_columns = {"polls": "polls_id_seq", "poll_options": "poll_options_id_seq"}
    for table, sequence in sequence_columns.items():
        row = connection.execute(
            f"SELECT last_value, is_called FROM xaciona.{sequence}"
        ).fetchone()
        maximum = int(connection.execute(f"SELECT COALESCE(MAX(id),0) FROM xaciona.{table}").fetchone()[0])
        if row is None:
            result[table] = False
            continue
        last_value = int(row["last_value"])
        is_called = bool(row["is_called"])
        result[table] = (last_value >= maximum) if is_called else (maximum == 0)
    return result


def _target_sequences(connection: Any) -> dict[str, bool]:
    result: dict[str, bool] = {}
    for table in PG6_IDENTITY_TABLES:
        row = connection.execute("SELECT pg_get_serial_sequence(?, 'id') AS sequence_name", (f"xaciona.{table}",)).fetchone()
        sequence_name = row["sequence_name"] if row else None
        if not sequence_name:
            result[table] = False
            continue
        seq = str(sequence_name)
        # Sequence names come only from pg_catalog for this fixed table allowlist.
        connection.execute(
            "SELECT setval(?::regclass, COALESCE((SELECT MAX(id) FROM xaciona." + table + "),1), "
            "EXISTS (SELECT 1 FROM xaciona." + table + "))",
            (seq,),
        )
        result[table] = True
    return result


def _check_runtime_privileges(connection: Any) -> dict[str, Any]:
    table_checks = {}
    for table in RUNTIME_PRIVILEGES:
        row = connection.execute(
            "SELECT has_table_privilege('xaciona_app', ?, 'SELECT') AS s,"
            "has_table_privilege('xaciona_app', ?, 'INSERT') AS i,"
            "has_table_privilege('xaciona_app', ?, 'UPDATE') AS u,"
            "has_table_privilege('xaciona_app', ?, 'DELETE') AS d,"
            "has_table_privilege('xaciona_app', ?, 'TRUNCATE') AS t,"
            "has_table_privilege('xaciona_app', ?, 'REFERENCES') AS r,"
            "has_table_privilege('xaciona_app', ?, 'TRIGGER') AS g",
            (f"xaciona.{table}",) * 7,
        ).fetchone()
        table_checks[table] = {"select": bool(row["s"]), "insert": bool(row["i"]), "update": bool(row["u"]), "delete": bool(row["d"])}
        forbidden = {"truncate": bool(row["t"]), "references": bool(row["r"]), "trigger": bool(row["g"])}
        if not all(table_checks[table].values()) or any(forbidden.values()):
            raise PG6MigrationError("The enumerated PG-6 runtime privileges are missing or exceed least-privilege requirements.")
        table_checks[table]["forbidden_privileges_absent"] = True
    sequence_checks = {
        "polls_id_seq": bool(connection.execute(
            "SELECT has_sequence_privilege('xaciona_app','xaciona.polls_id_seq','USAGE')"
        ).fetchone()[0]),
        "poll_options_id_seq": bool(connection.execute(
            "SELECT has_sequence_privilege('xaciona_app','xaciona.poll_options_id_seq','USAGE')"
        ).fetchone()[0]),
    }
    sequence_updates = {
        "polls_id_seq": bool(connection.execute(
            "SELECT has_sequence_privilege('xaciona_app','xaciona.polls_id_seq','UPDATE')"
        ).fetchone()[0]),
        "poll_options_id_seq": bool(connection.execute(
            "SELECT has_sequence_privilege('xaciona_app','xaciona.poll_options_id_seq','UPDATE')"
        ).fetchone()[0]),
    }
    if not all(sequence_checks.values()) or any(sequence_updates.values()):
        raise PG6MigrationError("The xaciona_app poll sequence privileges are missing or exceed least-privilege requirements.")
    return {"tables": table_checks, "sequences": sequence_checks,
            "sequence_update_privileges_absent": {name: not value for name, value in sequence_updates.items()},
            "scope": "explicit_pg6_tables_only", "migration_ledger_access": False}


def _grant_runtime_privileges(connection: Any) -> dict[str, Any]:
    for table in RUNTIME_PRIVILEGES:
        connection.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.{table} TO xaciona_app")
    # Explicitly grant only the two poll identity sequences; no schema-wide grant.
    connection.execute("GRANT USAGE, SELECT ON SEQUENCE xaciona.polls_id_seq, xaciona.poll_options_id_seq TO xaciona_app")
    result = _check_runtime_privileges(connection)
    if not all(all(item.values()) for item in result["tables"].values()) or not all(result["sequences"].values()):
        raise PG6MigrationError("The enumerated PG-6 runtime permissions could not be verified.")
    return result


def _insert_source_table(source: sqlite3.Connection, target: Any, spec: TableSpec) -> None:
    columns = spec.columns
    placeholders = ",".join("?" for _ in columns)
    sql = f"INSERT INTO xaciona.{spec.name} ({spec.columns_sql}) VALUES ({placeholders})"
    batch: list[tuple[Any, ...]] = []
    for row in source.execute(f"SELECT {spec.columns_sql} FROM {spec.name} ORDER BY {spec.order_sql}"):
        batch.append(tuple(_normalize(row[column]) for column in columns))
        if len(batch) >= 500:
            target.executemany(sql, batch)
            batch.clear()
    if batch:
        target.executemany(sql, batch)


def _verify_target_pg6(connection: Any, source_digests: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    tables: dict[str, Any] = {}
    for spec in TABLE_SPECS:
        count, digest = _target_digest(connection, spec)
        expected = source_digests[spec.name]
        matches = count == int(expected["rows"]) and digest == expected["sha256"]
        tables[spec.name] = {
            "source_rows": int(expected["rows"]), "target_rows": count,
            "source_sha256": expected["sha256"], "target_sha256": digest,
            "matches": matches,
        }
    if not all(item["matches"] for item in tables.values()):
        raise PG6MigrationError("PG-6 database metadata reconciliation failed.")
    orphan_queries = {
        "files_group": "SELECT COUNT(*) FROM xaciona.files f LEFT JOIN xaciona.groups g ON g.id=f.group_id WHERE g.id IS NULL",
        "files_uploader": "SELECT COUNT(*) FROM xaciona.files f LEFT JOIN xaciona.users u ON u.id=f.uploader_id WHERE u.id IS NULL",
        "uploads_user": "SELECT COUNT(*) FROM xaciona.uploads x LEFT JOIN xaciona.users u ON u.id=x.user_id WHERE u.id IS NULL",
        "uploads_group": "SELECT COUNT(*) FROM xaciona.uploads x LEFT JOIN xaciona.groups g ON g.id=x.group_id WHERE g.id IS NULL",
        "approvals_user": "SELECT COUNT(*) FROM xaciona.file_upload_approval_requests a LEFT JOIN xaciona.users u ON u.id=a.user_id WHERE u.id IS NULL",
        "approvals_approver": "SELECT COUNT(*) FROM xaciona.file_upload_approval_requests a LEFT JOIN xaciona.users u ON u.id=a.decided_by_user_id WHERE a.decided_by_user_id IS NOT NULL AND u.id IS NULL",
        "approvals_group": "SELECT COUNT(*) FROM xaciona.file_upload_approval_requests a LEFT JOIN xaciona.groups g ON g.id=a.group_id WHERE g.id IS NULL",
        "polls_message": "SELECT COUNT(*) FROM xaciona.polls p LEFT JOIN xaciona.messages m ON m.id=p.message_id WHERE m.id IS NULL",
        "options_poll": "SELECT COUNT(*) FROM xaciona.poll_options o LEFT JOIN xaciona.polls p ON p.id=o.poll_id WHERE p.id IS NULL",
        "votes_option_pair": "SELECT COUNT(*) FROM xaciona.poll_votes v LEFT JOIN xaciona.poll_options o ON o.id=v.option_id AND o.poll_id=v.poll_id WHERE o.id IS NULL",
        "votes_user": "SELECT COUNT(*) FROM xaciona.poll_votes v LEFT JOIN xaciona.users u ON u.id=v.user_id WHERE u.id IS NULL",
    }
    relationships = {name: int(connection.execute(sql).fetchone()[0]) for name, sql in orphan_queries.items()}
    if any(relationships.values()):
        raise PG6MigrationError("PG-6 relationship reconciliation found one or more orphaned references.")
    return {"tables": tables, "relationships": relationships}


def _verify_blob_target(target_dirs: tuple[Path, Path], blob_inventory: Mapping[str, Any]) -> dict[str, Any]:
    results = {}
    for key, directory in (("files", target_dirs[0]), ("active_upload_blobs", target_dirs[1])):
        hashes = blob_inventory["_file_hashes"] if key == "files" else blob_inventory["_temp_hashes"]
        digest = hashlib.sha256()
        count = total_bytes = 0
        for blob_id in sorted(hashes):
            expected_size, expected_sha = hashes[blob_id]
            path = _safe_blob_path(directory, blob_id, label="Destination storage")
            size, sha = _file_sha256(path)
            if size != expected_size or sha != expected_sha:
                raise PG6MigrationError("A destination blob failed size/SHA-256 verification.")
            _hash_record(digest, (blob_id, size, sha))
            count += 1
            total_bytes += size
        expected = blob_inventory[key]
        results[key] = {"rows": count, "total_bytes": total_bytes, "sha256": digest.hexdigest(),
                         "matches_source": count == int(expected["rows"]) and digest.hexdigest() == expected["sha256"]}
        if not results[key]["matches_source"]:
            raise PG6MigrationError("Destination blob manifest does not match the source snapshot.")
    return results


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    destination = path.expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise PG6MigrationError("The PG-6 report destination already exists; choose a new report path.")
    payload = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
    tmp = destination.with_name(destination.name + ".partial")
    if tmp.exists() or tmp.is_symlink():
        raise PG6MigrationError("A partial PG-6 report already exists; inspect it before retrying.")
    descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, destination)
    except BaseException:
        try: tmp.unlink(missing_ok=True)
        except OSError: pass
        raise


def run_pg6(
    *, sqlite_path: Path, source_files_dir: Path, source_temp_dir: Path,
    target_files_dir: Path, target_temp_dir: Path, pg5_data_report: Path,
    pg5_runtime_report: Path, report_path: Path, apply: bool = False,
    verify_only: bool = False, state_migration_report: Path | None = None,
    metadata_only: bool = False,
    rehearsal_boundary: bool = False,
) -> dict[str, Any]:
    if apply and verify_only:
        raise PG6MigrationError("Choose only one mode: apply or verify-only.")
    mode = "apply" if apply else "verify_only" if verify_only else "dry_run"
    settings = load_database_settings()
    if rehearsal_boundary:
        from tools.database_migration.pg7_rehearsal_target import permits_disposable_port
        if not permits_disposable_port(settings):
            raise PG6MigrationError("A verified disposable rehearsal endpoint is required for a phase boundary.")
    pg5_report = _validate_pg5_acceptance(pg5_data_report, pg5_runtime_report, settings.postgres_database)
    source_db = _safe_regular_file(sqlite_path, "SQLite source database")
    source_files = _safe_directory(source_files_dir, "Source files directory")
    source_tmp = _safe_directory(source_temp_dir, "Source temporary upload directory")
    target_files = _safe_directory(target_files_dir, "Destination files directory", must_exist=verify_only)
    target_tmp = _safe_directory(target_temp_dir, "Destination temporary upload directory", must_exist=verify_only)
    _assert_disjoint_storage((source_files, source_tmp, source_db.parent), (target_files, target_tmp))
    if state_migration_report is not None:
        apply_reference = _read_json(state_migration_report, "Original PG-6 apply report")
        accepted_apply_statuses = {"passed", "passed_with_scope_exclusions"}
        if (apply_reference.get("phase") != PHASE or apply_reference.get("mode") != "apply"
                or apply_reference.get("status") not in accepted_apply_statuses
                or apply_reference.get("target", {}).get("database") != settings.postgres_database
                or bool(apply_reference.get("metadata_only", False)) != bool(metadata_only)):
            raise PG6MigrationError("VerifyOnly requires the original successful PG-6 Apply report with the same blob-transfer scope for this staging database.")
    elif verify_only:
        raise PG6MigrationError("VerifyOnly requires --state-migration-report pointing to the original successful PG-6 Apply report.")

    source = open_source_readonly(source_db)
    connection = None
    backend = None
    external_storage_writes = False
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION, "phase": PHASE, "generated_at": _utc_now(),
        "mode": mode, "status": "blocked", "issues": [],
        "metadata_only": bool(metadata_only),
        "migration_scope": "metadata_only_legacy_file_payloads_excluded" if metadata_only else "full_metadata_and_blob_transfer",
        "source": {"backend": "sqlite", "file_name": source_db.name, "read_only": True, "snapshot_started": True},
        "target": {"backend": "postgresql", "database": settings.postgres_database,
                   "session_role": "xaciona_migrator", "effective_role": "xaciona_owner"},
        "storage": {"backend": "durable_filesystem", "source_deleted": False,
                    "source_files_dir_name": source_files.name, "target_files_dir_name": target_files.name},
        "redis": {"required": False, "used": False, "authoritative": False},
        "writes_performed": False, "data_transaction_committed": False,
        "external_storage_writes_attempted": False,
        "sqlite_source_modified": False, "cutover_authorized": False,
        "production_cutover_authorized": False,
        "subphases": {name: {"status": "pending"} for name in ("PG-6.1", "PG-6.2", "PG-6.3", "PG-6.4", "PG-6.5", "PG-6.6")},
    }
    try:
        integrity = str(source.execute("PRAGMA integrity_check").fetchone()[0])
        fk_violations = source.execute("PRAGMA foreign_key_check").fetchall()
        if integrity.lower() != "ok" or fk_violations:
            raise PG6MigrationError("SQLite integrity_check or foreign_key_check failed; PG-6 is blocked.")
        for spec in TABLE_SPECS:
            missing = set(spec.columns) - _table_columns(source, spec.name)
            if missing:
                raise PG6MigrationError(f"The SQLite {spec.name} table is missing required columns.")
        source_digests = _digest_source(source)
        semantics = _validate_source_semantics(source)
        if any(semantics.values()):
            raise PG6MigrationError("PG-6 source semantics contain invalid rows; review the sanitized preflight diagnostics.")
        blob_inventory = _blob_inventory(source, source_files, source_tmp, metadata_only=metadata_only)
        expected_file_ids = set(blob_inventory["_file_hashes"])
        expected_temp_ids = set(blob_inventory["_temp_hashes"])
        destination_inventory = {
            "files": _validate_destination_directory(target_files, expected_file_ids, require_exact=verify_only,
                                                       label="Destination file storage"),
            "uploads_tmp": _validate_destination_directory(target_tmp, expected_temp_ids, require_exact=verify_only,
                                                             label="Destination temporary-upload storage"),
        }
        capacity = _storage_capacity_preflight((target_files, target_tmp), blob_inventory)
        # Keep hashes internal; reports only expose aggregate digest/count/bytes.
        report["source_inventory"] = {
            "tables": source_digests,
            "semantics": semantics,
            "sqlite_integrity_check": "passed",
            "foreign_key_violations": 0,
            "file_blobs": blob_inventory["files"],
            "file_blob_policy": blob_inventory["file_blob_policy"],
            "active_upload_blobs": blob_inventory["active_upload_blobs"],
            "orphan_file_objects_not_migrated": blob_inventory["orphan_file_objects_not_migrated"],
            "orphan_temporary_objects_not_migrated": blob_inventory["orphan_temporary_objects_not_migrated"],
        }
        report["destination_storage_preflight"] = destination_inventory
        report["storage_capacity_preflight"] = capacity
        orphan_files = int(blob_inventory["orphan_file_objects_not_migrated"])
        orphan_temps = int(blob_inventory["orphan_temporary_objects_not_migrated"])
        if orphan_files or orphan_temps:
            raise PG6MigrationError(
                f"Storage preflight found {orphan_files} orphan file blob(s) and {orphan_temps} orphan temporary object(s); "
                "inspect and explicitly reconcile them before PG-6. No orphan objects were copied or deleted."
            )
        # PG-5's source must be unchanged because PG-6 attaches to those message IDs.
        pg5_reference = (pg5_report.get("integrity_reference") or {}).get("tables") or {}
        from tools.database_migration.pg5_preflight import TABLE_BY_NAME as PG5_SPECS, USER_COLUMNS
        user_count, user_sha = _table_digest(source, TableSpec("users", tuple(USER_COLUMNS), ("id",)))
        expected_users = pg5_reference.get("users") or {}
        if user_count != int(expected_users.get("rows", -1)) or user_sha != expected_users.get("sha256"):
            raise PG6MigrationError("SQLite users changed after the accepted PG-5/PG-4 account migration.")
        for table in PG5_REQUIRED_TABLES:
            spec = PG5_SPECS[table]
            count, digest = _table_digest(source, TableSpec(table, spec.columns, spec.order_by))
            expected = pg5_reference.get(table) or {}
            if count != int(expected.get("rows", -1)) or digest != expected.get("sha256"):
                raise PG6MigrationError("SQLite PG-5 source tables changed after accepted PG-5 migration; PG-6 cannot attach to a stale messaging snapshot.")
        file_dep = source.execute(
            "SELECT id,group_id,uploader_id,name,size,mime,created_at FROM files f "
            "WHERE EXISTS (SELECT 1 FROM messages m WHERE m.file_id=f.id) ORDER BY id"
        ).fetchall()
        dep_digest = hashlib.sha256()
        for row in file_dep:
            _hash_record(dep_digest, tuple(row[c] for c in ("id","group_id","uploader_id","name","size","mime","created_at")))
        expected_dep = pg5_reference.get("files_dependency") or {}
        if len(file_dep) != int(expected_dep.get("rows", -1)) or dep_digest.hexdigest() != expected_dep.get("sha256"):
            raise PG6MigrationError("PG-5 file metadata dependencies changed since the accepted PG-5 migration.")
        report["subphases"]["PG-6.1"] = {"status": "passed", "source_integrity": "passed", "storage_inventory": "passed",
                                                "source_unchanged_since_pg5": True,
                                                "file_payload_scope": "metadata_only" if metadata_only else "copy_and_verify"}

        # Always perform preflight with a read-only PostgreSQL transaction. For
        # Apply, close it before large blob transfers so no long-lived database
        # snapshot/connection transaction is held while streaming file contents.
        settings, backend, connection = _target_connect(read_only=True)
        target_preflight = _target_preflight(connection, source_digests, pg5_report, verify=verify_only)
        _check_target_file_dependencies(connection, source)
        schema_migration = _check_pg6_schema_migration(connection, backend, apply=False,
                                                      rehearsal_boundary=rehearsal_boundary)
        if verify_only and schema_migration["pending_versions"]:
            raise PG6MigrationError("VerifyOnly found pending PostgreSQL schema migrations; complete schema migrations before verification.")
        report["target_preflight"] = target_preflight
        report["schema_migration_preflight"] = schema_migration
        if verify_only:
            expected = ((apply_reference.get("source_inventory") or {}).get("tables") or {})
            if expected != source_digests:
                raise PG6MigrationError("SQLite PG-6 source records changed since the original Apply; VerifyOnly cannot certify them.")
            expected_blob_inventory = apply_reference.get("source_inventory") or {}
            for key in ("file_blobs", "file_blob_policy", "active_upload_blobs"):
                if expected_blob_inventory.get(key) != report["source_inventory"].get(key):
                    raise PG6MigrationError("SQLite blob inventory or metadata-only file scope changed since the original PG-6 Apply.")
            db_results = _verify_target_pg6(connection, source_digests)
            blob_results = _verify_blob_target((target_files, target_tmp), blob_inventory)
            report["database_reconciliation"] = db_results
            report["blob_reconciliation"] = blob_results
            report["runtime_privileges"] = _check_runtime_privileges(connection)
            report["schema_migration"] = schema_migration
            sequence_state = _sequence_state(connection)
            if not all(sequence_state.values()):
                raise PG6MigrationError("One or more PG-6 identity sequences are behind their imported IDs.")
            report["identity_sequences"] = {name: {"safe": safe} for name, safe in sequence_state.items()}
            report["subphases"].update({
                "PG-6.2": {"status": "passed"},
                "PG-6.3": {"status": "waived_by_operator", "blob_transfer": "not_in_scope",
                            "legacy_file_payloads_transferred": 0} if metadata_only else {"status": "passed"},
                "PG-6.4": {"status": "passed"}, "PG-6.5": {"status": "passed"},
                "PG-6.6": {"status": "passed", "runtime_privileges_verified": True,
                            "identity_sequences_verified": True},
            })
            report["status"] = "passed_with_scope_exclusions" if metadata_only else "passed"
            report["writes_performed"] = False
            connection.rollback()
        elif apply:
            # End the read-only preflight snapshot before copying potentially huge
            # objects. A bounded stream never holds a PostgreSQL transaction open.
            connection.rollback()
            connection.close()
            backend.close()
            connection = None
            backend = None
            # Copy/verify storage first. PostgreSQL metadata remains uncommitted
            # until every source object has been proven identical at destination.
            external_storage_writes = True
            report["external_storage_writes_attempted"] = True
            blob_copy = _copy_storage((source_files, source_tmp), (target_files, target_tmp), blob_inventory)
            blob_results = _verify_blob_target((target_files, target_tmp), blob_inventory)
            report["blob_copy"] = blob_copy
            report["blob_reconciliation"] = blob_results
            # Start a fresh short database transaction only after blob verification.
            settings, backend, connection = _target_connect(read_only=False)
            schema_migration_apply = _check_pg6_schema_migration(connection, backend, apply=True,
                                                                rehearsal_boundary=rehearsal_boundary)
            report["schema_migration"] = schema_migration_apply
            target_counts = {name: _target_table_count(connection, name) for name in PG6_TABLES}
            if any(target_counts[name] != 0 for name in PG6_TABLES if name != "files"):
                raise PG6MigrationError("PG-6 target rows appeared after preflight; refusing to merge or overwrite them.")
            from tools.database_migration.pg5_preflight import FILE_COLUMNS
            existing_ids = {str(row[0]) for row in connection.execute("SELECT id FROM xaciona.files")}
            source_dep_ids = {str(row[0]) for row in source.execute(
                "SELECT f.id FROM files f WHERE EXISTS (SELECT 1 FROM messages m WHERE m.file_id=f.id)"
            )}
            if existing_ids != source_dep_ids:
                raise PG6MigrationError("PG-5 file dependencies changed during PG-6 apply; transaction is aborted.")
            # Existing five (or more) PG-5 dependency rows must match byte-for-byte.
            dep_rows = source.execute(
                "SELECT id,group_id,uploader_id,name,size,mime,created_at FROM files "
                "WHERE id IN (SELECT DISTINCT file_id FROM messages WHERE file_id IS NOT NULL) ORDER BY id"
            ).fetchall()
            target_dep = {str(row["id"]): tuple(row[c] for c in FILE_COLUMNS) for row in connection.execute(
                "SELECT id,group_id,uploader_id,name,size,mime,created_at FROM xaciona.files"
            )}
            for row in dep_rows:
                expected_row = tuple(row[c] for c in FILE_COLUMNS)
                if target_dep.get(str(row["id"])) != expected_row:
                    raise PG6MigrationError("A PG-5 file metadata dependency differs from SQLite; it will not be overwritten.")
            # Insert the remaining file records only; preserve the PG-5 subset.
            columns = TABLE_BY_NAME["files"].columns
            placeholders = ",".join("?" for _ in columns)
            insert_sql = f"INSERT INTO xaciona.files ({TABLE_BY_NAME['files'].columns_sql}) VALUES ({placeholders})"
            batch = []
            dep_id_set = set(target_dep)
            for row in source.execute("SELECT * FROM files ORDER BY id"):
                if str(row["id"]) in dep_id_set:
                    continue
                batch.append(tuple(_normalize(row[col]) for col in columns))
                if len(batch) >= 500:
                    connection.executemany(insert_sql, batch); batch.clear()
            if batch: connection.executemany(insert_sql, batch)
            for spec in TABLE_SPECS[1:]:
                _insert_source_table(source, connection, spec)
            sequence_results = _target_sequences(connection)
            if not all(sequence_results.values()):
                raise PG6MigrationError("PG-6 identity sequences could not be reset safely.")
            runtime_privileges = _grant_runtime_privileges(connection)
            db_results = _verify_target_pg6(connection, source_digests)
            # Confirm transaction constraints before commit.
            connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
            connection.commit()
            report["data_transaction_committed"] = True
            report["database_reconciliation"] = db_results
            report["identity_sequences"] = sequence_results
            report["runtime_privileges"] = runtime_privileges
            report["subphases"].update({
                "PG-6.2": {"status": "passed", "files_metadata": "passed"},
                "PG-6.3": {"status": "waived_by_operator", "blob_transfer": "not_in_scope",
                            "legacy_file_payloads_transferred": 0} if metadata_only else
                           {"status": "passed", "blob_copy": "passed", "blob_sha256": "passed"},
                "PG-6.4": {"status": "passed", "uploads_and_approvals": "passed"},
                "PG-6.5": {"status": "passed", "polls_options_votes": "passed"},
                "PG-6.6": {"status": "passed", "relationships": "passed", "identity_sequences": "passed",
                            "runtime_privileges_verified": True, "identity_sequences_verified": True},
            })
            report["status"] = "passed_with_scope_exclusions" if metadata_only else "passed"
            report["writes_performed"] = True
        else:
            # Read-only dry-run: all preflight gates pass, destination remains untouched.
            report["status"] = "ready_for_apply_with_scope_exclusions" if metadata_only else "ready_for_apply"
            report["writes_performed"] = False
            connection.rollback()
        report["sqlite_source_modified"] = False
        report["cutover_authorized"] = False
        report["production_cutover_authorized"] = False
        return report
    except PG6MigrationError as exc:
        if connection is not None:
            try: connection.rollback()
            except Exception: pass
        setattr(exc, "external_storage_writes_attempted", external_storage_writes)
        raise
    except Exception as exc:
        if connection is not None:
            try: connection.rollback()
            except Exception: pass
        raise PG6MigrationError(
            f"PG-6 {mode} failed safely ({type(exc).__name__}); PostgreSQL transaction was rolled back where possible."
        ) from exc
    finally:
        if connection is not None:
            try: connection.close()
            except Exception: pass
        if backend is not None:
            try: backend.close()
            except Exception: pass
        try:
            source.rollback()
        except Exception:
            pass
        source.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-6 files/uploads/approvals/polls migration")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--source-files-dir", type=Path, required=True)
    parser.add_argument("--source-temp-dir", type=Path, required=True)
    parser.add_argument("--target-files-dir", type=Path, required=True)
    parser.add_argument("--target-temp-dir", type=Path, required=True)
    parser.add_argument("--pg5-data-report", type=Path, required=True)
    parser.add_argument("--pg5-runtime-report", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--state-migration-report", type=Path)
    parser.add_argument("--metadata-only", action="store_true",
                        help="Migrate file metadata but intentionally do not copy legacy file payloads. Active upload fragments remain integrity-checked and transferred.")
    args = parser.parse_args(argv)
    if args.apply and args.verify_only:
        parser.error("choose only one of --apply or --verify-only")
    try:
        result = run_pg6(
            sqlite_path=args.sqlite_path, source_files_dir=args.source_files_dir, source_temp_dir=args.source_temp_dir,
            target_files_dir=args.target_files_dir, target_temp_dir=args.target_temp_dir,
            pg5_data_report=args.pg5_data_report, pg5_runtime_report=args.pg5_runtime_report,
            report_path=args.report, apply=args.apply, verify_only=args.verify_only,
            state_migration_report=args.state_migration_report,
            metadata_only=args.metadata_only,
        )
        _write_report(args.report, result)
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        print(f"PG-6 status: {result['status']}")
        return 0 if result["status"] in {"ready_for_apply", "ready_for_apply_with_scope_exclusions", "passed", "passed_with_scope_exclusions"} else 2
    except PG6MigrationError as exc:
        storage_writes_attempted = bool(getattr(exc, "external_storage_writes_attempted", False))
        failed = {"report_version": REPORT_VERSION, "phase": PHASE, "generated_at": _utc_now(),
                  "mode": "apply" if args.apply else "verify_only" if args.verify_only else "dry_run",
                  "status": "blocked", "metadata_only": bool(args.metadata_only),
                  "issues": [{"severity": "error", "code": "pg6_blocked", "message": str(exc)}],
                  "sqlite_source_modified": False, "cutover_authorized": False,
                  "production_cutover_authorized": False,
                  "external_storage_writes_attempted": storage_writes_attempted,
                  "data_transaction_committed": False, "writes_performed": storage_writes_attempted}
        try:
            _write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            pass
        print(f"PG-6 blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
