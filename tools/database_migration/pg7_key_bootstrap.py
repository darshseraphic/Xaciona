"""PG-7.2 cryptographic key continuity and target integrity-marker bootstrap.

The three existing key files are never copied, replaced, generated, chmod'ed,
or reported. PG-7.2 only provisions the two verified key-integrity marker rows
from the read-only SQLite source into the isolated PostgreSQL staging target.
It preserves the target's existing bootstrap_completed setting and refuses to
initialize the audit chain (that belongs to PG-7.5 after history is migrated).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from cryptography.fernet import Fernet

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration.pg7_preflight import (
    KEYS,
    _audit_chain_status,
    _digest_table,
    _source_totp_material,
)

PHASE = "PG-7.2"
REPORT_VERSION = 1
TARGET_DATABASE_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
MARKER_KEYS = ("audit_key_check", "rate_limit_key_check")


class PG72Error(RuntimeError):
    """Safe PG-7.2 operator error; must not include marker or key contents."""


@dataclass(frozen=True)
class SourceMarker:
    key: str
    value: str
    updated_at: int
    updated_by_user_id: int | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_regular_file(path: Path, expected_size: int | None = None) -> bytes:
    absolute = Path(os.path.abspath(os.fspath(path)))
    for parent in reversed((absolute, *absolute.parents)):
        try:
            info = parent.lstat()
        except FileNotFoundError as exc:
            raise PG72Error("A required cryptographic key path is missing.") from exc
        except OSError as exc:
            raise PG72Error("A cryptographic key path could not be inspected safely.") from exc
        attrs = int(getattr(info, "st_file_attributes", 0))
        if stat.S_ISLNK(info.st_mode) or (attrs & 0x400):
            raise PG72Error("A cryptographic key path contains a link or reparse point.")
    info = absolute.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise PG72Error("A cryptographic key path is not a regular file.")
    try:
        data = absolute.read_bytes()
    except OSError as exc:
        raise PG72Error("A cryptographic key could not be read.") from exc
    if expected_size is not None and len(data) != expected_size:
        raise PG72Error("A cryptographic key has an invalid size; restore the matching backup.")
    return data


def _open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    absolute = Path(os.path.abspath(os.fspath(path)))
    if not absolute.is_file():
        raise PG72Error("The configured SQLite source database is unavailable.")
    uri = absolute.as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        if int(conn.execute("PRAGMA query_only").fetchone()[0]) != 1:
            conn.close()
            raise PG72Error("SQLite read-only enforcement could not be confirmed.")
        conn.execute("BEGIN")
        return conn
    except PG72Error:
        raise
    except sqlite3.Error as exc:
        raise PG72Error("SQLite security source could not be opened read-only.") from exc


def _marker_from_source(conn: sqlite3.Connection, table: str, key: str) -> SourceMarker:
    allowed = {
        ("security_state", "audit_key_check"),
        ("server_settings", "rate_limit_key_check"),
        ("security_state", "bootstrap_completed"),
    }
    if (table, key) not in allowed:
        raise PG72Error("Internal PG-7.2 marker allowlist validation failed.")
    columns = {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')}
    if not {"key", "value", "updated_at"}.issubset(columns):
        raise PG72Error("A source integrity-marker table is missing required columns.")
    select_columns = "key,value,updated_at"
    if table == "server_settings" and "updated_by_user_id" in columns:
        select_columns += ",updated_by_user_id"
    rows = conn.execute(
        f'SELECT {select_columns} FROM "{table}" WHERE key=?', (key,)
    ).fetchall()
    if len(rows) != 1:
        raise PG72Error("A required source integrity marker is missing or duplicated.")
    row = rows[0]
    updater = row["updated_by_user_id"] if "updated_by_user_id" in row.keys() else None
    return SourceMarker(
        key=str(row["key"]), value=str(row["value"]), updated_at=int(row["updated_at"]),
        updated_by_user_id=None if updater is None else int(updater),
    )


def _validate_pg71_report(path: Path, target_database: str, data_dir: Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PG72Error("The PG-7.1 report could not be read or parsed.") from exc
    if report.get("phase") != "PG-7.1" or report.get("mode") != "read_only_preflight":
        raise PG72Error("The supplied report is not a PG-7.1 read-only preflight report.")
    if report.get("status") not in {"ready_for_pg7_2", "ready_for_pg7_2_with_warnings"}:
        raise PG72Error("PG-7.1 did not approve the source for key-continuity work.")
    if report.get("issues"):
        raise PG72Error("PG-7.1 contains blocking security findings.")
    if any(report.get(name) is not False for name in (
        "writes_performed", "sqlite_source_modified", "postgresql_data_modified",
        "key_files_modified", "production_cutover_authorized",
    )):
        raise PG72Error("PG-7.1 report does not preserve its read-only safety assertions.")
    target = report.get("target", {})
    if target.get("database") != target_database:
        raise PG72Error("PG-7.1 report targets a different PostgreSQL staging database.")
    source = report.get("source", {})
    if source.get("backend") != "sqlite" or source.get("read_only") is not True:
        raise PG72Error("PG-7.1 report does not confirm a read-only SQLite source.")
    key_state = source.get("keys_and_integrity", {})
    if key_state.get("key_marker_validation", {}).get("audit") != "verified":
        raise PG72Error("PG-7.1 did not verify the source audit-key marker.")
    if key_state.get("key_marker_validation", {}).get("rate_limit") != "verified":
        raise PG72Error("PG-7.1 did not verify the source rate-limit-key marker.")
    if key_state.get("audit_chain", {}).get("status") != "verified":
        raise PG72Error("PG-7.1 did not verify the source audit chain.")
    if key_state.get("totp_ciphertexts", {}).get("status") != "verified" or int(
        key_state.get("totp_ciphertexts", {}).get("decrypt_failures", 1)
    ) != 0:
        raise PG72Error("PG-7.1 did not verify existing encrypted TOTP material.")
    if target.get("totp_user_material", {}).get("matches_source") is not True:
        raise PG72Error("PG-4 TOTP user material does not match between SQLite and PostgreSQL.")
    if target.get("session_role") != "xaciona_migrator" or target.get("effective_role") != "xaciona_owner":
        raise PG72Error("PG-7.1 did not inspect PostgreSQL using the required migrator/owner identities.")
    if target.get("transaction_read_only") is not True:
        raise PG72Error("PG-7.1 target inspection was not read-only.")
    key_files = key_state.get("files", {})
    for key_name in ("audit", "rate_limit", "totp"):
        item = key_files.get(key_name, {})
        if item.get("present") is not True or item.get("format_valid") is not True:
            raise PG72Error(f"PG-7.1 did not validate the existing {key_name} key file.")
        if item.get("acl", {}).get("status") != "secure":
            raise PG72Error(f"PG-7.1 did not verify the {key_name} key-file ACL.")
    if key_state.get("data_directory_acl", {}).get("status") != "secure":
        raise PG72Error("PG-7.1 did not verify the XACIONA data-directory ACL.")
    app_role = target.get("application_role", {})
    if app_role.get("role_restricted") is not True or app_role.get("audit_privileges_absent") is not True:
        raise PG72Error("PG-7.1 did not confirm the restricted application-role audit boundary.")
    if app_role.get("migration_ledger_access") is not False:
        raise PG72Error("PG-7.1 did not confirm migration-ledger isolation.")
    pg6 = report.get("prerequisites", {}).get("pg6", {})
    if pg6.get("data_report", {}).get("status") not in {"passed_with_scope_exclusions", "passed"}:
        raise PG72Error("PG-6 data verification prerequisite is not accepted.")
    if pg6.get("runtime_report", {}).get("status") != "passed":
        raise PG72Error("PG-6 runtime acceptance prerequisite did not pass.")
    return {
        "generated_at": report.get("generated_at"),
        "status": report.get("status"),
        "source_audit_chain_verified": True,
        "source_key_markers_verified": True,
        "totp_ciphertexts_verified": True,
        "target_totp_material_matches": True,
        "data_directory_name": data_dir.name,
    }


def _source_material(sqlite_path: Path, data_dir: Path) -> tuple[dict[str, SourceMarker], dict[str, Any], dict[str, Any]]:
    audit_key = _safe_regular_file(data_dir / "audit.key", 32)
    rate_key = _safe_regular_file(data_dir / "rate_limit.key", 32)
    totp_key = _safe_regular_file(data_dir / "totp.key", 44)
    try:
        fernet = Fernet(totp_key)
    except Exception as exc:
        raise PG72Error("The existing TOTP key is not a valid Fernet key.") from exc

    source = _open_sqlite_readonly(sqlite_path)
    try:
        audit_marker = _marker_from_source(source, "security_state", "audit_key_check")
        rate_marker = _marker_from_source(source, "server_settings", "rate_limit_key_check")
        bootstrap = _marker_from_source(source, "security_state", "bootstrap_completed")
        if bootstrap.value not in {"0", "1"}:
            raise PG72Error("The source bootstrap_completed value is not a recognized boolean state.")
        expected_audit = hmac.new(audit_key, KEYS["audit"]["marker_domain"], hashlib.sha256).hexdigest()
        expected_rate = hmac.new(rate_key, KEYS["rate_limit"]["marker_domain"], hashlib.sha256).hexdigest()
        if not hmac.compare_digest(audit_marker.value, expected_audit):
            raise PG72Error("The source audit key does not match its SQLite integrity marker.")
        if not hmac.compare_digest(rate_marker.value, expected_rate):
            raise PG72Error("The source rate-limit key does not match its SQLite integrity marker.")
        if not HEX_64_RE.fullmatch(audit_marker.value) or not HEX_64_RE.fullmatch(rate_marker.value):
            raise PG72Error("A source key-integrity marker has an invalid format.")
        if rate_marker.updated_by_user_id is not None:
            raise PG72Error("The source rate-limit integrity marker has an unexpected user attribution.")

        # Re-check TOTP decryptability and compute the same ordered user-material
        # digest used by PG-7.1. No plaintext secret is returned or reported.
        totp_material = _source_totp_material(source)
        active = pending = checked = 0
        rows = source.execute(
            "SELECT totp_enabled,totp_secret_enc,totp_pending_secret_enc "
            "FROM users WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL"
        ).fetchall()
        for row in rows:
            for field in ("totp_secret_enc", "totp_pending_secret_enc"):
                value = row[field]
                if value is None or len(value) == 0:
                    continue
                checked += 1
                try:
                    fernet.decrypt(bytes(value) if not isinstance(value, str) else value.encode("ascii"))
                except Exception as exc:
                    raise PG72Error("An existing encrypted TOTP secret cannot be decrypted with the original key.") from exc
                if field == "totp_secret_enc":
                    active += 1
                else:
                    pending += 1

        # Independently re-verify the existing audit chain with the unmodified
        # application verifier, pointing it at this exact source key file.
        from app import audit as audit_module
        previous_path = audit_module.AUDIT_KEY_PATH
        audit_module.AUDIT_KEY_PATH = data_dir / "audit.key"
        try:
            audit_result = audit_module.verify_chain(source)
        finally:
            audit_module.AUDIT_KEY_PATH = previous_path
        if audit_result.get("status") != "verified":
            raise PG72Error("The source audit chain failed the existing application verifier.")

        # Only allow known source state. PG-7.2 carries the key markers; the
        # housekeeping timestamp is reserved for PG-7.3 and app settings are
        # outside this phase.
        return {
            "audit": audit_marker,
            "rate_limit": rate_marker,
            "bootstrap_completed": bootstrap,
        }, {
            "audit_key_present_and_valid": True,
            "rate_limit_key_present_and_valid": True,
            "totp_key_present_and_valid": True,
            "totp_encrypted_values_decrypted": checked,
            "totp_active_secrets_decrypted": active,
            "totp_pending_secrets_decrypted": pending,
            "totp_source_user_material_rows": int(totp_material["users"]),
            "audit_chain_status": "verified",
            "audit_chain_checked_events": int(audit_result.get("checked_events", 0)),
            "audit_chain_last_event_id": int(audit_result.get("last_event_id", 0)),
            "keys_copied": False,
            "keys_modified": False,
        }, totp_material
    finally:
        try:
            source.rollback()
        except Exception:
            pass
        source.close()


def _pg_identity(conn: Any, expected_database: str, *, read_only: bool) -> dict[str, Any]:
    if read_only:
        conn.execute("SET TRANSACTION READ ONLY")
    conn.execute("SET LOCAL ROLE xaciona_owner")
    conn.execute("SET LOCAL search_path TO xaciona")
    row = conn.execute(
        "SELECT current_database() AS database_name, session_user AS session_role, "
        "current_user AS effective_role, current_setting('transaction_read_only') AS read_only, "
        "current_schema() AS schema_name"
    ).fetchone()
    if row is None:
        raise PG72Error("PostgreSQL target identity could not be validated.")
    result = {
        "database": str(row["database_name"]),
        "session_role": str(row["session_role"]),
        "effective_role": str(row["effective_role"]),
        "transaction_read_only": str(row["read_only"]).lower() == "on",
        "schema": str(row["schema_name"]),
    }
    if result["database"] != expected_database or result["session_role"] != "xaciona_migrator" or result["effective_role"] != "xaciona_owner" or result["schema"] != "xaciona":
        raise PG72Error("PostgreSQL staging database or migrator/owner role identity is unexpected.")
    if result["transaction_read_only"] != read_only:
        raise PG72Error("PostgreSQL transaction read/write mode does not match the requested PG-7.2 mode.")
    return result


def _one_target_marker(conn: Any, table: str, key: str) -> dict[str, Any] | None:
    if (table, key) not in {
        ("security_state", "audit_key_check"),
        ("security_state", "bootstrap_completed"),
        ("server_settings", "rate_limit_key_check"),
    }:
        raise PG72Error("Internal PG-7.2 target marker allowlist validation failed.")
    row = conn.execute(
        f"SELECT key,value,updated_at FROM xaciona.{table} WHERE key=?", (key,)
    ).fetchone()
    if row is None:
        return None
    return {"key": str(row["key"]), "value": str(row["value"]), "updated_at": int(row["updated_at"])}


def _target_empty_security_state(conn: Any) -> dict[str, int]:
    counts = {}
    for table in (
        "rate_limit_buckets", "security_events", "security_audit_events",
        "security_audit_checkpoints", "security_audit_chain_state",
        "security_audit_alerts", "totp_recovery_codes", "security_verification_grants",
    ):
        row = conn.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()
        counts[table] = int(row["n"])
    return counts


def _validate_target_totp(conn: Any, fernet: Fernet) -> dict[str, int]:
    rows = conn.execute(
        "SELECT id,totp_enabled,totp_secret_enc,totp_pending_secret_enc "
        "FROM xaciona.users ORDER BY id"
    ).fetchall()
    checked = active = pending = 0
    for row in rows:
        for field in ("totp_secret_enc", "totp_pending_secret_enc"):
            value = row[field]
            if value is None or len(value) == 0:
                continue
            checked += 1
            try:
                fernet.decrypt(bytes(value) if not isinstance(value, str) else value.encode("ascii"))
            except Exception as exc:
                raise PG72Error("A PostgreSQL user TOTP secret cannot be decrypted with the original TOTP key.") from exc
            if field == "totp_secret_enc":
                active += 1
            else:
                pending += 1
    return {"users": len(rows), "encrypted_values_decrypted": checked,
            "active_secrets_decrypted": active, "pending_secrets_decrypted": pending}


def _plan(source_markers: Mapping[str, SourceMarker], bootstrap_source: SourceMarker,
          target_rows: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    bootstrap_target = target_rows["bootstrap_completed"]
    if bootstrap_target is None:
        raise PG72Error("The PG-4 bootstrap_completed marker is missing from PostgreSQL; PG-7.2 will not recreate it.")
    if not hmac.compare_digest(bootstrap_target["value"], bootstrap_source.value):
        raise PG72Error("The existing PostgreSQL bootstrap_completed value differs from SQLite; refusing to overwrite it.")

    actions: dict[str, str] = {}
    for name, target_key in (("audit", "audit_key_check"), ("rate_limit", "rate_limit_key_check")):
        target = target_rows[target_key]
        source = source_markers[name]
        if target is None:
            actions[target_key] = "insert_verified_source_marker"
        elif hmac.compare_digest(target["value"], source.value):
            actions[target_key] = "already_present_and_verified"
        else:
            raise PG72Error(f"The PostgreSQL {target_key} marker conflicts with the original key; refusing to overwrite it.")
    return {
        "bootstrap_completed": "preserved_and_value_matches_source",
        "audit_key_check": actions["audit_key_check"],
        "rate_limit_key_check": actions["rate_limit_key_check"],
    }


def _marker_verification_result(
    current: Mapping[str, Any] | None,
    expected: SourceMarker,
    *,
    allow_missing_as_planned: bool,
) -> str:
    """Describe a target marker without treating a dry-run omission as failure.

    A dry-run must not write marker rows, so an absent target marker is a planned
    insertion when the preflight plan says it is safe to insert. Apply and
    verify-only, by contrast, require the marker to exist and match.
    """
    if current is None:
        return "planned_insert" if allow_missing_as_planned else "missing_or_mismatch"
    if not hmac.compare_digest(str(current.get("value", "")), expected.value):
        return "missing_or_mismatch"
    return "verified"


def _apply_markers(conn: Any, source_markers: Mapping[str, SourceMarker]) -> dict[str, str]:
    inserted: dict[str, str] = {}
    audit = source_markers["audit"]
    rate = source_markers["rate_limit"]
    cursor = conn.execute(
        "INSERT INTO xaciona.security_state (key,value,updated_at) "
        "VALUES (?,?,?) ON CONFLICT (key) DO NOTHING RETURNING key",
        (audit.key, audit.value, audit.updated_at),
    )
    inserted["audit_key_check"] = "inserted" if cursor.fetchone() is not None else "already_present"
    cursor = conn.execute(
        "INSERT INTO xaciona.server_settings (key,value,updated_at,updated_by_user_id) "
        "VALUES (?,?,?,NULL) ON CONFLICT (key) DO NOTHING RETURNING key",
        (rate.key, rate.value, rate.updated_at),
    )
    inserted["rate_limit_key_check"] = "inserted" if cursor.fetchone() is not None else "already_present"

    audit_after = _one_target_marker(conn, "security_state", "audit_key_check")
    rate_after = _one_target_marker(conn, "server_settings", "rate_limit_key_check")
    if audit_after is None or not hmac.compare_digest(audit_after["value"], audit.value):
        raise PG72Error("The PostgreSQL audit-key marker failed post-insert verification.")
    if rate_after is None or not hmac.compare_digest(rate_after["value"], rate.value):
        raise PG72Error("The PostgreSQL rate-limit marker failed post-insert verification.")
    return inserted


def run_pg72(*, sqlite_path: Path, data_directory: Path, pg71_report: Path,
             mode: str, apply_report: Path | None = None) -> dict[str, Any]:
    if mode not in {"dry_run", "apply", "verify_only"}:
        raise PG72Error("Unsupported PG-7.2 execution mode.")
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator":
        raise PG72Error("PG-7.2 requires the xaciona_migrator PostgreSQL identity.")
    if not TARGET_DATABASE_RE.fullmatch(settings.postgres_database):
        raise PG72Error("PG-7.2 requires an isolated xaciona_pg42_<suffix> staging database.")
    host = settings.postgres_host.strip().strip("[]")
    try:
        import ipaddress
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    from tools.database_migration.pg7_rehearsal_target import permits_disposable_port
    if not loopback or (settings.postgres_port != 5432 and not permits_disposable_port(settings)):
        raise PG72Error("PG-7.2 only permits the local staging PostgreSQL listener on loopback port 5432.")

    sqlite_path = Path(os.path.abspath(os.fspath(sqlite_path)))
    data_directory = Path(os.path.abspath(os.fspath(data_directory)))
    if sqlite_path.parent != data_directory or sqlite_path.name != "officechat.db":
        raise PG72Error("PG-7.2 expects officechat.db directly inside the configured XACIONA data directory.")
    if Path(settings.data_dir).resolve() != data_directory.resolve():
        raise PG72Error("PG-7.2 PostgreSQL application data directory differs from the verified source key directory.")

    pg71 = _validate_pg71_report(pg71_report, settings.postgres_database, data_directory)
    source_markers, key_checks, source_totp_material = _source_material(sqlite_path, data_directory)
    totp_key = _safe_regular_file(data_directory / "totp.key", 44)
    fernet = Fernet(totp_key)
    source_bootstrap = source_markers["bootstrap_completed"]

    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as target:
            identity = _pg_identity(target, settings.postgres_database, read_only=(mode != "apply"))
            target_rows = {
                "audit_key_check": _one_target_marker(target, "security_state", "audit_key_check"),
                "rate_limit_key_check": _one_target_marker(target, "server_settings", "rate_limit_key_check"),
                "bootstrap_completed": _one_target_marker(target, "security_state", "bootstrap_completed"),
            }
            plan = _plan(source_markers, source_bootstrap, target_rows)
            security_counts = _target_empty_security_state(target)
            unexpected = {name: count for name, count in security_counts.items() if count != 0}
            if unexpected:
                raise PG72Error("The PostgreSQL security target is no longer empty; PG-7.2 refuses to overlap another initialization or migration.")
            target_totp = _validate_target_totp(target, fernet)
            source_totp_count = int(key_checks["totp_encrypted_values_decrypted"])
            target_user_count, target_user_digest = _digest_table(
                target, "users",
                ("id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter"),
                schema="xaciona",
            )
            if (target_totp["encrypted_values_decrypted"] != source_totp_count
                    or target_user_count != int(source_totp_material["users"])
                    or target_user_digest != str(source_totp_material["sha256"])):
                raise PG72Error("PostgreSQL TOTP ciphertext/flag material differs from the verified SQLite source.")

            inserts = {"audit_key_check": "not_run", "rate_limit_key_check": "not_run"}
            if mode == "apply":
                # Lock the bootstrap row and marker tables so another migration
                # process cannot race the idempotent inserts. This does not
                # initialize the audit chain or touch operational security data.
                target.execute(
                    "SELECT key FROM xaciona.security_state WHERE key='bootstrap_completed' FOR UPDATE"
                ).fetchone()
                target.execute("LOCK TABLE xaciona.security_state IN SHARE ROW EXCLUSIVE MODE")
                target.execute("LOCK TABLE xaciona.server_settings IN SHARE ROW EXCLUSIVE MODE")
                # Re-read after locks to protect against a concurrent marker write.
                locked_rows = {
                    "audit_key_check": _one_target_marker(target, "security_state", "audit_key_check"),
                    "rate_limit_key_check": _one_target_marker(target, "server_settings", "rate_limit_key_check"),
                    "bootstrap_completed": _one_target_marker(target, "security_state", "bootstrap_completed"),
                }
                plan = _plan(source_markers, source_bootstrap, locked_rows)
                inserts = _apply_markers(target, source_markers)
                # The backend transaction commits only after this scope exits.

            # Verify the marker state in this transaction for all modes.
            after_audit = _one_target_marker(target, "security_state", "audit_key_check")
            after_rate = _one_target_marker(target, "server_settings", "rate_limit_key_check")
            after_bootstrap = _one_target_marker(target, "security_state", "bootstrap_completed")
            after = {
                "audit_key_check": _marker_verification_result(
                    after_audit, source_markers["audit"],
                    allow_missing_as_planned=(mode == "dry_run"),
                ),
                "rate_limit_key_check": _marker_verification_result(
                    after_rate, source_markers["rate_limit"],
                    allow_missing_as_planned=(mode == "dry_run"),
                ),
                "bootstrap_completed": (
                    "preserved"
                    if after_bootstrap is not None
                    and hmac.compare_digest(after_bootstrap["value"], source_bootstrap.value)
                    else "missing_or_mismatch"
                ),
            }
            if any(value == "missing_or_mismatch" for value in after.values()):
                raise PG72Error("PostgreSQL key-marker verification failed; the transaction will be rolled back.")
            chain_counts = {
                table: int(target.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()["n"])
                for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state")
            }
            if any(chain_counts.values()):
                raise PG72Error("PG-7.2 detected an initialized target audit chain; refusing to alter its state before PG-7.5.")
            report = {
                "report_version": REPORT_VERSION,
                "phase": PHASE,
                "mode": mode,
                "generated_at": _utc_now(),
                "status": "ready_for_apply" if mode == "dry_run" else "passed",
                "issues": [],
                "writes_performed": bool(mode == "apply" and any(value == "inserted" for value in inserts.values())),
                "data_transaction_committed": mode == "apply",
                "sqlite_source_modified": False,
                "key_files_modified": False,
                "key_files_copied": False,
                "audit_chain_initialized": False,
                "production_cutover_authorized": False,
                "redis": {"used": False, "required": False, "authoritative": False},
                "preflight_reference": pg71,
                "cryptographic_continuity": key_checks,
                "source_markers": {
                    "audit_key_check": "verified_against_original_audit_key",
                    "rate_limit_key_check": "verified_against_original_rate_limit_key",
                    "bootstrap_completed": "read_and_preserved",
                    "source_server_settings_other_keys_modified": False,
                },
                "target": {
                    "database": settings.postgres_database,
                    "session_role": identity["session_role"],
                    "effective_role": identity["effective_role"],
                    "transaction_read_only": identity["transaction_read_only"],
                    "schema": identity["schema"],
                    "bootstrap_completed_matches_source": True,
                    "marker_plan": plan,
                    "marker_results": after,
                    "marker_insert_results": inserts,
                    "audit_chain_rows": chain_counts,
                    "security_operational_rows_before_pg73_pg75": security_counts,
                    "totp_user_material": {**target_totp, "matches_source": True},
                },
                "scope_exclusions": [
                    "No cryptographic key file is copied, generated, rotated, or modified.",
                    "Only audit_key_check and rate_limit_key_check integrity-marker rows are bootstrapped.",
                    "bootstrap_completed is verified and preserved; it is not rewritten.",
                    "rate_limit_last_cleanup_at remains for PG-7.3 rate-limit state migration.",
                    "storage_limit_gb and other non-security settings are outside PG-7.2.",
                    "No audit events, checkpoints, chain-state rows, buckets, recovery codes or telemetry are migrated in PG-7.2.",
                    "Audit chain initialization is deferred until PG-7.5 imports and verifies the original chain.",
                ],
            }
            if mode == "verify_only":
                if apply_report is None:
                    raise PG72Error("PG-7.2 verify-only requires the original PG-7.2 apply report.")
                try:
                    applied = json.loads(apply_report.read_text(encoding="utf-8"))
                except Exception as exc:
                    raise PG72Error("The original PG-7.2 apply report could not be read.") from exc
                if applied.get("phase") != PHASE or applied.get("mode") != "apply" or applied.get("status") != "passed":
                    raise PG72Error("The supplied PG-7.2 apply report is not a successful apply record.")
                applied_target = applied.get("target", {})
                applied_results = applied_target.get("marker_results", {})
                if (applied_target.get("database") != settings.postgres_database
                        or applied.get("data_transaction_committed") is not True
                        or applied.get("sqlite_source_modified") is not False
                        or applied.get("key_files_modified") is not False
                        or applied.get("audit_chain_initialized") is not False
                        or applied.get("production_cutover_authorized") is not False
                        or applied_results.get("audit_key_check") != "verified"
                        or applied_results.get("rate_limit_key_check") != "verified"
                        or applied_results.get("bootstrap_completed") != "preserved"):
                    raise PG72Error("The supplied PG-7.2 apply report does not match this target's safe marker-bootstrap contract.")
                report["apply_reference"] = {
                    "generated_at": applied.get("generated_at"),
                    "phase": applied.get("phase"),
                    "status": applied.get("status"),
                }
                report["writes_performed"] = False
                report["data_transaction_committed"] = False
                report["status"] = "passed"
        return report
    finally:
        backend.close()


def write_report(path: Path, report: Mapping[str, Any]) -> None:
    path = Path(os.path.abspath(os.fspath(path)))
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    if len(payload) > 1_000_000:
        raise PG72Error("PG-7.2 sanitized report exceeds the configured size limit.")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise PG72Error("The requested PG-7.2 report already exists; use a new report filename.") from exc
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
        raise PG72Error("The sanitized PG-7.2 report could not be written.") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.2 cryptographic key continuity and marker bootstrap")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--data-directory", type=Path, required=True)
    parser.add_argument("--pg71-report", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--mode", choices=("dry-run", "apply", "verify-only"), default="dry-run")
    parser.add_argument("--apply-report", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_pg72(
            sqlite_path=args.sqlite_path,
            data_directory=args.data_directory,
            pg71_report=args.pg71_report,
            mode=args.mode.replace("-", "_"),
            apply_report=args.apply_report,
        )
        write_report(args.report, report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
        print(f"Report: {args.report}")
        print(f"PG-7.2 status: {report['status']}")
        return 0 if report["status"] in {"ready_for_apply", "passed"} else 2
    except PG72Error as exc:
        print(f"PG-7.2 blocked safely: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"PG-7.2 failed safely ({type(exc).__name__}).", file=sys.stderr)
        return 2


__all__ = ["PG72Error", "SourceMarker", "run_pg72", "write_report", "build_parser", "main"]
