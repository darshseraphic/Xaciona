"""PG-7.2 staging-key provisioning addendum.

Copies the already-verified audit, rate-limit and TOTP keys from the protected
SQLite source data directory into the isolated PostgreSQL application data
root. Never creates/replaces source keys or overwrites destination keys. A
staging marker keeps PostgreSQL application startup blocked until PG-7.5 has
imported and verified the original audit chain.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from cryptography.fernet import Fernet

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration.pg7_preflight import KEYS, _hash_record

PHASE = "PG-7.2-key-provisioning"
REPORT_VERSION = 1
MARKER_DESCRIPTOR = ".xaciona-pg7-staging"
MARKER_PENDING = ".xaciona-pg7-audit-chain-import-pending"
MARKER_READY = ".xaciona-pg7-audit-chain-ready"
QUARANTINE_DIRECTORY = ".pg7-key-quarantine"
TARGET_RE = re.compile(r"^xaciona_pg42_[a-z0-9_]+$")
KEYS_ORDER = ("audit", "rate_limit", "totp")
TOTP_COLUMNS = ("id", "totp_enabled", "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter")


class PG72ProvisionError(RuntimeError):
    """Sanitized, operator-safe provisioning error."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_regular_no_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
        raise PG72ProvisionError("A key or staging marker path is a symbolic link/reparse point.")
    if not stat.S_ISREG(info.st_mode):
        raise PG72ProvisionError("A key or staging marker path is not a regular file.")
    return True


def _safe_key(path: Path, expected_size: int | None) -> bytes:
    if not _is_regular_no_reparse(path):
        raise PG72ProvisionError(f"A required original key is missing: {path.name}.")
    try:
        value = path.read_bytes()
    except OSError as exc:
        raise PG72ProvisionError(f"A required original key cannot be read: {path.name}.") from exc
    if expected_size is not None and len(value) != expected_size:
        raise PG72ProvisionError(f"An original key has an invalid format: {path.name}.")
    if path.name == "totp.key":
        try:
            Fernet(value)
        except Exception as exc:
            raise PG72ProvisionError("The original TOTP key is not a valid Fernet key.") from exc
    return value


def _open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    path = path.resolve(strict=True)
    if not path.is_file():
        raise PG72ProvisionError("The SQLite source database is not a regular file.")
    try:
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        if int(conn.execute("PRAGMA query_only").fetchone()[0]) != 1:
            conn.close()
            raise PG72ProvisionError("SQLite read-only mode could not be confirmed.")
        conn.execute("BEGIN")
        return conn
    except PG72ProvisionError:
        raise
    except sqlite3.Error as exc:
        raise PG72ProvisionError("The SQLite source could not be opened read-only.") from exc


def _read_source_marker(conn: sqlite3.Connection, table: str, key: str) -> str:
    if (table, key) not in {
        ("security_state", "audit_key_check"),
        ("security_state", "bootstrap_completed"),
        ("server_settings", "rate_limit_key_check"),
    }:
        raise PG72ProvisionError("Internal marker allowlist validation failed.")
    rows = conn.execute(f'SELECT value FROM "{table}" WHERE key=?', (key,)).fetchall()
    if len(rows) != 1:
        raise PG72ProvisionError(f"The source integrity marker is missing or duplicated: {key}.")
    return str(rows[0][0])


def _read_report_object(path: Path, label: str) -> dict[str, Any]:
    """Read a sanitized phase report and require a JSON object at its root."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        raise PG72ProvisionError(f"The required {label} report could not be read.") from exc
    if not isinstance(payload, dict):
        raise PG72ProvisionError(f"The required {label} report is not a JSON object.")
    return payload


def _report_object(parent: Mapping[str, Any], key: str) -> dict[str, Any]:
    """Return a nested report object, rejecting malformed report structure."""
    value = parent.get(key)
    if not isinstance(value, dict):
        raise PG72ProvisionError("A required security report section is missing or malformed.")
    return value


def _validate_reports(pg71_path: Path, pg72_apply_path: Path, target_db: str, source_db: Path) -> dict[str, Any]:
    """Validate the exact PG-7.1 and marker-bootstrap evidence before key staging.

    This gate is deliberately stricter than checking a top-level status string:
    it binds both reports to the requested PostgreSQL target, confirms that
    PG-7.1 actually verified the source cryptographic state, and confirms that
    PG-7.2 committed only the two integrity-marker rows while leaving the
    audit chain uninitialized.
    """
    pg71 = _read_report_object(pg71_path, "PG-7.1")
    pg72_apply = _read_report_object(pg72_apply_path, "PG-7.2 marker-bootstrap Apply")

    pg71_source = _report_object(pg71, "source")
    pg71_target = _report_object(pg71, "target")
    pg71_integrity = _report_object(pg71_source, "integrity")
    pg71_keys = _report_object(pg71_source, "keys_and_integrity")
    pg71_audit = _report_object(pg71_keys, "audit_chain")
    pg71_key_markers = _report_object(pg71_keys, "key_marker_validation")
    pg71_totp = _report_object(pg71_keys, "totp_ciphertexts")
    pg71_totp_target = _report_object(pg71_target, "totp_user_material")

    accepted_pg71_statuses = {"ready_for_pg7_2", "ready_for_pg7_2_with_warnings"}
    if pg71.get("phase") != "PG-7.1" or pg71.get("status") not in accepted_pg71_statuses:
        raise PG72ProvisionError("The PG-7.1 preflight report is not an accepted report.")
    if any(pg71.get(name) is not False for name in (
        "writes_performed", "sqlite_source_modified", "postgresql_data_modified", "key_files_modified"
    )):
        raise PG72ProvisionError("The PG-7.1 report does not prove a read-only preflight.")
    if pg71_source.get("read_only") is not True or pg71_source.get("database_file_name") != source_db.name:
        raise PG72ProvisionError("The PG-7.1 report refers to a different or non-read-only SQLite source.")
    if pg71_target.get("database") != target_db:
        raise PG72ProvisionError("The PG-7.1 report refers to a different PostgreSQL staging target.")
    if pg71_integrity.get("integrity_check") != "passed" or pg71_integrity.get("foreign_key_violations") != 0:
        raise PG72ProvisionError("The PG-7.1 report does not prove SQLite integrity and foreign-key validation.")
    if pg71_audit.get("status") != "verified":
        raise PG72ProvisionError("The PG-7.1 report does not prove the source audit chain was verified.")
    if pg71_key_markers.get("audit") != "verified" or pg71_key_markers.get("rate_limit") != "verified":
        raise PG72ProvisionError("The PG-7.1 report does not prove both source key markers were verified.")
    if pg71_totp.get("status") != "verified" or pg71_totp_target.get("matches_source") is not True:
        raise PG72ProvisionError("The PG-7.1 report does not prove TOTP ciphertext and target-user continuity.")

    pg72_target = _report_object(pg72_apply, "target")
    marker_results = _report_object(pg72_target, "marker_results")
    chain_rows = _report_object(pg72_target, "audit_chain_rows")
    target_totp = _report_object(pg72_target, "totp_user_material")
    source_markers = _report_object(pg72_apply, "source_markers")

    if (pg72_apply.get("phase") != "PG-7.2" or pg72_apply.get("mode") != "apply"
            or pg72_apply.get("status") != "passed" or pg72_target.get("database") != target_db):
        raise PG72ProvisionError("The PG-7.2 marker-bootstrap Apply report is not accepted for this target.")
    if (pg72_apply.get("data_transaction_committed") is not True
            or pg72_apply.get("sqlite_source_modified") is not False
            or pg72_apply.get("key_files_modified") is not False
            or pg72_apply.get("key_files_copied") is not False
            or pg72_apply.get("audit_chain_initialized") is not False
            or pg72_apply.get("production_cutover_authorized") is not False):
        raise PG72ProvisionError("The PG-7.2 Apply report violates the cryptographic-continuity safety contract.")
    if (marker_results.get("audit_key_check") != "verified"
            or marker_results.get("rate_limit_key_check") != "verified"
            or marker_results.get("bootstrap_completed") != "preserved"
            or pg72_target.get("bootstrap_completed_matches_source") is not True):
        raise PG72ProvisionError("The PG-7.2 Apply report does not prove key-marker continuity.")
    if (source_markers.get("audit_key_check") != "verified_against_original_audit_key"
            or source_markers.get("rate_limit_key_check") != "verified_against_original_rate_limit_key"
            or source_markers.get("bootstrap_completed") != "read_and_preserved"
            or source_markers.get("source_server_settings_other_keys_modified") is not False):
        raise PG72ProvisionError("The PG-7.2 Apply report does not prove source-marker preservation.")
    expected_chain_tables = {
        "security_audit_events", "security_audit_checkpoints", "security_audit_chain_state"
    }
    if set(chain_rows) != expected_chain_tables or any(chain_rows[name] != 0 for name in expected_chain_tables):
        raise PG72ProvisionError("The PostgreSQL audit chain must remain empty until PG-7.5.")
    if target_totp.get("matches_source") is not True:
        raise PG72ProvisionError("The PG-7.2 Apply report does not prove PostgreSQL TOTP material continuity.")
    return pg72_apply


def _target_state(*, target_db: str) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_database != target_db:
        raise PG72ProvisionError("The configured PostgreSQL backend/database does not match the requested staging target.")
    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL ROLE xaciona_owner")
            conn.execute("SET LOCAL search_path TO xaciona")
            identity = conn.execute(
                "SELECT current_database() AS db, session_user AS session_role, current_user AS effective_role, "
                "current_setting('transaction_read_only') AS read_only"
            ).fetchone()
            if (identity is None or identity["db"] != target_db or identity["session_role"] != "xaciona_migrator"
                    or identity["effective_role"] != "xaciona_owner" or str(identity["read_only"]).lower() != "on"):
                raise PG72ProvisionError("PostgreSQL identity or read-only transaction validation failed.")

            def marker(table: str, key: str) -> str | None:
                if (table, key) not in {
                    ("security_state", "audit_key_check"),
                    ("security_state", "bootstrap_completed"),
                    ("server_settings", "rate_limit_key_check"),
                }:
                    raise PG72ProvisionError("Internal PostgreSQL marker allowlist validation failed.")
                row = conn.execute(f"SELECT value FROM xaciona.{table} WHERE key=?", (key,)).fetchone()
                return None if row is None else str(row["value"])

            target_markers = {
                "audit_key_check": marker("security_state", "audit_key_check"),
                "rate_limit_key_check": marker("server_settings", "rate_limit_key_check"),
                "bootstrap_completed": marker("security_state", "bootstrap_completed"),
            }
            chain_counts = {}
            for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state"):
                chain_counts[table] = int(conn.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()["n"])
            target_totp_rows = conn.execute(
                "SELECT id,totp_enabled,totp_secret_enc,totp_pending_secret_enc,totp_last_counter "
                "FROM xaciona.users ORDER BY id"
            ).fetchall()
            # A mismatched staging rate-limit key may only be quarantined if
            # the isolated staging target has never persisted rate-limit state
            # or security telemetry under that key.
            rate_limit_bucket_rows = int(conn.execute(
                "SELECT COUNT(*) AS n FROM xaciona.rate_limit_buckets"
            ).fetchone()["n"])
            security_event_rows = int(conn.execute(
                "SELECT COUNT(*) AS n FROM xaciona.security_events"
            ).fetchone()["n"])
            target_digest = hashlib.sha256()
            for row in target_totp_rows:
                _hash_record(target_digest, tuple(row[col] for col in TOTP_COLUMNS))
            return {
                "markers": target_markers,
                "audit_chain_counts": chain_counts,
                "rate_limit_bucket_rows": rate_limit_bucket_rows,
                "security_event_rows": security_event_rows,
                "totp_digest": target_digest.hexdigest(),
                "totp_users": len(target_totp_rows),
                "identity": {"session_role": identity["session_role"], "effective_role": identity["effective_role"],
                             "transaction_read_only": True},
                "target_totp_rows": target_totp_rows,
            }
    except PG72ProvisionError:
        raise
    except Exception as exc:
        raise PG72ProvisionError("PostgreSQL staging marker or TOTP verification failed safely.") from exc
    finally:
        backend.close()


def _write_new_file_atomic(path: Path, content: bytes) -> None:
    if _is_regular_no_reparse(path):
        existing = path.read_bytes()
        if hmac.compare_digest(existing, content):
            return
        raise PG72ProvisionError(f"Refusing to overwrite a conflicting staging key or marker: {path.name}.")
    temp = path.with_name(f".{path.name}.pg7tmp-{secrets.token_hex(8)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = None
    try:
        fd = os.open(temp, flags, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        # The Windows runner is the supported host. os.rename fails rather than
        # replacing an existing destination on Windows; a racing destination is
        # therefore a hard stop. The pre-check also supports idempotent retries.
        if path.exists():
            raise PG72ProvisionError(f"A staging key appeared during provisioning: {path.name}.")
        os.rename(temp, path)
    except PG72ProvisionError:
        raise
    except Exception as exc:
        raise PG72ProvisionError(f"Could not securely provision staging file {path.name}.") from exc
    finally:
        if fd is not None:
            os.close(fd)
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _parse_report_time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise PG72ProvisionError("The PG-7.2 marker Apply report has no valid generation timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timestamp must include timezone")
        return parsed.astimezone(timezone.utc)
    except Exception as exc:
        raise PG72ProvisionError("The PG-7.2 marker Apply report timestamp is invalid.") from exc


def _validate_stale_rate_limit_candidate(
    path: Path,
    *,
    source_key: bytes,
    marker_apply_report: Mapping[str, Any],
    target_state: Mapping[str, Any],
    operator_opt_in: bool,
    staging_acl_verified: bool,
    staging_process_quiescence_verified: bool,
) -> bytes:
    """Prove a conflicting stage rate key is disposable staging residue.

    The old key is *never deleted*. The caller must atomically move it into a
    private quarantine directory before installing the exact source key.
    """
    if not operator_opt_in:
        raise PG72ProvisionError(
            "A conflicting staging rate_limit.key exists. Explicit stale-key quarantine authorization is required."
        )
    if not staging_acl_verified or not staging_process_quiescence_verified:
        raise PG72ProvisionError(
            "Stale rate-limit key quarantine requires verified staging ACLs and a quiescent staging process check."
        )
    if not _is_regular_no_reparse(path):
        raise PG72ProvisionError("The conflicting staging rate-limit key is not a safe regular file.")
    try:
        existing = path.read_bytes()
        stat_result = path.stat()
    except OSError as exc:
        raise PG72ProvisionError("The conflicting staging rate-limit key cannot be safely inspected.") from exc
    if len(existing) != len(source_key):
        raise PG72ProvisionError("The conflicting staging rate-limit key has an unexpected size; manual investigation is required.")
    if hmac.compare_digest(existing, source_key):
        raise PG72ProvisionError("The staging rate-limit key no longer conflicts; rerun the dry-run without quarantine authorization.")
    if int(target_state.get("rate_limit_bucket_rows", -1)) != 0:
        raise PG72ProvisionError("Staging rate-limit records exist; the conflicting key cannot be quarantined safely.")
    if int(target_state.get("security_event_rows", -1)) != 0:
        raise PG72ProvisionError("Staging security telemetry exists; the conflicting key cannot be quarantined safely.")
    marker_time = _parse_report_time(marker_apply_report.get("generated_at"))
    key_mtime = datetime.fromtimestamp(stat_result.st_mtime, tz=timezone.utc)
    # Require a clear age gap to establish that the stale staging key predates
    # the marker bootstrap. A one-minute margin avoids timestamp-resolution races.
    if key_mtime >= marker_time.replace(microsecond=0):
        raise PG72ProvisionError("The conflicting staging rate-limit key is not older than the marker bootstrap; manual investigation is required.")
    if (marker_time - key_mtime).total_seconds() < 60:
        raise PG72ProvisionError("The conflicting staging rate-limit key is too close in time to marker bootstrap; manual investigation is required.")
    return existing


def _quarantine_then_write_atomic(
    destination: Path,
    content: bytes,
    quarantine_directory: Path,
    expected_existing: bytes,
) -> str:
    """Atomically preserve the old key, then install a new exact-byte key.

    A failure while installing the replacement attempts to restore the old
    key. If restoration also fails, the old key remains preserved in
    quarantine and the PostgreSQL startup guard remains mandatory.
    """
    if not _is_regular_no_reparse(destination):
        raise PG72ProvisionError("The conflicting staging key disappeared before quarantine; rerun dry-run.")
    if not quarantine_directory.exists() or not quarantine_directory.is_dir():
        raise PG72ProvisionError("The protected PG-7 key-quarantine directory is missing.")
    if quarantine_directory.is_symlink() or (getattr(quarantine_directory.lstat(), "st_file_attributes", 0) & 0x400):
        raise PG72ProvisionError("The PG-7 key-quarantine directory is a reparse point.")
    for child in quarantine_directory.iterdir():
        if not re.fullmatch(r"rate_limit\.key\.stale-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.quarantined", child.name):
            raise PG72ProvisionError("The PG-7 key-quarantine directory contains an unexpected artifact.")
        if not _is_regular_no_reparse(child):
            raise PG72ProvisionError("The PG-7 key-quarantine directory contains a non-regular artifact.")
    try:
        current_existing = destination.read_bytes()
    except OSError as exc:
        raise PG72ProvisionError("The conflicting staging key cannot be reread before quarantine.") from exc
    if not hmac.compare_digest(current_existing, expected_existing):
        raise PG72ProvisionError("The conflicting staging key changed after dry-run; no file was moved.")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    quarantine_path = quarantine_directory / f"rate_limit.key.stale-{timestamp}-{secrets.token_hex(6)}.quarantined"
    temp = destination.with_name(f".{destination.name}.pg7tmp-{secrets.token_hex(8)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = None
    moved_old = False
    try:
        fd = os.open(temp, flags, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        # Same-volume rename preserves the stale key byte-for-byte and does
        # not overwrite any existing quarantine artifact.
        os.rename(destination, quarantine_path)
        moved_old = True
        try:
            os.rename(temp, destination)
        except Exception:
            if not destination.exists() and quarantine_path.exists():
                try:
                    os.rename(quarantine_path, destination)
                    moved_old = False
                except Exception as restore_exc:
                    raise PG72ProvisionError(
                        "Replacement failed and the original staging key remains safely quarantined; keep startup blocked and investigate."
                    ) from restore_exc
            raise
        if not hmac.compare_digest(destination.read_bytes(), content):
            raise PG72ProvisionError("The replacement rate-limit key failed exact-byte verification.")
        if not hmac.compare_digest(quarantine_path.read_bytes(), expected_existing):
            raise PG72ProvisionError("The quarantined staging key failed preservation verification.")
        return quarantine_path.name
    except PG72ProvisionError:
        raise
    except Exception as exc:
        raise PG72ProvisionError("Could not safely quarantine and replace the stale staging rate-limit key.") from exc
    finally:
        if fd is not None:
            os.close(fd)
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _read_descriptor(path: Path, target_db: str) -> None:
    if not _is_regular_no_reparse(path):
        return
    try:
        descriptor = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PG72ProvisionError("The staging data descriptor is invalid.") from exc
    if (descriptor.get("format_version") != 1 or descriptor.get("target_database") != target_db
            or descriptor.get("audit_chain_state") != "pending_pg7_5"):
        raise PG72ProvisionError("The existing staging data descriptor conflicts with this PG-7.2 target.")


def _validate_target_marker_values(source_markers: Mapping[str, str], target: Mapping[str, Any]) -> None:
    target_markers = target["markers"]
    for key in ("audit_key_check", "rate_limit_key_check", "bootstrap_completed"):
        if target_markers.get(key) is None or not hmac.compare_digest(str(target_markers[key]), source_markers[key]):
            raise PG72ProvisionError(f"PostgreSQL marker does not match the verified source marker: {key}.")


def run_provisioning(*, sqlite_path: Path, source_data_dir: Path, staging_data_dir: Path,
                     pg71_report: Path, pg72_apply_report: Path, target_db: str,
                     mode: str = "dry_run", report_path: Path | None = None,
                     quarantine_stale_rate_limit_key: bool = False,
                     staging_acl_verified: bool = False,
                     staging_process_quiescence_verified: bool = False) -> dict[str, Any]:
    if mode not in {"dry_run", "apply", "verify_only"}:
        raise PG72ProvisionError("Unsupported PG-7.2 staging-key provisioning mode.")
    if not TARGET_RE.fullmatch(target_db):
        raise PG72ProvisionError("PG-7.2 requires an isolated xaciona_pg42_* PostgreSQL target.")
    sqlite_path = Path(sqlite_path).resolve(strict=True)
    source_data_dir = Path(source_data_dir).resolve(strict=True)
    staging_data_dir = Path(staging_data_dir).resolve(strict=True)
    if not source_data_dir.is_dir() or not staging_data_dir.is_dir():
        raise PG72ProvisionError("The source and staging data directories must already exist.")
    if source_data_dir == staging_data_dir or source_data_dir in staging_data_dir.parents or staging_data_dir in source_data_dir.parents:
        raise PG72ProvisionError("The source and staging data directories must be separate, non-nested roots.")
    marker_apply_report = _validate_reports(Path(pg71_report), Path(pg72_apply_report), target_db, sqlite_path)

    source_keys: dict[str, bytes] = {}
    for name in KEYS_ORDER:
        expected = KEYS[name]["length"]
        source_keys[name] = _safe_key(source_data_dir / KEYS[name]["filename"], expected)
    if len(source_keys["totp"]) != 44:
        raise PG72ProvisionError("The source TOTP key has an invalid format.")
    try:
        fernet = Fernet(source_keys["totp"])
    except Exception as exc:
        raise PG72ProvisionError("The source TOTP key format is invalid.") from exc

    source_conn = _open_sqlite_readonly(sqlite_path)
    try:
        source_markers = {
            "audit_key_check": _read_source_marker(source_conn, "security_state", "audit_key_check"),
            "rate_limit_key_check": _read_source_marker(source_conn, "server_settings", "rate_limit_key_check"),
            "bootstrap_completed": _read_source_marker(source_conn, "security_state", "bootstrap_completed"),
        }
        expected_audit = hmac.new(source_keys["audit"], KEYS["audit"]["marker_domain"], hashlib.sha256).hexdigest()
        expected_rate = hmac.new(source_keys["rate_limit"], KEYS["rate_limit"]["marker_domain"], hashlib.sha256).hexdigest()
        if not hmac.compare_digest(source_markers["audit_key_check"], expected_audit):
            raise PG72ProvisionError("The source audit key does not match its SQLite marker.")
        if not hmac.compare_digest(source_markers["rate_limit_key_check"], expected_rate):
            raise PG72ProvisionError("The source rate-limit key does not match its SQLite marker.")
        source_totp = hashlib.sha256()
        source_rows = source_conn.execute("SELECT " + ",".join(TOTP_COLUMNS) + " FROM users ORDER BY id").fetchall()
        checked_totp = 0
        for row in source_rows:
            _hash_record(source_totp, tuple(row[col] for col in TOTP_COLUMNS))
            for col in ("totp_secret_enc", "totp_pending_secret_enc"):
                token = row[col]
                if token:
                    try:
                        fernet.decrypt(bytes(token) if not isinstance(token, str) else token.encode("ascii"))
                    except Exception as exc:
                        raise PG72ProvisionError("A source TOTP ciphertext cannot be decrypted with the original key.") from exc
                    checked_totp += 1
        source_totp_digest = source_totp.hexdigest()

        # Verify the actual application audit implementation against SQLite,
        # explicitly pointing it at the already verified source key.
        from app import audit as audit_module
        prior_audit_path = audit_module.AUDIT_KEY_PATH
        audit_module.AUDIT_KEY_PATH = source_data_dir / "audit.key"
        try:
            audit_result = audit_module.verify_chain(source_conn)
        finally:
            audit_module.AUDIT_KEY_PATH = prior_audit_path
        if audit_result.get("status") != "verified":
            raise PG72ProvisionError("The source audit chain did not verify with the original audit key.")
    finally:
        try:
            source_conn.rollback()
        except Exception:
            pass
        source_conn.close()

    target = _target_state(target_db=target_db)
    _validate_target_marker_values(source_markers, target)
    if any(target["audit_chain_counts"].values()):
        raise PG72ProvisionError("The PostgreSQL audit chain must remain empty until PG-7.5.")
    if target["totp_users"] != len(source_rows) or not hmac.compare_digest(target["totp_digest"], source_totp_digest):
        raise PG72ProvisionError("PostgreSQL TOTP user material differs from the verified SQLite source.")
    for row in target["target_totp_rows"]:
        for col in ("totp_secret_enc", "totp_pending_secret_enc"):
            token = row[col]
            if token:
                try:
                    fernet.decrypt(bytes(token) if not isinstance(token, str) else token.encode("ascii"))
                except Exception as exc:
                    raise PG72ProvisionError("A PostgreSQL TOTP ciphertext cannot be decrypted with the original key.") from exc

    descriptor_path = staging_data_dir / MARKER_DESCRIPTOR
    pending_path = staging_data_dir / MARKER_PENDING
    ready_path = staging_data_dir / MARKER_READY
    _read_descriptor(descriptor_path, target_db)
    if _is_regular_no_reparse(ready_path):
        raise PG72ProvisionError("The staging audit-chain-ready marker already exists; refusing to reprovision a released staging directory.")
    if not _is_regular_no_reparse(pending_path):
        raise PG72ProvisionError("The PG-7 audit-chain pending marker is missing; install the startup guard before provisioning keys.")
    pending_text = pending_path.read_text(encoding="utf-8")
    if f"target_database={target_db}" not in pending_text or "required_phase=PG-7.5" not in pending_text:
        raise PG72ProvisionError("The existing PG-7 audit-chain pending marker targets a different database or phase.")

    staged_key_results: dict[str, str] = {}
    needs_copy: list[str] = []
    needs_quarantine: list[str] = []
    expected_stale_rate_key: bytes | None = None
    quarantine_plan: dict[str, Any] = {
        "required": False,
        "authorized": bool(quarantine_stale_rate_limit_key),
        "directory_name": QUARANTINE_DIRECTORY,
        "rate_limit_key": {"action": "none", "preconditions_verified": False},
    }
    for name in KEYS_ORDER:
        destination = staging_data_dir / KEYS[name]["filename"]
        if _is_regular_no_reparse(destination):
            existing = destination.read_bytes()
            if hmac.compare_digest(existing, source_keys[name]):
                staged_key_results[name] = "already_present_and_matches_source"
                continue
            if name != "rate_limit":
                raise PG72ProvisionError(f"A conflicting staging key already exists: {destination.name}; it was not overwritten.")
            expected_stale_rate_key = _validate_stale_rate_limit_candidate(
                destination,
                source_key=source_keys[name],
                marker_apply_report=marker_apply_report,
                target_state=target,
                operator_opt_in=quarantine_stale_rate_limit_key,
                staging_acl_verified=staging_acl_verified,
                staging_process_quiescence_verified=staging_process_quiescence_verified,
            )
            needs_copy.append(name)
            needs_quarantine.append(name)
            staged_key_results[name] = "planned_quarantine_then_copy" if mode == "dry_run" else "pending_quarantine_then_copy"
            quarantine_plan = {
                "required": True,
                "authorized": True,
                "directory_name": QUARANTINE_DIRECTORY,
                "rate_limit_key": {
                    "action": "quarantine_then_copy",
                    "preconditions_verified": True,
                    "existing_key_preserved": True,
                    "target_rate_limit_bucket_rows": target["rate_limit_bucket_rows"],
                    "target_security_event_rows": target["security_event_rows"],
                    "existing_key_predates_marker_bootstrap": True,
                    "staging_acl_verified": True,
                    "staging_process_quiescence_verified": True,
                },
            }
        else:
            staged_key_results[name] = "planned_copy" if mode == "dry_run" else "pending_copy"
            needs_copy.append(name)

    rate_compat: bool | None = None

    status = "ready_for_apply" if mode == "dry_run" else "passed"
    created_names: list[str] = []
    descriptor = {
        "format_version": 1,
        "managed_by": PHASE,
        "target_database": target_db,
        "audit_chain_state": "pending_pg7_5",
    }
    quarantined_artifacts: list[str] = []
    if mode == "apply":
        for name in needs_copy:
            destination = staging_data_dir / KEYS[name]["filename"]
            if name in needs_quarantine:
                if expected_stale_rate_key is None:
                    raise PG72ProvisionError("The stale rate-limit key evidence is missing; refusing quarantine.")
                quarantine_directory = staging_data_dir / QUARANTINE_DIRECTORY
                quarantine_name = _quarantine_then_write_atomic(
                    destination, source_keys[name], quarantine_directory, expected_stale_rate_key
                )
                quarantined_artifacts.append(quarantine_name)
                staged_key_results[name] = "quarantined_old_key_and_copied_source_key"
            else:
                _write_new_file_atomic(destination, source_keys[name])
                staged_key_results[name] = "copied_and_verified"
            created_names.append(KEYS[name]["filename"])
        for name in KEYS_ORDER:
            destination = staging_data_dir / KEYS[name]["filename"]
            staged_value = _safe_key(destination, KEYS[name]["length"])
            if not hmac.compare_digest(staged_value, source_keys[name]):
                raise PG72ProvisionError(f"Staged key verification failed: {destination.name}.")
            staged_key_results[name] = "copied_and_verified" if name in needs_copy else "already_present_and_verified"
        # Rate-limit compatibility is verified below through the application's
        # real fingerprint() implementation using a synthetic, non-persisted
        # probe. Do not duplicate this with a raw HMAC expression here.
        status = "passed"
    elif mode == "verify_only":
        if not _is_regular_no_reparse(descriptor_path) or not _is_regular_no_reparse(pending_path):
            raise PG72ProvisionError("The PG-7 staging descriptor or audit-chain pending guard is missing.")
        for name in KEYS_ORDER:
            destination = staging_data_dir / KEYS[name]["filename"]
            if not _is_regular_no_reparse(destination):
                raise PG72ProvisionError(f"A staged key is missing: {destination.name}.")
            if not hmac.compare_digest(_safe_key(destination, KEYS[name]["length"]), source_keys[name]):
                raise PG72ProvisionError(f"Staged key verification failed: {destination.name}.")
            staged_key_results[name] = "verified_match"

    staged_totp_decrypts = 0
    staged_audit_chain_status = "planned_after_staging_copy"
    if mode in {"apply", "verify_only"}:
        staged_audit_key = _safe_key(staging_data_dir / KEYS["audit"]["filename"], KEYS["audit"]["length"])
        staged_rate_key = _safe_key(staging_data_dir / KEYS["rate_limit"]["filename"], KEYS["rate_limit"]["length"])
        staged_totp_key = _safe_key(staging_data_dir / KEYS["totp"]["filename"], 44)
        if not hmac.compare_digest(staged_audit_key, source_keys["audit"]):
            raise PG72ProvisionError("The staged audit key does not exactly match the original key.")
        if not hmac.compare_digest(staged_rate_key, source_keys["rate_limit"]):
            raise PG72ProvisionError("The staged rate-limit key does not exactly match the original key.")
        if not hmac.compare_digest(staged_totp_key, source_keys["totp"]):
            raise PG72ProvisionError("The staged TOTP key does not exactly match the original key.")
        staged_fernet = Fernet(staged_totp_key)
        staged_source = _open_sqlite_readonly(sqlite_path)
        try:
            for row in staged_source.execute("SELECT totp_secret_enc,totp_pending_secret_enc FROM users WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL"):
                for col in ("totp_secret_enc", "totp_pending_secret_enc"):
                    token = row[col]
                    if token:
                        staged_fernet.decrypt(bytes(token) if not isinstance(token, str) else token.encode("ascii"))
                        staged_totp_decrypts += 1
            for row in target["target_totp_rows"]:
                for col in ("totp_secret_enc", "totp_pending_secret_enc"):
                    token = row[col]
                    if token:
                        staged_fernet.decrypt(bytes(token) if not isinstance(token, str) else token.encode("ascii"))
                        staged_totp_decrypts += 1
            from app import audit as audit_module
            previous_path = audit_module.AUDIT_KEY_PATH
            audit_module.AUDIT_KEY_PATH = staging_data_dir / KEYS["audit"]["filename"]
            try:
                staged_audit_result = audit_module.verify_chain(staged_source)
            finally:
                audit_module.AUDIT_KEY_PATH = previous_path
            if staged_audit_result.get("status") != "verified":
                raise PG72ProvisionError("The staged audit key failed the original SQLite audit-chain verifier.")
            staged_audit_chain_status = "verified_with_staged_key"
        finally:
            try:
                staged_source.rollback()
            except Exception:
                pass
            staged_source.close()
        # Compare the real application fingerprint function under the original
        # and staged keys. Raw values are synthetic and never persisted.
        from app import rate_limit as rate_limit_module
        previous_rate_key = rate_limit_module._KEY
        try:
            rate_limit_module._KEY = source_keys["rate_limit"]
            source_fingerprint = rate_limit_module.fingerprint("pg7_staging_probe", "synthetic-only")
            rate_limit_module._KEY = staged_rate_key
            staged_fingerprint = rate_limit_module.fingerprint("pg7_staging_probe", "synthetic-only")
            rate_compat = hmac.compare_digest(source_fingerprint, staged_fingerprint)
        finally:
            rate_limit_module._KEY = previous_rate_key
        if not rate_compat:
            raise PG72ProvisionError("The original and staged rate-limit fingerprints differ.")

    report = {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "mode": mode,
        "generated_at": _utc_now(),
        "status": status,
        "issues": [],
        "target": {"database": target_db, "staging_data_directory_name": staging_data_dir.name,
                   "session_role": target["identity"]["session_role"],
                   "effective_role": target["identity"]["effective_role"],
                   "transaction_read_only": True},
        "source": {"backend": "sqlite", "read_only": True, "sqlite_source_modified": False},
        "key_continuity": {
            "audit_key_source_valid": True, "rate_limit_key_source_valid": True, "totp_key_source_valid": True,
            "target_marker_checks": {"audit_key_check": "verified", "rate_limit_key_check": "verified",
                                     "bootstrap_completed": "preserved_and_matches"},
            "staged_keys": staged_key_results,
            "staged_key_files_created": len(created_names),
            "staged_key_names": list(created_names),
            "staged_key_contents_reported": False,
            "conflicting_key_resolution": quarantine_plan,
            "quarantined_artifacts": list(quarantined_artifacts),
            "source_key_files_modified": False,
            "rate_limit_fingerprint_compatibility": "verified" if rate_compat else "planned_after_staging_copy",
            "totp_ciphertexts_decrypted_with_source_key": checked_totp,
            "totp_ciphertexts_decrypted_with_staged_key": staged_totp_decrypts,
            "totp_source_target_material_matches": True,
            "audit_chain_source_status": "verified",
            "audit_chain_staged_key_status": staged_audit_chain_status,
            "audit_chain_source_checked_events": int(audit_result.get("checked_events", 0)),
            "target_rate_limit_bucket_rows": target["rate_limit_bucket_rows"],
            "target_security_event_rows": target["security_event_rows"],
        },
        "startup_guard": {
            "descriptor_name": MARKER_DESCRIPTOR,
            "pending_marker_name": MARKER_PENDING,
            "ready_marker_present": _is_regular_no_reparse(ready_path),
            "descriptor_present": _is_regular_no_reparse(descriptor_path),
            "pending_marker_present": _is_regular_no_reparse(pending_path),
            "application_startup_blocked_until_pg75": True,
        },
        "writes_performed": mode == "apply" and bool(needs_copy),
        "staging_files_modified": mode == "apply" and bool(needs_copy),
        "sqlite_source_modified": False,
        "postgresql_data_modified": False,
        "keys_rotated": False,
        "production_cutover_authorized": False,
        "redis": {"used": False, "required": False, "authoritative": False},
        "pg71_reference": {"status": "accepted", "audit_chain_verified": True, "key_markers_verified": True},
        "pg72_marker_apply_reference": {"status": "passed", "markers_verified": True},
        "audit_chain_initialization": "deferred_until_pg7_5",
    }
    if mode == "verify_only":
        report["writes_performed"] = False
        report["staging_files_modified"] = False
        report["status"] = "passed"
    if report_path is not None:
        write_report(report_path, report)
    return report


def write_report(path: Path, report: Mapping[str, Any]) -> None:
    path = Path(os.path.abspath(os.fspath(path)))
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise PG72ProvisionError("The report path already exists; choose a new filename.") from exc
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.2 staging cryptographic key provisioning")
    parser.add_argument("--sqlite-path", type=Path, required=True)
    parser.add_argument("--source-data-directory", type=Path, required=True)
    parser.add_argument("--staging-data-directory", type=Path, required=True)
    parser.add_argument("--pg71-report", type=Path, required=True)
    parser.add_argument("--pg72-apply-report", type=Path, required=True)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--mode", choices=("dry-run", "apply", "verify-only"), default="dry-run")
    parser.add_argument("--quarantine-stale-rate-limit-key", action="store_true")
    parser.add_argument("--staging-acl-verified", action="store_true")
    parser.add_argument("--staging-process-quiescence-verified", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    return parser


def _safe_exception_diagnostic(exc: Exception) -> dict[str, Any]:
    """Return source-location diagnostics without exception text or values.

    NameError.name is a Python identifier, not application data; restrict it
    to a conservative identifier pattern. Only basenames, function names and
    line numbers are emitted from traceback frames.
    """
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)
    safe_frames = [
        {
            "file": Path(frame.filename).name,
            "function": frame.name,
            "line": int(frame.lineno),
        }
        for frame in frames[-8:]
    ]
    result: dict[str, Any] = {
        "exception_type": type(exc).__name__,
        "frames": safe_frames,
    }
    missing_name = getattr(exc, "name", None)
    if isinstance(exc, NameError) and isinstance(missing_name, str) and re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_]{0,63}", missing_name
    ):
        result["missing_name"] = missing_name
    return result


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_provisioning(
            sqlite_path=args.sqlite_path, source_data_dir=args.source_data_directory,
            staging_data_dir=args.staging_data_directory, pg71_report=args.pg71_report,
            pg72_apply_report=args.pg72_apply_report, target_db=args.target_database,
            mode=args.mode.replace("-", "_"), report_path=args.report,
            quarantine_stale_rate_limit_key=args.quarantine_stale_rate_limit_key,
            staging_acl_verified=args.staging_acl_verified,
            staging_process_quiescence_verified=args.staging_process_quiescence_verified,
        )
        print(json.dumps(report, sort_keys=True, indent=2))
        print(f"Report: {args.report}")
        print(f"PG-7.2 staging key provisioning status: {report['status']}")
        return 0 if report["status"] in {"ready_for_apply", "passed"} else 2
    except PG72ProvisionError as exc:
        print(f"PG-7.2 staging key provisioning blocked safely: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        diagnostic = _safe_exception_diagnostic(exc)
        print(
            "PG-7.2 sanitized diagnostic: "
            + json.dumps(diagnostic, sort_keys=True),
            file=sys.stderr,
        )
        print(f"PG-7.2 staging key provisioning failed safely ({type(exc).__name__}).", file=sys.stderr)
        return 2


__all__ = ["PG72ProvisionError", "run_provisioning", "write_report", "build_parser", "main"]
