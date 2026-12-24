"""Shared safe primitives for PG-7.4 through PG-7.8 migration tooling."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.database.backends.postgresql import PostgreSQLBackend
from app.database.config import load_database_settings
from tools.database_migration.pg7_preflight import ORDER_BY, _hash_record


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"The required {label} report could not be read.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"The required {label} report is malformed.")
    return payload


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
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
        raise RuntimeError("The sanitized PG-7 report could not be written safely.") from exc


def open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    absolute = Path(os.path.abspath(os.fspath(path)))
    info = absolute.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
        raise RuntimeError("The SQLite security source is not a regular, non-reparse file.")
    uri = absolute.resolve(strict=True).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA trusted_schema=OFF")
    if int(conn.execute("PRAGMA query_only").fetchone()[0]) != 1:
        conn.close()
        raise RuntimeError("SQLite read-only mode could not be confirmed.")
    conn.execute("BEGIN")
    return conn


def safe_bytes(path: Path, label: str) -> bytes:
    info = Path(path).lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or (int(getattr(info, "st_file_attributes", 0)) & 0x400):
        raise RuntimeError(f"The {label} is not a safe regular file.")
    return Path(path).read_bytes()


def digest_rows(connection: Any, table: str, columns: Sequence[str]) -> dict[str, Any]:
    digest = hashlib.sha256()
    count = 0
    order = ",".join(ORDER_BY[table])
    selected = ",".join(columns)
    for row in connection.execute(f"SELECT {selected} FROM {table} ORDER BY {order}"):
        _hash_record(digest, tuple(row[column] for column in columns))
        count += 1
    return {"rows": count, "sha256": digest.hexdigest()}


def target_digest(connection: Any, table: str, columns: Sequence[str]) -> dict[str, Any]:
    digest = hashlib.sha256()
    count = 0
    order = ",".join(ORDER_BY[table])
    selected = ",".join(columns)
    for row in connection.execute(f"SELECT {selected} FROM xaciona.{table} ORDER BY {order}"):
        _hash_record(digest, tuple(row[column] for column in columns))
        count += 1
    return {"rows": count, "sha256": digest.hexdigest()}


def open_backend(target_database: str) -> PostgreSQLBackend:
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator" or settings.postgres_database != target_database:
        raise RuntimeError("PG-7 requires the configured xaciona_migrator connection to the requested PostgreSQL staging database.")
    return PostgreSQLBackend(settings)


def check_migrator_owner(connection: Any) -> dict[str, str]:
    identity = connection.execute("SELECT session_user,current_user").fetchone()
    if identity is None or str(identity[0]) != "xaciona_migrator":
        raise RuntimeError("PG-7 database operations must connect as xaciona_migrator.")
    if str(identity[1]) != "xaciona_owner":
        connection.execute("SET LOCAL ROLE xaciona_owner")
    effective = connection.execute("SELECT session_user,current_user").fetchone()
    if str(effective[0]) != "xaciona_migrator" or str(effective[1]) != "xaciona_owner":
        raise RuntimeError("PG-7 could not assume xaciona_owner for controlled migration work.")
    connection.execute("SET LOCAL search_path TO xaciona")
    return {"session_role": str(effective[0]), "effective_role": str(effective[1])}


def validate_report(payload: Mapping[str, Any], *, phase: str, mode: str, target_database: str, accepted: set[str] | None = None) -> dict[str, Any]:
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    statuses = accepted or {"passed"}
    if (payload.get("phase") != phase or payload.get("mode") != mode
        or payload.get("status") not in statuses or target.get("database") != target_database
        or payload.get("sqlite_source_modified") is not False
        or payload.get("production_cutover_authorized") is not False):
        raise RuntimeError(f"The {phase} prerequisite report is not accepted for this database.")
    return dict(payload)


def validate_pg72_marker_bootstrap_contract(payload: Mapping[str, Any], *, label: str = "PG-7.2 marker bootstrap") -> None:
    """Validate the canonical PG-7.2 key-bootstrap Apply report contract.

    The PG-7.2 bootstrap runner records evidence under ``target.marker_results``
    and ``target.audit_chain_rows``. Consumers must validate that emitted schema
    rather than an obsolete, differently-shaped ``target_marker_checks`` field.
    """
    target = payload.get("target")
    if not isinstance(target, Mapping):
        raise RuntimeError(f"{label} report is missing its target section.")
    marker_results = target.get("marker_results")
    if not isinstance(marker_results, Mapping):
        raise RuntimeError(f"{label} report is missing target.marker_results.")
    audit_chain_rows = target.get("audit_chain_rows")
    if not isinstance(audit_chain_rows, Mapping):
        raise RuntimeError(f"{label} report is missing target.audit_chain_rows.")

    expected_chain_tables = (
        "security_audit_events",
        "security_audit_checkpoints",
        "security_audit_chain_state",
    )
    chain_is_empty = all(
        type(audit_chain_rows.get(table)) is int and audit_chain_rows[table] == 0
        for table in expected_chain_tables
    )
    source_markers = payload.get("source_markers")
    if not isinstance(source_markers, Mapping):
        source_markers = {}

    accepted = (
        payload.get("phase") == "PG-7.2"
        and payload.get("mode") == "apply"
        and payload.get("status") == "passed"
        and payload.get("data_transaction_committed") is True
        and payload.get("sqlite_source_modified") is False
        and payload.get("key_files_modified") is False
        and payload.get("key_files_copied") is False
        and payload.get("audit_chain_initialized") is False
        and payload.get("production_cutover_authorized") is False
        and source_markers.get("audit_key_check") == "verified_against_original_audit_key"
        and source_markers.get("rate_limit_key_check") == "verified_against_original_rate_limit_key"
        and target.get("bootstrap_completed_matches_source") is True
        and marker_results.get("audit_key_check") == "verified"
        and marker_results.get("rate_limit_key_check") == "verified"
        and marker_results.get("bootstrap_completed") == "preserved"
        and chain_is_empty
    )
    if not accepted:
        raise RuntimeError(
            f"{label} report does not prove committed audit/rate-limit marker continuity, "
            "preserved bootstrap state, and an untouched empty audit chain."
        )


def ensure_same_source(report_source: Mapping[str, Any], current_source: Mapping[str, Any], label: str) -> None:
    a = json.dumps(report_source, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    b = json.dumps(current_source, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if not hashlib.sha256(a.encode()).digest() == hashlib.sha256(b.encode()).digest():
        raise RuntimeError(f"SQLite security source changed since the accepted {label} inventory.")


def sequence_snapshot(connection: Any, table: str) -> dict[str, Any]:
    seq_name = str(connection.execute("SELECT pg_get_serial_sequence(?, 'id')", (f"xaciona.{table}",)).fetchone()[0] or "")
    if not seq_name:
        return {"found": False, "safe": False, "sequence": None}
    row = connection.execute(
        "SELECT last_value,is_called FROM " + seq_name
    ).fetchone()
    max_id = int(connection.execute(f"SELECT COALESCE(MAX(id),0) FROM xaciona.{table}").fetchone()[0])
    last_value = int(row[0])
    is_called = bool(row[1])
    next_value = last_value + 1 if is_called else last_value
    return {"found": True, "sequence": seq_name, "last_value": last_value, "is_called": is_called,
            "max_id": max_id, "next_value": next_value, "safe": next_value > max_id}


def advance_sequence(connection: Any, table: str) -> dict[str, Any]:
    sequence = sequence_snapshot(connection, table)
    if not sequence["found"]:
        raise RuntimeError(f"The identity sequence for {table} is missing.")
    max_id = int(sequence["max_id"])
    connection.execute(
        "SELECT setval(pg_get_serial_sequence(?, 'id'), ?, ?)",
        (f"xaciona.{table}", max(1, max_id), max_id > 0),
    )
    after = sequence_snapshot(connection, table)
    if not after["safe"]:
        raise RuntimeError(f"The identity sequence for {table} is not safe after migration.")
    return after


def acquire_advisory_xact_lock(connection: Any, lock_key: tuple[int, int]) -> None:
    """Acquire a namespaced PostgreSQL transaction lock using its valid 2-key API.

    PostgreSQL exposes pg_advisory_xact_lock(BIGINT) and
    pg_advisory_xact_lock(INTEGER, INTEGER). Keeping the pair explicit avoids
    accidentally issuing a non-existent three-argument overload.
    """
    if (not isinstance(lock_key, tuple) or len(lock_key) != 2
            or any(type(value) is not int or not -(2**31) <= value < 2**31 for value in lock_key)):
        raise ValueError("PG-7 advisory lock keys must be a pair of signed 32-bit integers.")
    connection.execute("SELECT pg_advisory_xact_lock(?, ?)", lock_key)


def target_identity(connection: Any, target_database: str, *, read_only: bool) -> dict[str, Any]:
    row = connection.execute("SELECT current_database(),session_user,current_user,current_setting('transaction_read_only')").fetchone()
    result = {"database": str(row[0]), "session_role": str(row[1]), "effective_role": str(row[2]), "transaction_read_only": str(row[3]) == "on"}
    if result["database"] != target_database or result["session_role"] != "xaciona_migrator" or result["effective_role"] != "xaciona_owner":
        raise RuntimeError("PostgreSQL target identity does not match the PG-7 migration contract.")
    if read_only and not result["transaction_read_only"]:
        raise RuntimeError("PG-7 verification transaction is not read-only.")
    return result
