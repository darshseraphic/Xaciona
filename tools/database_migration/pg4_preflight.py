"""PG-4.1 read-only inventory and preflight for authentication/account data.

The source SQLite database is opened through SQLite's read-only URI mode and
query_only is enabled before the read transaction begins. The optional
PostgreSQL check uses a short-lived read-only transaction and the existing
PG-3 schema validator. This module never creates, updates, or deletes rows,
schema objects, files, keys, credentials, or database configuration.

Reports deliberately contain counts and validation outcomes only. They never
contain usernames, password hashes, session tokens, challenge tokens, TOTP
secrets, encryption keys, IP addresses, user-agent strings, or avatar bytes.
"""
from __future__ import annotations
from .exclusive_publication import publish_exclusive

import argparse
import json
import os
import sqlite3
import stat
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from app.database.config import load_database_settings

PHASE = "PG-4.1"
REPORT_VERSION = 1

# Required columns are intentionally pinned here instead of inferred from the
# source database. This lets preflight detect an old/incomplete SQLite schema.
PG4_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "users": frozenset({
        "id", "username", "display_name", "bio", "avatar_mime", "avatar_blob",
        "password_hash", "is_admin", "is_active", "created_at",
        "username_updated_at", "deactivated_until", "totp_enabled",
        "totp_secret_enc", "totp_pending_secret_enc", "totp_last_counter",
    }),
    "join_requests": frozenset({
        "id", "username", "password_hash", "display_name", "bio", "avatar_mime",
        "avatar_blob", "request_token_hash", "status", "denied_count", "data_purged",
        "created_at", "updated_at",
    }),
    "login_challenges": frozenset({
        "token_hash", "user_id", "created_at", "expires_at", "attempts",
    }),
    "sessions": frozenset({
        "token_hash", "user_id", "created_at", "expires_at", "session_id",
        "last_seen_at", "user_agent", "ip_address", "csrf_token_hash",
    }),
    "user_settings": frozenset({
        "user_id", "show_activity", "avatar_visibility", "about_visibility",
        "activity_visibility", "default_disappearing_seconds",
    }),
    "privacy_exceptions": frozenset({"user_id", "setting", "excluded_user_id"}),
    "security_state": frozenset({"key", "value", "updated_at"}),
}


class PreflightError(RuntimeError):
    """A safe-to-display preflight failure without source data or credentials."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_file(path: Path, *, label: str) -> None:
    """Reject missing, non-regular, symlink and Windows reparse-point paths."""
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise PreflightError(f"{label} is unavailable.") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise PreflightError(f"{label} must not be a symbolic link.")
    # FILE_ATTRIBUTE_REPARSE_POINT; available on Windows, absent on POSIX.
    if int(getattr(metadata, "st_file_attributes", 0)) & 0x400:
        raise PreflightError(f"{label} must not be a Windows reparse point.")
    if not stat.S_ISREG(metadata.st_mode):
        raise PreflightError(f"{label} must be a regular file.")


def _readonly_sqlite_uri(path: Path) -> str:
    # Keep slash and drive-colon characters so this form works for Windows
    # drive paths as well as POSIX paths. All other URI-special characters are
    # percent-escaped; no user-supplied SQL identifiers are constructed.
    normalized = path.resolve(strict=True).as_posix()
    encoded = quote(normalized, safe="/:")
    return f"file:{encoded}?mode=ro"


def _open_source(path: Path) -> sqlite3.Connection:
    _safe_file(path, label="SQLite source database")
    try:
        connection = sqlite3.connect(
            _readonly_sqlite_uri(path),
            uri=True,
            timeout=10.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
        query_only = int(connection.execute("PRAGMA query_only").fetchone()[0])
        if query_only != 1:
            connection.close()
            raise PreflightError("SQLite read-only enforcement could not be confirmed.")
        connection.execute("BEGIN")
        return connection
    except PreflightError:
        raise
    except sqlite3.Error as exc:
        raise PreflightError(
            "SQLite source could not be opened in read-only mode. Check the file, WAL/SHM "
            "sidecars, and read permissions; no database changes were attempted."
        ) from exc


def _table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    # `table` comes only from the static PG4_REQUIRED_COLUMNS allowlist.
    escaped = table.replace('"', '""')
    rows = connection.execute(f'PRAGMA table_info("{escaped}")').fetchall()
    return {str(row["name"]) for row in rows}


def _count(connection: sqlite3.Connection, sql: str, parameters: tuple[Any, ...] = ()) -> int:
    row = connection.execute(sql, parameters).fetchone()
    return int(row[0] or 0) if row is not None else 0


def _add_issue(
    issues: list[dict[str, str]], severity: str, code: str, message: str
) -> None:
    issues.append({"severity": severity, "code": code, "message": message})


def _validate_totp_key(
    connection: sqlite3.Connection,
    source_path: Path,
    explicit_key_path: Path | None,
    totp_counts: Mapping[str, int],
) -> dict[str, Any]:
    encrypted_count = int(totp_counts.get("encrypted_current", 0)) + int(
        totp_counts.get("encrypted_pending", 0)
    )
    enabled_without_secret = int(totp_counts.get("enabled_without_secret", 0))
    if encrypted_count == 0:
        return {
            "status": "not_required",
            "encrypted_values_checked": 0,
            "key_file_present": None,
        }

    key_path = explicit_key_path or source_path.parent / "totp.key"
    _safe_file(key_path, label="TOTP encryption key")
    if os.name != "nt":
        key_mode = stat.S_IMODE(key_path.stat().st_mode)
        if key_mode & 0o077:
            raise PreflightError("The TOTP key file permissions are too broad; restrict access to the application owner.")
    try:
        key_bytes = key_path.read_bytes()
    except OSError as exc:
        raise PreflightError("The existing TOTP encryption key could not be read.") from exc
    if not key_bytes or len(key_bytes) > 4096:
        raise PreflightError("The TOTP encryption key file has an invalid size.")

    try:
        from cryptography.fernet import Fernet, InvalidToken

        try:
            fernet = Fernet(key_bytes.strip())
        except (TypeError, ValueError) as exc:
            raise PreflightError("The existing TOTP encryption key has an invalid format.") from exc
        checked = 0
        cursor = connection.execute(
            "SELECT totp_secret_enc, totp_pending_secret_enc FROM users "
            "WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL"
        )
        for row in cursor:
            for column in ("totp_secret_enc", "totp_pending_secret_enc"):
                encrypted = row[column]
                if encrypted is None:
                    continue
                try:
                    cleartext = fernet.decrypt(bytes(encrypted))
                except (InvalidToken, TypeError, ValueError) as exc:
                    raise PreflightError(
                        "The existing TOTP key could not decrypt every stored TOTP value. "
                        "Restore the matching original key; do not generate or rotate one."
                    ) from exc
                # Do not retain or report the plaintext seed.
                del cleartext
                checked += 1
        if enabled_without_secret:
            return {
                "status": "valid_with_account_state_warnings",
                "encrypted_values_checked": checked,
                "key_file_present": True,
            }
        return {
            "status": "valid",
            "encrypted_values_checked": checked,
            "key_file_present": True,
        }
    except PreflightError:
        raise
    except ImportError as exc:
        raise PreflightError(
            "The cryptography package is required to verify existing encrypted TOTP data."
        ) from exc


def _inspect_source(
    source_path: Path,
    *,
    totp_key_path: Path | None,
    now_epoch: int,
) -> dict[str, Any]:
    connection = _open_source(source_path)
    issues: list[dict[str, str]] = []
    try:
        tables = _table_names(connection)
        missing_tables = sorted(set(PG4_REQUIRED_COLUMNS) - tables)
        missing_columns: dict[str, list[str]] = {}
        for table in sorted(set(PG4_REQUIRED_COLUMNS) & tables):
            missing = sorted(PG4_REQUIRED_COLUMNS[table] - _columns(connection, table))
            if missing:
                missing_columns[table] = missing

        if missing_tables:
            _add_issue(
                issues, "error", "sqlite_missing_tables",
                "The SQLite source is missing one or more PG-4 account tables.",
            )
        if missing_columns:
            _add_issue(
                issues, "error", "sqlite_schema_drift",
                "The SQLite source schema is older or differs from the PG-4 migration contract.",
            )

        table_inventory: dict[str, dict[str, Any]] = {}
        for table in sorted(PG4_REQUIRED_COLUMNS):
            if table not in tables:
                table_inventory[table] = {"status": "missing", "rows": None}
            elif table in missing_columns:
                table_inventory[table] = {
                    "status": "missing_required_columns",
                    "rows": None,
                    "missing_columns": missing_columns[table],
                }
            else:
                # Table identifiers are from the static allowlist.
                table_inventory[table] = {
                    "status": "present",
                    "rows": _count(connection, f'SELECT COUNT(*) FROM "{table}"'),
                }

        # Do not issue account-specific queries if a critical table/column is
        # unavailable. The report still records the safe schema inventory.
        required_complete = not missing_tables and not missing_columns
        if not required_complete:
            return {
                "status": "blocked",
                "sqlite_version": sqlite3.sqlite_version,
                "schema": {
                    "status": "failed",
                    "tables": table_inventory,
                    "missing_tables": missing_tables,
                    "missing_columns": missing_columns,
                },
                "integrity": {"status": "not_checked", "errors": None},
                "inventory": None,
                "checks": {},
                "totp_key": {"status": "not_checked"},
                "foreign_keys": {"status": "not_checked", "violations": None},
                "issues": issues,
            }

        integrity_rows = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
        integrity_ok = len(integrity_rows) == 1 and integrity_rows[0].lower() == "ok"
        if not integrity_ok:
            _add_issue(
                issues, "error", "sqlite_integrity_check_failed",
                "SQLite integrity_check reported one or more problems.",
            )

        fk_rows = connection.execute("PRAGMA foreign_key_check").fetchall()
        fk_by_table = Counter(str(row[0]) for row in fk_rows)
        fk_violation_count = len(fk_rows)
        if fk_violation_count:
            _add_issue(
                issues, "error", "sqlite_foreign_key_violations",
                "SQLite foreign_key_check found one or more referential-integrity violations.",
            )

        users = {
            "total": _count(connection, "SELECT COUNT(*) FROM users"),
            "administrators": _count(connection, "SELECT COUNT(*) FROM users WHERE is_admin=1"),
            "active": _count(connection, "SELECT COUNT(*) FROM users WHERE is_active=1"),
            "inactive": _count(connection, "SELECT COUNT(*) FROM users WHERE is_active=0"),
            "totp_enabled": _count(connection, "SELECT COUNT(*) FROM users WHERE totp_enabled=1"),
            "encrypted_current": _count(connection, "SELECT COUNT(*) FROM users WHERE totp_secret_enc IS NOT NULL"),
            "encrypted_pending": _count(connection, "SELECT COUNT(*) FROM users WHERE totp_pending_secret_enc IS NOT NULL"),
            "enabled_without_secret": _count(
                connection,
                "SELECT COUNT(*) FROM users WHERE totp_enabled=1 "
                "AND (totp_secret_enc IS NULL OR length(totp_secret_enc)=0)",
            ),
            "avatar_count": _count(connection, "SELECT COUNT(*) FROM users WHERE avatar_blob IS NOT NULL"),
            "avatar_bytes": _count(connection, "SELECT COALESCE(SUM(length(avatar_blob)),0) FROM users"),
        }
        join_requests = {
            "total": _count(connection, "SELECT COUNT(*) FROM join_requests"),
            "pending": _count(connection, "SELECT COUNT(*) FROM join_requests WHERE status='pending'"),
            "denied": _count(connection, "SELECT COUNT(*) FROM join_requests WHERE status='denied'"),
            "approved": _count(connection, "SELECT COUNT(*) FROM join_requests WHERE status='approved'"),
            "data_purged": _count(connection, "SELECT COUNT(*) FROM join_requests WHERE data_purged=1"),
            "unpurged_pending": _count(
                connection, "SELECT COUNT(*) FROM join_requests WHERE status='pending' AND data_purged=0"
            ),
            "purged_with_residual_data": _count(
                connection,
                "SELECT COUNT(*) FROM join_requests WHERE data_purged=1 AND ("
                "COALESCE(password_hash,'')<>'' OR COALESCE(display_name,'')<>'' OR "
                "COALESCE(bio,'')<>'' OR avatar_mime IS NOT NULL OR avatar_blob IS NOT NULL)",
            ),
            "avatar_count": _count(connection, "SELECT COUNT(*) FROM join_requests WHERE avatar_blob IS NOT NULL"),
            "avatar_bytes": _count(connection, "SELECT COALESCE(SUM(length(avatar_blob)),0) FROM join_requests"),
        }
        settings = {
            "user_settings": _count(connection, "SELECT COUNT(*) FROM user_settings"),
            "privacy_exceptions": _count(connection, "SELECT COUNT(*) FROM privacy_exceptions"),
        }
        sessions = {
            "total": _count(connection, "SELECT COUNT(*) FROM sessions"),
            "unexpired": _count(connection, "SELECT COUNT(*) FROM sessions WHERE expires_at>?", (now_epoch,)),
            "expired": _count(connection, "SELECT COUNT(*) FROM sessions WHERE expires_at<=?", (now_epoch,)),
            "invalid_time_range": _count(
                connection, "SELECT COUNT(*) FROM sessions WHERE expires_at<=created_at"
            ),
            "unexpired_inactive_owner": _count(
                connection,
                "SELECT COUNT(*) FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.expires_at>? AND u.is_active=0",
                (now_epoch,),
            ),
            "empty_session_id": _count(
                connection, "SELECT COUNT(*) FROM sessions WHERE session_id IS NOT NULL AND trim(session_id)=''"
            ),
        }
        challenges = {
            "total": _count(connection, "SELECT COUNT(*) FROM login_challenges"),
            "unexpired": _count(connection, "SELECT COUNT(*) FROM login_challenges WHERE expires_at>?", (now_epoch,)),
            "expired": _count(connection, "SELECT COUNT(*) FROM login_challenges WHERE expires_at<=?", (now_epoch,)),
            "invalid_time_range": _count(
                connection, "SELECT COUNT(*) FROM login_challenges WHERE expires_at<=created_at"
            ),
            "invalid_attempts": _count(
                connection, "SELECT COUNT(*) FROM login_challenges WHERE attempts<0"
            ),
            "unexpired_inactive_owner": _count(
                connection,
                "SELECT COUNT(*) FROM login_challenges l JOIN users u ON u.id=l.user_id "
                "WHERE l.expires_at>? AND u.is_active=0",
                (now_epoch,),
            ),
        }

        checks = {
            "duplicate_usernames_case_insensitive": _count(
                connection,
                "SELECT COUNT(*) FROM (SELECT username COLLATE NOCASE AS normalized "
                "FROM users GROUP BY normalized HAVING COUNT(*)>1)",
            ),
            "empty_usernames": _count(
                connection, "SELECT COUNT(*) FROM users WHERE username IS NULL OR trim(username)=''",
            ),
            "empty_user_password_hashes": _count(
                connection, "SELECT COUNT(*) FROM users WHERE password_hash IS NULL OR trim(password_hash)=''",
            ),
            "invalid_user_flags": _count(
                connection,
                "SELECT COUNT(*) FROM users WHERE is_admin NOT IN (0,1) OR is_active NOT IN (0,1) "
                "OR totp_enabled NOT IN (0,1)",
            ),
            "nonpositive_user_ids": _count(connection, "SELECT COUNT(*) FROM users WHERE id<=0"),
            "pending_requests_colliding_with_users": _count(
                connection,
                "SELECT COUNT(*) FROM join_requests j JOIN users u "
                "ON j.username COLLATE NOCASE = u.username COLLATE NOCASE WHERE j.status='pending'",
            ),
            "invalid_join_request_status": _count(
                connection, "SELECT COUNT(*) FROM join_requests WHERE status NOT IN ('pending','denied','approved')"
            ),
            "empty_join_request_identity_or_token": _count(
                connection,
                "SELECT COUNT(*) FROM join_requests WHERE username IS NULL OR trim(username)='' "
                "OR request_token_hash IS NULL OR trim(request_token_hash)=''",
            ),
            "negative_join_request_denials": _count(
                connection, "SELECT COUNT(*) FROM join_requests WHERE denied_count<0"
            ),
            "invalid_join_request_flags": _count(
                connection, "SELECT COUNT(*) FROM join_requests WHERE data_purged NOT IN (0,1)"
            ),
            "pending_request_already_purged": _count(
                connection, "SELECT COUNT(*) FROM join_requests WHERE status='pending' AND data_purged=1"
            ),
            "denied_request_purge_threshold_missed": _count(
                connection, "SELECT COUNT(*) FROM join_requests WHERE status='denied' AND denied_count>=3 AND data_purged=0"
            ),
            "unpurged_request_missing_password_hash": _count(
                connection,
                "SELECT COUNT(*) FROM join_requests WHERE data_purged=0 "
                "AND (password_hash IS NULL OR trim(password_hash)='')",
            ),
            "orphan_sessions": _count(
                connection,
                "SELECT COUNT(*) FROM sessions s LEFT JOIN users u ON u.id=s.user_id WHERE u.id IS NULL",
            ),
            "orphan_login_challenges": _count(
                connection,
                "SELECT COUNT(*) FROM login_challenges l LEFT JOIN users u ON u.id=l.user_id WHERE u.id IS NULL",
            ),
            "orphan_user_settings": _count(
                connection,
                "SELECT COUNT(*) FROM user_settings s LEFT JOIN users u ON u.id=s.user_id WHERE u.id IS NULL",
            ),
            "orphan_privacy_exceptions": _count(
                connection,
                "SELECT COUNT(*) FROM privacy_exceptions p "
                "LEFT JOIN users owner ON owner.id=p.user_id "
                "LEFT JOIN users excluded ON excluded.id=p.excluded_user_id "
                "WHERE owner.id IS NULL OR excluded.id IS NULL",
            ),
            "invalid_privacy_setting": _count(
                connection,
                "SELECT COUNT(*) FROM privacy_exceptions WHERE setting NOT IN "
                "('avatar_visibility','about_visibility','activity_visibility')",
            ),
            "purged_requests_with_residual_data": join_requests["purged_with_residual_data"],
            "sessions_with_invalid_expiry": sessions["invalid_time_range"],
            "challenges_with_invalid_expiry": challenges["invalid_time_range"],
            "challenges_with_invalid_attempts": challenges["invalid_attempts"],
            "sessions_owned_by_inactive_users": sessions["unexpired_inactive_owner"],
            "challenges_owned_by_inactive_users": challenges["unexpired_inactive_owner"],
        }

        if checks["duplicate_usernames_case_insensitive"]:
            _add_issue(issues, "error", "duplicate_usernames", "The source contains case-insensitive duplicate usernames.")
        if checks["empty_usernames"] or checks["empty_user_password_hashes"]:
            _add_issue(issues, "error", "invalid_user_credentials", "One or more user records have missing login identifiers or password hashes.")
        if checks["invalid_user_flags"] or checks["nonpositive_user_ids"]:
            _add_issue(issues, "error", "invalid_user_state", "One or more user records have invalid IDs or account-state flags.")
        if checks["pending_requests_colliding_with_users"]:
            _add_issue(issues, "error", "pending_request_username_conflict", "A pending registration request conflicts with an existing account username.")
        if any(checks[name] for name in (
            "invalid_join_request_status", "unpurged_request_missing_password_hash",
            "empty_join_request_identity_or_token", "negative_join_request_denials",
            "invalid_join_request_flags", "pending_request_already_purged",
            "denied_request_purge_threshold_missed",
        )):
            _add_issue(issues, "error", "invalid_join_request_state", "One or more registration requests have an invalid state, missing identity/credential data, or inconsistent privacy-purge state.")
        if checks["purged_requests_with_residual_data"]:
            _add_issue(issues, "error", "purged_request_data_residue", "Rows marked data_purged still contain personal or credential data; resolve this privacy discrepancy before migration.")
        if any(checks[name] for name in (
            "orphan_sessions", "orphan_login_challenges", "orphan_user_settings",
            "orphan_privacy_exceptions", "invalid_privacy_setting",
        )):
            _add_issue(issues, "error", "account_relationship_integrity", "Account/session/settings relationships contain invalid references or values.")
        if any(checks[name] for name in (
            "sessions_with_invalid_expiry", "challenges_with_invalid_expiry",
            "challenges_with_invalid_attempts", "sessions_owned_by_inactive_users",
            "challenges_owned_by_inactive_users",
        )):
            _add_issue(issues, "error", "invalid_authentication_lifetime", "One or more sessions or login challenges have invalid lifetimes, attempt counters, or belong to inactive accounts.")
        if users["enabled_without_secret"]:
            _add_issue(issues, "error", "totp_enabled_without_secret", "One or more TOTP-enabled accounts have no encrypted active TOTP secret.")

        bootstrap_row = connection.execute(
            "SELECT value FROM security_state WHERE key='bootstrap_completed' LIMIT 1"
        ).fetchone()
        bootstrap_value = None if bootstrap_row is None else str(bootstrap_row[0])
        bootstrap_complete = bootstrap_value == "1"
        if users["total"] > 0 and not bootstrap_complete:
            _add_issue(
                issues, "error", "bootstrap_marker_not_completed",
                "The source has account records but the one-way first-administrator bootstrap marker is not set to completed.",
            )
        elif users["total"] == 0 and bootstrap_row is None:
            _add_issue(
                issues, "warning", "empty_source_bootstrap_marker_missing",
                "The source has no accounts and no bootstrap marker; first-administrator setup state must be reviewed.",
            )

        if join_requests["purged_with_residual_data"] == 0 and join_requests["data_purged"]:
            # This is normal and is deliberately recorded without restoring any
            # data from rows whose privacy purge marker is set.
            pass

        try:
            totp_key = _validate_totp_key(
                connection, source_path, totp_key_path,
                {
                    "encrypted_current": users["encrypted_current"],
                    "encrypted_pending": users["encrypted_pending"],
                    "enabled_without_secret": users["enabled_without_secret"],
                },
            )
        except PreflightError as exc:
            _add_issue(issues, "error", "totp_key_validation_failed", str(exc))
            totp_key = {"status": "failed", "encrypted_values_checked": 0, "key_file_present": None}

        if fk_violation_count:
            fk_summary = {table: count for table, count in sorted(fk_by_table.items())}
        else:
            fk_summary = {}

        has_errors = any(issue["severity"] == "error" for issue in issues)
        has_warnings = any(issue["severity"] == "warning" for issue in issues)
        source_status = "blocked" if has_errors else ("passed_with_warnings" if has_warnings else "passed")

        return {
            "status": source_status,
            "sqlite_version": sqlite3.sqlite_version,
            "schema": {
                "status": "passed",
                "tables": table_inventory,
                "missing_tables": [],
                "missing_columns": {},
            },
            "integrity": {
                "status": "passed" if integrity_ok else "failed",
                "errors": 0 if integrity_ok else len(integrity_rows),
            },
            "foreign_keys": {
                "status": "passed" if fk_violation_count == 0 else "failed",
                "violations": fk_violation_count,
                "by_table": fk_summary,
            },
            "inventory": {
                "users": users,
                "join_requests": join_requests,
                "account_preferences": settings,
                "sessions": sessions,
                "login_challenges": challenges,
                "bootstrap": {
                    "marker_present": bootstrap_row is not None,
                    "completed": bootstrap_complete,
                },
            },
            "checks": checks,
            "totp_key": totp_key,
            "issues": issues,
        }
    except sqlite3.Error as exc:
        raise PreflightError(
            "SQLite preflight could not complete because the source database could not be queried safely."
        ) from exc
    finally:
        try:
            connection.rollback()
        except sqlite3.Error:
            pass
        connection.close()


def _inspect_postgresql_readiness() -> dict[str, Any]:
    """Check an isolated PG target with no writes and a read-only transaction."""
    settings = load_database_settings()
    if not settings.postgres_database.lower().startswith("xaciona_pg"):
        raise PreflightError("The PostgreSQL check is restricted to an isolated database whose name starts with xaciona_pg.")
    if not settings.postgres_host or not settings.postgres_user or not settings.postgres_password:
        raise PreflightError(
            "PostgreSQL preflight was requested but host, user, or password configuration is missing."
        )

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise PreflightError("Psycopg 3 is required for the PostgreSQL destination check.") from exc

    try:
        tls_options = {}
        if getattr(settings, "postgres_ssl_root_cert", ""):
            tls_options["sslrootcert"] = settings.postgres_ssl_root_cert
        if settings.postgres_ssl_mode == "verify-full":
            tls_options["gssencmode"] = "disable"
        with psycopg.connect(
            host=settings.postgres_host,
            port=settings.postgres_port,
            dbname=settings.postgres_database,
            user=settings.postgres_user,
            password=settings.postgres_password,
            sslmode=settings.postgres_ssl_mode or "prefer",
            connect_timeout=5,
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
            row_factory=dict_row,
            autocommit=True,
            **tls_options,
        ) as connection:
            connection.execute("BEGIN READ ONLY")
            connection.execute("SET LOCAL search_path TO xaciona")
            identity = connection.execute(
                "SELECT current_database() AS database_name, current_user AS role_name, "
                "role.rolsuper AS is_superuser, role.rolcreatedb AS can_create_database, "
                "role.rolcreaterole AS can_create_roles, role.rolbypassrls AS bypasses_rls, "
                "role.rolinherit AS inherits_roles, role.rolcanlogin AS can_login, "
                "role.rolreplication AS can_replicate, "
                "EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members AS membership "
                "WHERE membership.member=role.oid) AS has_role_memberships, "
                "current_setting('transaction_read_only') AS transaction_read_only, "
                "has_schema_privilege(current_user, 'xaciona', 'USAGE') AS schema_usage, "
                "has_schema_privilege(current_user, 'xaciona', 'CREATE') AS schema_create, "
                "has_database_privilege(current_user, current_database(), 'CREATE') AS database_create, "
                "has_database_privilege(current_user, current_database(), 'TEMP') AS database_temp "
                "FROM pg_catalog.pg_roles AS role WHERE role.rolname=current_user"
            ).fetchone()
            if identity is None:
                raise PreflightError("PostgreSQL could not resolve the connected role metadata.")

            from app.database.backends.postgresql_schema import validate_postgresql_schema

            validation = validate_postgresql_schema(connection)
            if validation.missing_tables:
                table_select = {
                    "users_select": False, "join_requests_select": False,
                    "sessions_select": False, "challenges_select": False,
                    "settings_select": False, "privacy_select": False,
                    "migration_ledger_select": True,
                }
            else:
                table_select = connection.execute(
                    "SELECT "
                    "has_table_privilege(current_user, 'xaciona.users', 'SELECT') AS users_select, "
                    "has_table_privilege(current_user, 'xaciona.join_requests', 'SELECT') AS join_requests_select, "
                    "has_table_privilege(current_user, 'xaciona.sessions', 'SELECT') AS sessions_select, "
                    "has_table_privilege(current_user, 'xaciona.login_challenges', 'SELECT') AS challenges_select, "
                    "has_table_privilege(current_user, 'xaciona.user_settings', 'SELECT') AS settings_select, "
                    "has_table_privilege(current_user, 'xaciona.privacy_exceptions', 'SELECT') AS privacy_select, "
                    "has_table_privilege(current_user, 'xaciona.xaciona_schema_migrations', 'SELECT') AS migration_ledger_select"
                ).fetchone()

            role_is_restricted = (str(identity["role_name"]) == "xaciona_app") and not any(
                bool(identity[field])
                for field in (
                    "is_superuser", "can_create_database", "can_create_roles", "bypasses_rls",
                    "inherits_roles", "can_replicate", "has_role_memberships", "schema_create",
                    "database_create", "database_temp",
                )
            ) and bool(identity["can_login"])
            read_only = str(identity["transaction_read_only"]).lower() == "on"
            schema_valid = bool(validation.is_valid)
            migration_ledger_select = bool(table_select.get("migration_ledger_select", True))
            account_select_access = all(
                bool(table_select[name]) for name in (
                    "users_select", "join_requests_select", "sessions_select",
                    "challenges_select", "settings_select", "privacy_select",
                )
            )
            select_access = account_select_access and not migration_ledger_select
            schema_usage = bool(identity["schema_usage"])
            status = "passed" if role_is_restricted and read_only and schema_valid and select_access and schema_usage else "blocked"
            result = {
                "status": status,
                "database": str(identity["database_name"]),
                "role": str(identity["role_name"]),
                "transaction_read_only": read_only,
                "role_restricted": role_is_restricted,
                "has_role_memberships": bool(identity["has_role_memberships"]),
                "schema_usage": schema_usage,
                "account_table_select_access": account_select_access,
                "migration_ledger_select_access": migration_ledger_select,
                "schema_create_access": bool(identity["schema_create"]),
                "database_create_access": bool(identity["database_create"]),
                "database_temp_access": bool(identity["database_temp"]),
                "schema": {
                    "valid": schema_valid,
                    "missing_tables": list(validation.missing_tables),
                    "missing_columns": [list(item) for item in validation.missing_columns],
                    "missing_indexes": list(validation.missing_indexes),
                },
            }
            connection.execute("ROLLBACK")
            return result
    except PreflightError:
        raise
    except Exception as exc:
        # Do not return a DSN, password, SQL parameters, or driver diagnostics.
        raise PreflightError(
            f"PostgreSQL destination check failed ({type(exc).__name__}). Verify the isolated test database, role, and connection settings."
        ) from exc


def run_preflight(
    *,
    sqlite_path: Path,
    totp_key_path: Path | None = None,
    check_postgresql: bool = False,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Run PG-4.1 checks and return a sanitized, JSON-serializable report."""
    timestamp = int(time.time()) if now_epoch is None else int(now_epoch)
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "phase": PHASE,
        "generated_at": _utc_now(),
        "status": "blocked",
        "source": {
            "backend": "sqlite",
            "file_name": sqlite_path.name,
            "read_only": True,
            "snapshot_started": False,
        },
        "source_preflight": None,
        "postgresql_target": {"status": "not_requested"},
        "cutover_authorized": False,
        "writes_performed": False,
        "issues": [],
    }

    try:
        source_report = _inspect_source(
            sqlite_path,
            totp_key_path=totp_key_path,
            now_epoch=timestamp,
        )
        report["source"]["snapshot_started"] = True
        report["source_preflight"] = source_report
        report["issues"].extend(source_report.get("issues", []))
    except PreflightError as exc:
        report["source_preflight"] = {
            "status": "blocked",
            "error": str(exc),
            "issues": [{"severity": "error", "code": "source_preflight_failed", "message": str(exc)}],
        }
        report["issues"].append({
            "severity": "error", "code": "source_preflight_failed", "message": str(exc)
        })

    if check_postgresql:
        try:
            report["postgresql_target"] = _inspect_postgresql_readiness()
        except PreflightError as exc:
            report["postgresql_target"] = {"status": "blocked", "error": str(exc)}
            report["issues"].append({
                "severity": "error", "code": "postgresql_preflight_failed", "message": str(exc)
            })

    source_status = (report.get("source_preflight") or {}).get("status")
    postgres_status = report["postgresql_target"].get("status")
    if source_status == "blocked" or postgres_status == "blocked":
        report["status"] = "blocked"
    elif source_status == "passed_with_warnings":
        report["status"] = "passed_with_warnings"
    elif source_status == "passed" and postgres_status in ("passed", "not_requested"):
        report["status"] = "passed"
    else:
        report["status"] = "blocked"

    # The PG-4.1 command is strictly inventory-only, never a data migrator.
    report["writes_performed"] = False
    report["cutover_authorized"] = False
    return report


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    """Write a report atomically without overwriting an earlier report."""
    path = path.expanduser().absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise PreflightError("The requested report path already exists; choose a new report filename.")
    temporary = path.with_name(path.name + ".partial")
    if temporary.exists() or temporary.is_symlink():
        raise PreflightError("A temporary report path already exists; inspect it before retrying.")
    payload = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    created = False
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            created = True
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic no-overwrite creation: link fails if another process created
        # the destination after our initial existence check.
        created = publish_exclusive(temporary, path)
    except FileExistsError as exc:
        raise PreflightError("The report destination was created concurrently; no report was overwritten.") from exc
    finally:
        try:
            if created:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PG-4.1 read-only SQLite authentication/account inventory and PostgreSQL readiness check."
    )
    parser.add_argument(
        "--sqlite-path", type=Path,
        help="Source SQLite database. Defaults to the configured XACIONA data directory.",
    )
    parser.add_argument(
        "--totp-key", type=Path,
        help="Existing TOTP key path. Defaults to <SQLite directory>/totp.key; never generated or changed.",
    )
    parser.add_argument(
        "--check-postgresql", action="store_true",
        help="Also validate the configured PostgreSQL target using a read-only transaction.",
    )
    parser.add_argument(
        "--report", type=Path,
        help="Write the sanitized JSON report to a new file (existing files are never overwritten).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = load_database_settings()
        sqlite_path = args.sqlite_path or settings.sqlite_path
        report = run_preflight(
            sqlite_path=sqlite_path,
            totp_key_path=args.totp_key,
            check_postgresql=args.check_postgresql,
        )
        rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True)
        if args.report:
            _write_report(args.report, report)
            print(f"PG-4.1 report: {args.report.expanduser().absolute()}")
            print(f"Status: {report['status']}")
        else:
            print(rendered)
        return 0 if report["status"] in {"passed", "passed_with_warnings"} else 2
    except PreflightError as exc:
        print(f"PG-4.1 preflight error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Avoid tracebacks and potentially sensitive implementation diagnostics
        # in normal operator output. Debug tracebacks can be captured locally.
        print(f"PG-4.1 preflight failed ({type(exc).__name__}). No migration was run.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
