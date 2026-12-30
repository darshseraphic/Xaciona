"""Controlled PG-7.3 reconciliation for buckets removed by source retention.

This operation is intentionally narrower than a general snapshot refresh. It
only removes PostgreSQL-only rate-limit buckets when they are demonstrably
expired under the current SQLite cleanup marker. It never inserts or updates
bucket rows, never changes security_events, and never touches audit history.
"""
from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration import pg7_rate_limit as pg73
from tools.database_migration.pg7_preflight import SECURITY_TABLES

PHASE = "PG-7.3"
MODE_DRY_RUN = "reconcile_dry_run"
OPERATION = "expired_target_bucket_reconciliation"
MAX_RECONCILE_ROWS = 50


class PG73ReconciliationError(RuntimeError):
    """Sanitized error safe for CLI/report output."""


class PG73ReconciliationCommittedError(PG73ReconciliationError):
    """Post-commit failure; Apply must never be repeated blindly."""


def _row_tuple(row: Any, columns: Sequence[str]) -> tuple[Any, ...]:
    return tuple(row[column] for column in columns)


def _bucket_rows(conn: Any, *, schema: str | None = None) -> dict[tuple[str, str], tuple[Any, ...]]:
    columns = pg73.RATE_LIMIT_COLUMNS
    prefix = f"{schema}." if schema else ""
    names = ",".join(columns)
    rows = conn.execute(
        f"SELECT {names} FROM {prefix}rate_limit_buckets ORDER BY scope,key_hash"
    )
    result: dict[tuple[str, str], tuple[Any, ...]] = {}
    for row in rows:
        values = _row_tuple(row, columns)
        key = (str(values[0]), str(values[1]))
        if key in result:
            raise PG73ReconciliationError("Rate-limit bucket identities are duplicated.")
        result[key] = values
    return result


def classify_bucket_drift(
    source_rows: Mapping[tuple[str, str], tuple[Any, ...]],
    target_rows: Mapping[tuple[str, str], tuple[Any, ...]],
    *, cleanup_timestamp: int,
    now: int,
    max_delete_rows: int = MAX_RECONCILE_ROWS,
) -> dict[str, Any]:
    """Classify drift without exposing bucket identities or key hashes."""
    source_keys = set(source_rows)
    target_keys = set(target_rows)
    source_only = source_keys - target_keys
    target_only = target_keys - source_keys
    changed = {
        key for key in source_keys & target_keys
        if tuple(source_rows[key]) != tuple(target_rows[key])
    }

    eligible: list[tuple[str, str, tuple[Any, ...]]] = []
    not_expired = 0
    active = 0
    cutoff = int(cleanup_timestamp) - pg73.BUCKET_RETENTION_SECONDS
    for key in sorted(target_only):
        row = target_rows[key]
        try:
            updated_at = int(row[3])
            blocked_until = int(row[7] or 0)
        except (TypeError, ValueError, IndexError) as exc:
            raise PG73ReconciliationError("A PostgreSQL-only bucket has invalid timestamp fields.") from exc
        if blocked_until > int(now):
            active += 1
        if updated_at < cutoff and blocked_until <= int(cleanup_timestamp) and blocked_until <= int(now):
            eligible.append((key[0], key[1], row))
        else:
            not_expired += 1

    if source_only:
        raise PG73ReconciliationError("SQLite contains rate-limit buckets missing from the accepted PostgreSQL snapshot; a retention-only reconciliation cannot repair inserts.")
    if changed:
        raise PG73ReconciliationError("A rate-limit bucket exists in both databases with different values; refusing retention-only reconciliation.")
    if not target_only:
        raise PG73ReconciliationError("No PostgreSQL-only rate-limit buckets require reconciliation.")
    if not_expired or len(eligible) != len(target_only):
        raise PG73ReconciliationError("One or more PostgreSQL-only rate-limit buckets are not safely expired under the current retention policy.")
    if active:
        raise PG73ReconciliationError("A PostgreSQL-only rate-limit bucket has an active cooldown; refusing deletion.")
    if len(eligible) > int(max_delete_rows):
        raise PG73ReconciliationError("The number of PostgreSQL-only expired buckets exceeds the bounded reconciliation limit.")

    return {
        "source_only_records": 0,
        "target_only_records": len(target_only),
        "changed_existing_records": 0,
        "target_only_expired_records": len(eligible),
        "target_only_not_expired_records": 0,
        "target_only_active_cooldowns": 0,
        "delete_candidates": eligible,
        "cleanup_cutoff": cutoff,
    }


def _cleanup_marker(conn: Any, *, source: bool) -> tuple[Any, ...]:
    if source:
        return pg73._source_setting(conn)
    row = pg73._read_setting_target(conn)
    if row is None:
        raise PG73ReconciliationError("The PostgreSQL rate-limit cleanup marker is missing.")
    return row


def _validate_marker_progress(source_marker: tuple[Any, ...], target_marker: tuple[Any, ...]) -> None:
    try:
        source_value = int(source_marker[1])
        target_value = int(target_marker[1])
        source_updated = int(source_marker[2])
        target_updated = int(target_marker[2])
    except (TypeError, ValueError, IndexError) as exc:
        raise PG73ReconciliationError("The rate-limit cleanup marker values are malformed.") from exc
    if source_value < target_value or source_updated < target_updated:
        raise PG73ReconciliationError("The source rate-limit cleanup marker moved backwards; refusing reconciliation.")
    if source_marker[0] != target_marker[0]:
        raise PG73ReconciliationError("The source and target rate-limit cleanup marker identities differ.")


def _validate_prior_report(path: Path, *, target_database: str) -> dict[str, Any]:
    report = pg73._read_json(path, "previous accepted PG-7.3 VerifyOnly")
    target = pg73._section(report, "target", "previous accepted PG-7.3 VerifyOnly")
    if (report.get("phase") != PHASE or report.get("mode") != "verify_only"
            or report.get("status") != "passed" or target.get("database") != target_database
            or report.get("writes_performed") is not False
            or report.get("sqlite_source_modified") is not False
            or report.get("production_cutover_authorized") is not False):
        raise PG73ReconciliationError("The previous PG-7.3 VerifyOnly report is not accepted for reconciliation.")
    if report.get("prior_apply_reference", {}).get("status") != "passed":
        raise PG73ReconciliationError("The previous PG-7.3 VerifyOnly report does not reference a successful Apply.")
    for table in ("rate_limit_buckets", "security_events", pg73.SERVER_SETTING_KEY):
        if report.get("reconciliation", {}).get(table, {}).get("matches") is not True:
            raise PG73ReconciliationError("The previous PG-7.3 VerifyOnly report does not prove target snapshot equality.")
        if not isinstance(target.get("tables", {}).get(table), Mapping):
            raise PG73ReconciliationError("The previous PG-7.3 VerifyOnly report is missing target inventory evidence.")
    return report


def _compare_inventory(current: Mapping[str, Any], accepted: Mapping[str, Any]) -> None:
    for table in ("rate_limit_buckets", "security_events", pg73.SERVER_SETTING_KEY):
        left = current.get(table)
        right = accepted.get(table)
        if not isinstance(left, Mapping) or not isinstance(right, Mapping):
            raise PG73ReconciliationError("The prior accepted PostgreSQL target snapshot is incomplete.")
        if int(left.get("rows", -1)) != int(right.get("rows", -2)) or not hmac.compare_digest(str(left.get("sha256", "")), str(right.get("sha256", "!"))):
            raise PG73ReconciliationError("The PostgreSQL target changed after the previous accepted PG-7.3 snapshot; refusing reconciliation.")


def _inspect_target(
    backend: PostgreSQLBackend,
    *, target_database: str,
    staging_data_dir: Path,
    source: sqlite3.Connection,
    source_inventory: Mapping[str, Any],
    prior_report: Mapping[str, Any],
    read_only: bool,
) -> dict[str, Any]:
    with backend.transaction() as target:
        target.execute("SET TRANSACTION READ ONLY" if read_only else "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        if not read_only:
            target.execute("SET LOCAL lock_timeout = '15s'")
            target.execute("SET LOCAL statement_timeout = '300s'")
            target.execute("SET LOCAL synchronous_commit = on")
        target.execute("SET LOCAL ROLE xaciona_owner")
        target.execute("SET LOCAL search_path TO xaciona")
        identity = pg73._target_identity(target, target_database, read_only=read_only)
        owners = {name: pg73._target_owner(target, name) for name in ("rate_limit_buckets", "security_events", "server_settings")}
        if any(owner != "xaciona_owner" for owner in owners.values()):
            raise PG73ReconciliationError("One or more PG-7.3 PostgreSQL objects are not owned by xaciona_owner.")

        current_target_inventory = pg73._target_table_inventory(target)
        _compare_inventory(current_target_inventory, prior_report["target"]["tables"])

        source_bucket_rows = _bucket_rows(source)
        target_bucket_rows = _bucket_rows(target, schema="xaciona")
        source_marker = _cleanup_marker(source, source=True)
        target_marker = _cleanup_marker(target, source=False)
        _validate_marker_progress(source_marker, target_marker)
        analysis = classify_bucket_drift(
            source_bucket_rows, target_bucket_rows,
            cleanup_timestamp=int(source_marker[1]), now=int(time.time()),
        )

        source_event = source_inventory["tables"]["security_events"]
        target_event = current_target_inventory["security_events"]
        if (source_event["rows"] != target_event["rows"]
                or not hmac.compare_digest(source_event["sha256"], target_event["sha256"])):
            raise PG73ReconciliationError("Security telemetry differs between SQLite and the previously accepted PostgreSQL snapshot; this operation only reconciles expired rate-limit buckets.")

        staged_rate_key = pg73._safe_regular_file(staging_data_dir / "rate_limit.key", "staged rate-limit key")
        if not pg73._target_marker_matches(target, source, staged_rate_key):
            raise PG73ReconciliationError("The PostgreSQL rate-limit integrity marker does not match the original staged key.")
        guard = pg73._audit_guard_state(target, staging_data_dir, target_database)
        privileges = pg73._assert_runtime_permission_boundary(target)
        sequence = pg73._sequence_state(target)
        if not sequence["safe"] or not sequence["application_role_access_absent_until_pg76"]:
            raise PG73ReconciliationError("The PostgreSQL security-events sequence state or permissions are unsafe.")
        chain_counts = {
            table: int(target.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()["n"])
            for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state")
        }
        if any(chain_counts.values()):
            raise PG73ReconciliationError("The PG-7.5 audit chain must remain untouched until PG-7.5.")
        return {
            "identity": identity, "owners": owners, "tables": current_target_inventory,
            "source_marker": source_marker, "target_marker": target_marker,
            "analysis": analysis, "sequence_before": sequence, "sequence_after": sequence,
            "startup_guard": guard, "application_privileges_unchanged": privileges,
            "audit_chain_rows": chain_counts,
        }


def _fingerprint(source_inventory: Mapping[str, Any]) -> str:
    return pg73._migration_snapshot_fingerprint(source_inventory)


def _validate_dry_run(path: Path, *, target_database: str,
                       current_inventory: Mapping[str, Any], prior_report: Mapping[str, Any]) -> dict[str, Any]:
    report = pg73._read_json(path, "PG-7.3 retention reconciliation dry-run")
    target = pg73._section(report, "target", "PG-7.3 retention reconciliation dry-run")
    if (report.get("phase") != PHASE or report.get("mode") != MODE_DRY_RUN
            or report.get("status") != "ready_for_apply" or target.get("database") != target_database
            or report.get("writes_performed") is not False
            or report.get("sqlite_source_modified") is not False
            or report.get("postgresql_data_modified") is not False
            or report.get("production_cutover_authorized") is not False):
        raise PG73ReconciliationError("The PG-7.3 retention reconciliation dry-run report is not accepted.")
    generated = pg73._parse_timestamp(report.get("generated_at"), "PG-7.3 retention reconciliation dry-run")
    age = (datetime.now(timezone.utc) - generated).total_seconds()
    if age < -300 or age > 2 * 3600:
        raise PG73ReconciliationError("The PG-7.3 retention reconciliation dry-run is outside its two-hour apply window.")
    if _fingerprint(report.get("source_inventory", {})) != _fingerprint(current_inventory):
        raise PG73ReconciliationError("The SQLite security source changed after reconciliation dry-run; rerun dry-run.")
    ref = report.get("prior_verify_reference", {})
    if ref.get("generated_at") != prior_report.get("generated_at"):
        raise PG73ReconciliationError("The accepted PG-7.3 target baseline changed after reconciliation dry-run.")
    dry_target = report.get("target", {}).get("tables", {})
    _compare_inventory(dry_target, prior_report.get("target", {}).get("tables", {}))
    plan = report.get("plan", {})
    if (plan.get("source_only_records") != 0 or plan.get("changed_existing_records") != 0
            or plan.get("delete_expired_target_only_buckets", 0) < 1
            or plan.get("cleanup_marker_update") is not True):
        raise PG73ReconciliationError("The reconciliation dry-run plan is incomplete or unsafe.")
    safety = report.get("safety", {})
    if any(safety.get(name) is not True for name in (
        "all_target_only_rows_expired", "no_active_cooldowns",
        "target_matches_previous_pg73_accepted_snapshot", "startup_guard_remains_active",
    )):
        raise PG73ReconciliationError("The reconciliation dry-run safety assertions are incomplete.")
    return report


def run_reconciliation(
    *, sqlite_path: Path, source_data_dir: Path, staging_data_dir: Path,
    target_database: str, pg71_report: Path, pg72_marker_apply_report: Path,
    pg72_key_apply_report: Path, pg72_key_verify_report: Path,
    prior_verify_report: Path, mode: str = "dry_run",
    dry_run_report: Path | None = None, report_path: Path | None = None,
) -> dict[str, Any]:
    if mode not in {"dry_run", "apply"}:
        raise PG73ReconciliationError("Unsupported PG-7.3 reconciliation mode.")
    if not pg73.TARGET_DATABASE_RE.fullmatch(target_database):
        raise PG73ReconciliationError("PG-7.3 reconciliation requires an isolated xaciona_pg42_* staging database.")
    settings = load_database_settings()
    if (settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator"
            or settings.postgres_database != target_database):
        raise PG73ReconciliationError("Configured PostgreSQL target does not match the xaciona_migrator staging identity.")
    host = (settings.postgres_host or "").strip().strip("[]")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    from tools.database_migration.pg7_rehearsal_target import permits_disposable_port
    if not loopback or (settings.postgres_port != 5432 and not permits_disposable_port(settings)):
        raise PG73ReconciliationError("PG-7.3 reconciliation only permits the local staging PostgreSQL listener on loopback port 5432.")

    sqlite_path = Path(sqlite_path).resolve(strict=True)
    source_data_dir = Path(source_data_dir).resolve(strict=True)
    staging_data_dir = Path(staging_data_dir).resolve(strict=True)
    if sqlite_path.parent != source_data_dir or sqlite_path.name != "officechat.db":
        raise PG73ReconciliationError("PG-7.3 requires officechat.db inside the selected source data directory.")
    if source_data_dir == staging_data_dir or source_data_dir in staging_data_dir.parents or staging_data_dir in source_data_dir.parents:
        raise PG73ReconciliationError("Source and PostgreSQL staging data directories must be separate non-nested roots.")

    prerequisites = pg73._validate_prerequisite_reports(
        pg71_path=pg71_report, pg72_marker_apply_path=pg72_marker_apply_report,
        pg72_key_apply_path=pg72_key_apply_report, pg72_key_verify_path=pg72_key_verify_report,
        target_database=target_database, sqlite_path=sqlite_path,
    )
    prior_report = _validate_prior_report(prior_verify_report, target_database=target_database)
    source_key = pg73._safe_regular_file(source_data_dir / "rate_limit.key", "original rate-limit key")
    staged_key = pg73._load_staged_rate_key(staging_data_dir)
    if not hmac.compare_digest(source_key, staged_key) or not pg73._verify_rate_limit_fingerprint_compatibility(source_key, staged_key):
        raise PG73ReconciliationError("The original and staged rate-limit keys do not match exactly.")

    source = pg73._open_sqlite_readonly(sqlite_path)
    backend = PostgreSQLBackend(settings)
    try:
        source_inventory = pg73._source_inventory(source, int(time.time()))
        expected = prerequisites["pg71_source_inventory"]
        for table in ("rate_limit_buckets", "security_events"):
            current = source_inventory["tables"][table]
            if (current["rows"] != expected[table]["rows"]
                    or not hmac.compare_digest(current["sha256"], expected[table]["sha256"])):
                raise PG73ReconciliationError(f"SQLite {table} changed after the refreshed PG-7.1 preflight; rerun preflight.")

        inspected = _inspect_target(
            backend, target_database=target_database, staging_data_dir=staging_data_dir,
            source=source, source_inventory=source_inventory, prior_report=prior_report, read_only=True,
        )

        if mode == "dry_run":
            report = {
                "report_version": pg73.REPORT_VERSION, "phase": PHASE, "mode": MODE_DRY_RUN,
                "operation": OPERATION, "generated_at": pg73._utc_now(), "status": "ready_for_apply",
                "issues": [], "writes_performed": False, "data_transaction_committed": False,
                "sqlite_source_modified": False, "postgresql_data_modified": False,
                "production_cutover_authorized": False, "source_inventory": source_inventory,
                "target": {"database": target_database, "session_role": "xaciona_migrator",
                           "effective_role": "xaciona_owner", "tables": inspected["tables"]},
                "prerequisites": prerequisites,
                "prior_verify_reference": {"generated_at": prior_report.get("generated_at"), "status": prior_report.get("status")},
                "plan": {
                    "delete_expired_target_only_buckets": inspected["analysis"]["target_only_expired_records"],
                    "source_only_records": inspected["analysis"]["source_only_records"],
                    "changed_existing_records": inspected["analysis"]["changed_existing_records"],
                    "cleanup_marker_update": True,
                    "security_events_modified": False, "audit_chain_modified": False,
                    "keys_modified": False,
                },
                "safety": {
                    "all_target_only_rows_expired": True, "no_active_cooldowns": True,
                    "target_matches_previous_pg73_accepted_snapshot": True,
                    "startup_guard_remains_active": True, "redis_used": False,
                },
            }
        else:
            if dry_run_report is None:
                raise PG73ReconciliationError("Reconciliation Apply requires a successful reconciliation dry-run report.")
            dry = _validate_dry_run(Path(dry_run_report), target_database=target_database,
                                    current_inventory=source_inventory, prior_report=prior_report)
            # Repeat every inventory/retention check under the write transaction,
            # then make only the prevalidated target-only deletions and marker advance.
            with backend.transaction() as target:
                target.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                target.execute("SET LOCAL lock_timeout = '15s'")
                target.execute("SET LOCAL statement_timeout = '300s'")
                target.execute("SET LOCAL synchronous_commit = on")
                target.execute("SET LOCAL ROLE xaciona_owner")
                target.execute("SET LOCAL search_path TO xaciona")
                target_identity = pg73._target_identity(target, target_database, read_only=False)
                target.execute("SELECT pg_advisory_xact_lock(?, ?)", (pg73.ADVISORY_LOCK_1, pg73.ADVISORY_LOCK_2))
                target.execute("LOCK TABLE xaciona.rate_limit_buckets, xaciona.security_events, xaciona.server_settings IN SHARE ROW EXCLUSIVE MODE")
                owners = {name: pg73._target_owner(target, name) for name in ("rate_limit_buckets", "security_events", "server_settings")}
                if any(owner != "xaciona_owner" for owner in owners.values()):
                    raise PG73ReconciliationError("One or more PG-7.3 PostgreSQL objects are not owned by xaciona_owner.")
                target_inventory_before = pg73._target_table_inventory(target)
                _compare_inventory(target_inventory_before, prior_report["target"]["tables"])
                source_rows = _bucket_rows(source)
                target_rows = _bucket_rows(target, schema="xaciona")
                source_marker = _cleanup_marker(source, source=True)
                target_marker = _cleanup_marker(target, source=False)
                _validate_marker_progress(source_marker, target_marker)
                analysis = classify_bucket_drift(source_rows, target_rows,
                    cleanup_timestamp=int(source_marker[1]), now=int(time.time()))
                if (analysis["target_only_expired_records"] != dry.get("plan", {}).get("delete_expired_target_only_buckets")
                        or not hmac.compare_digest(_fingerprint(source_inventory), _fingerprint(dry.get("source_inventory", {})))):
                    raise PG73ReconciliationError("The reconciliation source or target plan changed after dry-run.")
                source_events = source_inventory["tables"]["security_events"]
                if (source_events["rows"] != target_inventory_before["security_events"]["rows"]
                        or not hmac.compare_digest(source_events["sha256"], target_inventory_before["security_events"]["sha256"])):
                    raise PG73ReconciliationError("Security telemetry changed after reconciliation dry-run.")
                if not pg73._target_marker_matches(target, source, staged_key):
                    raise PG73ReconciliationError("The PostgreSQL rate-limit integrity marker changed after dry-run.")
                guard = pg73._audit_guard_state(target, staging_data_dir, target_database)
                privileges = pg73._assert_runtime_permission_boundary(target)
                sequence_before = pg73._sequence_state(target)
                if not sequence_before["safe"] or not sequence_before["application_role_access_absent_until_pg76"]:
                    raise PG73ReconciliationError("The PostgreSQL security-events sequence state or permissions are unsafe.")

                deleted = 0
                delete_sql = (
                    "DELETE FROM xaciona.rate_limit_buckets WHERE scope=? AND key_hash=? AND tokens=? "
                    "AND updated_at=? AND window_started_at=? AND counter=? AND consecutive_failures=? "
                    "AND blocked_until=? AND penalty_level=? AND updated_at<? AND blocked_until<=? AND blocked_until<=? "
                    "RETURNING scope"
                )
                now_apply = int(time.time())
                cutoff = int(source_marker[1]) - pg73.BUCKET_RETENTION_SECONDS
                for _scope, _key_hash, row in analysis["delete_candidates"]:
                    params = tuple(row) + (cutoff, int(source_marker[1]), now_apply)
                    removed = target.execute(delete_sql, params).fetchone()
                    if removed is None:
                        raise PG73ReconciliationError("A prevalidated expired PostgreSQL-only bucket changed before deletion; transaction aborted.")
                    deleted += 1
                old_setting = target.execute(
                    "SELECT key,value,updated_at,updated_by_user_id FROM xaciona.server_settings WHERE key=? FOR UPDATE",
                    (pg73.SERVER_SETTING_KEY,),
                ).fetchone()
                if old_setting is None or tuple(old_setting[column] for column in pg73.SERVER_SETTING_COLUMNS) != tuple(target_marker):
                    raise PG73ReconciliationError("The PostgreSQL cleanup marker changed after reconciliation planning.")
                updated = target.execute(
                    "UPDATE xaciona.server_settings SET value=?,updated_at=?,updated_by_user_id=? WHERE key=? RETURNING key",
                    (source_marker[1], source_marker[2], source_marker[3], pg73.SERVER_SETTING_KEY),
                ).fetchone()
                if updated is None:
                    raise PG73ReconciliationError("The PostgreSQL cleanup marker could not be advanced to the verified source value.")

                after = pg73._target_table_inventory(target)
                for table in ("rate_limit_buckets", "security_events"):
                    source_item = source_inventory["tables"][table]
                    target_item = after[table]
                    if (source_item["rows"] != target_item["rows"]
                            or not hmac.compare_digest(source_item["sha256"], target_item["sha256"])):
                        raise PG73ReconciliationError(f"Transactional reconciliation failed for {table}; transaction aborted.")
                source_setting_rows, source_setting_hash = pg73._digest_setting(source_marker)
                if (after[pg73.SERVER_SETTING_KEY]["rows"] != source_setting_rows
                        or not hmac.compare_digest(after[pg73.SERVER_SETTING_KEY]["sha256"], source_setting_hash)):
                    raise PG73ReconciliationError("Transactional reconciliation failed for the cleanup marker; transaction aborted.")
                chain_counts = {
                    table: int(target.execute(f"SELECT COUNT(*) AS n FROM xaciona.{table}").fetchone()["n"])
                    for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state")
                }
                if any(chain_counts.values()):
                    raise PG73ReconciliationError("The audit chain changed during rate-limit reconciliation; transaction aborted.")
                sequence_after = pg73._sequence_state(target)
                if sequence_after != sequence_before:
                    raise PG73ReconciliationError("The security-events identity sequence changed during rate-limit reconciliation; transaction aborted.")
                apply_state = {"deleted": deleted, "identity": target_identity, "owners": owners,
                               "sequence_before": sequence_before, "sequence_after": sequence_after,
                               "startup_guard": guard, "application_privileges_unchanged": privileges,
                               "audit_chain_rows": chain_counts}
            # The data transaction has committed. Re-read independently and
            # construct acceptance evidence; any failure from here is explicitly
            # reported as post-commit so the operator will not rerun Apply.
            try:
                verified = pg73._read_target_state(
                    backend, target_database=target_database, staging_data_dir=staging_data_dir,
                    source=source, source_inventory=source_inventory, read_only=True,
                )
                verified["sequence_before"] = apply_state["sequence_before"]
                verified["sequence_after"] = apply_state["sequence_after"]
                verified["owners"] = apply_state["owners"]
                verified["audit_chain_rows"] = apply_state["audit_chain_rows"]
                report = pg73._build_report(
                    mode="apply", status="passed", target_database=target_database,
                    source_inventory=source_inventory, target_state=verified,
                    prerequisites=prerequisites, writes_performed=True, data_transaction_committed=True,
                    inserted={"rate_limit_buckets": 0, "security_events": 0, pg73.SERVER_SETTING_KEY: 0},
                    sqlite_source_modified=False, postgresql_data_modified=True,
                )
                report["operation"] = OPERATION
                report["reconciliation_details"] = {
                    "previous_pg73_verify_generated_at": prior_report.get("generated_at"),
                    "expired_target_only_buckets_removed": apply_state["deleted"],
                    "cleanup_marker_advanced_to_source": True,
                    "source_only_records": 0, "changed_existing_records": 0,
                    "security_events_modified": False, "audit_chain_modified": False,
                    "cryptographic_keys_modified": False,
                }
                report["prior_verify_reference"] = {"generated_at": prior_report.get("generated_at"), "status": "passed"}
                if report.get("status") != "passed" or not all(item.get("matches") for item in report.get("reconciliation", {}).values()):
                    raise PG73ReconciliationError("Post-commit target reconciliation did not pass.")
            except Exception as exc:
                raise PG73ReconciliationCommittedError(
                    "The reconciliation transaction committed, but post-commit verification/report construction failed. Do not repeat Apply; investigate and use standard PG-7.3 VerifyOnly only after confirming target state."
                ) from exc

        if report_path is not None:
            try:
                pg73._write_report(Path(report_path), report)
            except Exception as exc:
                if mode == "apply":
                    raise PG73ReconciliationCommittedError(
                        "The reconciliation transaction committed, but the acceptance report could not be written. Do not repeat Apply; inspect PostgreSQL and run standard PG-7.3 VerifyOnly after confirming target state."
                    ) from exc
                raise
        return report
    finally:
        try:
            source.rollback()
        except Exception:
            pass
        source.close()
        backend.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.3 expired rate-limit target reconciliation")
    parser.add_argument("--sqlite-path", required=True, type=Path)
    parser.add_argument("--source-data-directory", required=True, type=Path)
    parser.add_argument("--staging-data-directory", required=True, type=Path)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--pg71-report", required=True, type=Path)
    parser.add_argument("--pg72-marker-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-verify-report", required=True, type=Path)
    parser.add_argument("--prior-verify-report", required=True, type=Path)
    parser.add_argument("--mode", choices=("dry_run", "apply"), default="dry_run")
    parser.add_argument("--dry-run-report", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = run_reconciliation(
            sqlite_path=args.sqlite_path, source_data_dir=args.source_data_directory,
            staging_data_dir=args.staging_data_directory, target_database=args.target_database,
            pg71_report=args.pg71_report, pg72_marker_apply_report=args.pg72_marker_apply_report,
            pg72_key_apply_report=args.pg72_key_apply_report, pg72_key_verify_report=args.pg72_key_verify_report,
            prior_verify_report=args.prior_verify_report, mode=args.mode,
            dry_run_report=args.dry_run_report, report_path=args.report,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if result.get("status") in {"ready_for_apply", "passed"} else 2
    except PG73ReconciliationCommittedError as exc:
        failed = {"report_version": 1, "phase": PHASE, "mode": "apply",
                  "operation": OPERATION, "generated_at": pg73._utc_now(), "status": "blocked_after_commit",
                  "issues": [{"code": "pg73_reconciliation_post_commit_failure", "severity": "error", "message": str(exc)}],
                  "writes_performed": True, "data_transaction_committed": True,
                  "sqlite_source_modified": False, "postgresql_data_modified": True,
                  "production_cutover_authorized": False}
        try:
            pg73._write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(failed, indent=2, sort_keys=True), file=sys.stderr)
        return 2
    except PG73ReconciliationError as exc:
        failed = {"report_version": 1, "phase": PHASE, "mode": args.mode,
                  "operation": OPERATION, "generated_at": pg73._utc_now(), "status": "blocked",
                  "issues": [{"code": "pg73_reconciliation_blocked", "severity": "error", "message": str(exc)}],
                  "writes_performed": False, "sqlite_source_modified": False,
                  "production_cutover_authorized": False}
        try:
            pg73._write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(failed, indent=2, sort_keys=True), file=sys.stderr)
        return 2
    except pg73.PG73MigrationError as exc:
        # PG-7.3's lower-level migration validators emit curated, sanitized
        # messages. Preserve that detail instead of reducing it to an opaque
        # exception class name in the operator report.
        failed = {"report_version": 1, "phase": PHASE, "mode": args.mode,
                  "operation": OPERATION, "generated_at": pg73._utc_now(), "status": "blocked",
                  "issues": [{"code": "pg73_validation_blocked", "severity": "error", "message": str(exc)}],
                  "writes_performed": False, "sqlite_source_modified": False,
                  "production_cutover_authorized": False}
        try:
            pg73._write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(failed, indent=2, sort_keys=True), file=sys.stderr)
        return 2
    except Exception as exc:
        failed = {"report_version": 1, "phase": PHASE, "mode": args.mode,
                  "operation": OPERATION, "generated_at": pg73._utc_now(), "status": "blocked",
                  "issues": [{"code": "pg73_reconciliation_failed", "severity": "error",
                              "message": "The reconciliation failed before a confirmed commit; review the exception type and host logs."}],
                  "exception_type": type(exc).__name__, "writes_performed": False,
                  "sqlite_source_modified": False, "production_cutover_authorized": False}
        try:
            pg73._write_report(args.report, failed)
            print(json.dumps(failed, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(failed, indent=2, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
