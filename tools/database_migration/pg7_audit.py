"""PG-7.5: import the original tamper-evident audit history without rehashing it."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping

from app.audit import AUDIT_RETENTION_SECONDS
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration.pg7_preflight import SECURITY_TABLES, _hash_record
from tools.database_migration.pg7_bulk_common import (
    acquire_advisory_xact_lock, advance_sequence, check_migrator_owner, digest_rows, open_backend, open_sqlite_readonly,
    read_json, safe_bytes, sequence_snapshot, target_digest, target_identity, utc_now,
    validate_report, validate_pg72_marker_bootstrap_contract, write_json,
)

PHASE = "PG-7.5"
AUDIT_TABLES = ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state", "security_audit_alerts")
SEQUENCE_TABLES = ("security_audit_events", "security_audit_checkpoints", "security_audit_alerts")
ADVISORY_LOCK = (1480667977, 1330538837)
READY_NAME = ".xaciona-pg7-audit-chain-ready"
DESCRIPTOR_NAME = ".xaciona-pg7-staging"
PENDING_NAME = ".xaciona-pg7-audit-chain-import-pending"


class PG75Error(RuntimeError):
    pass


def _with_audit_key(path: Path, fn, connection):
    from app import audit as audit_module
    previous = audit_module.AUDIT_KEY_PATH
    try:
        audit_module.AUDIT_KEY_PATH = Path(path)
        return fn(connection)
    finally:
        audit_module.AUDIT_KEY_PATH = previous


def _verify_source_chain(source: sqlite3.Connection, source_data_dir: Path) -> dict[str, Any]:
    from app.audit import verify_chain
    report = _with_audit_key(source_data_dir / "audit.key", verify_chain, source)
    if report.get("status") != "verified":
        raise PG75Error("The original SQLite audit chain failed verification; refusing to import it.")
    return report


def _verify_target_chain(target: Any, staging_data_dir: Path) -> dict[str, Any]:
    from app.audit import verify_chain
    report = _with_audit_key(staging_data_dir / "audit.key", verify_chain, target)
    if report.get("status") != "verified":
        raise PG75Error("The imported PostgreSQL audit chain failed verification.")
    return report


def _source_inventory(source: sqlite3.Connection) -> dict[str, Any]:
    tables = {table: digest_rows(source, table, SECURITY_TABLES[table]) for table in AUDIT_TABLES}
    state = digest_rows(source, "security_state", SECURITY_TABLES["security_state"])
    required_markers = {str(row["key"]): str(row["value"]) for row in source.execute(
        "SELECT key,value FROM security_state WHERE key IN ('audit_key_check','bootstrap_completed')"
    )}
    if set(required_markers) != {"audit_key_check", "bootstrap_completed"}:
        raise PG75Error("Source security-state markers are incomplete.")
    if tables["security_audit_chain_state"]["rows"] != 1 or tables["security_audit_checkpoints"]["rows"] < 1:
        raise PG75Error("Source audit chain state or baseline checkpoint is missing.")
    return {"tables": tables, "security_state": state, "marker_keys": sorted(required_markers)}


def _target_inventory(target: Any) -> dict[str, Any]:
    tables = {table: target_digest(target, table, SECURITY_TABLES[table]) for table in AUDIT_TABLES}
    state = target_digest(target, "security_state", SECURITY_TABLES["security_state"])
    return {"tables": tables, "security_state": state}


def _same(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return int(left["rows"]) == int(right["rows"]) and hmac.compare_digest(str(left["sha256"]), str(right["sha256"]))


def _insert_table(source: sqlite3.Connection, target: Any, table: str) -> int:
    columns = SECURITY_TABLES[table]
    names = ",".join(columns)
    placeholders = ",".join("?" for _ in columns)
    from tools.database_migration.pg7_preflight import ORDER_BY
    cursor = source.execute(f"SELECT {names} FROM {table} ORDER BY {','.join(ORDER_BY[table])}")
    count = 0
    while True:
        batch = cursor.fetchmany(250)
        if not batch:
            break
        target.executemany(f"INSERT INTO xaciona.{table} ({names}) VALUES ({placeholders})",
                           [tuple(row[column] for column in columns) for row in batch])
        count += len(batch)
    return count


def _require_report_table_match(report: Mapping[str, Any], table: str, label: str) -> None:
    reconciliation = report.get("reconciliation")
    if not isinstance(reconciliation, Mapping):
        raise PG75Error(f"{label} report is missing its reconciliation section.")
    item = reconciliation.get(table)
    if not isinstance(item, Mapping) or item.get("matches") is not True:
        raise PG75Error(f"{label} report does not prove reconciliation for {table}.")


def _validate_prerequisites(target_database: str, pg71: Path, pg72_marker: Path, pg72_key_apply: Path,
                             pg72_key_verify: Path, pg73_verify: Path, pg74_verify: Path) -> dict[str, Any]:
    r71 = validate_report(read_json(pg71, "PG-7.1"), phase="PG-7.1", mode="read_only_preflight",
                          target_database=target_database,
                          accepted={"ready_for_pg7_2", "ready_for_pg7_2_with_warnings"})
    r72m = validate_report(read_json(pg72_marker, "PG-7.2 marker Apply"), phase="PG-7.2",
                           mode="apply", target_database=target_database)
    r72a = validate_report(read_json(pg72_key_apply, "PG-7.2 key Apply"), phase="PG-7.2-key-provisioning",
                           mode="apply", target_database=target_database)
    r72v = validate_report(read_json(pg72_key_verify, "PG-7.2 key VerifyOnly"), phase="PG-7.2-key-provisioning",
                           mode="verify_only", target_database=target_database)
    r73 = validate_report(read_json(pg73_verify, "PG-7.3 VerifyOnly"), phase="PG-7.3",
                          mode="verify_only", target_database=target_database)
    r74 = validate_report(read_json(pg74_verify, "PG-7.4 VerifyOnly"), phase="PG-7.4",
                          mode="verify_only", target_database=target_database)

    if r71.get("source", {}).get("read_only") is not True or r71.get("writes_performed") is not False:
        raise PG75Error("PG-7.1 prerequisite does not prove a read-only source preflight.")
    source_key_state = r71.get("source", {}).get("keys_and_integrity", {})
    if (source_key_state.get("audit_chain", {}).get("status") != "verified"
            or source_key_state.get("key_marker_validation", {}).get("audit") != "verified"
            or source_key_state.get("key_marker_validation", {}).get("rate_limit") != "verified"):
        raise PG75Error("PG-7.1 did not verify the original audit chain and both key markers.")

    try:
        validate_pg72_marker_bootstrap_contract(r72m)
    except RuntimeError as exc:
        raise PG75Error(str(exc)) from exc

    for label, payload, mode, expected_staged_status in (
        ("PG-7.2 staging-key Apply", r72a, "apply", "copied_and_verified"),
        ("PG-7.2 staging-key VerifyOnly", r72v, "verify_only", "verified_match"),
    ):
        continuity = payload.get("key_continuity", {})
        staged = continuity.get("staged_keys", {})
        if (payload.get("mode") != mode or payload.get("status") != "passed"
                or payload.get("keys_rotated") is not False
                or continuity.get("audit_chain_staged_key_status") != "verified_with_staged_key"
                or continuity.get("rate_limit_fingerprint_compatibility") != "verified"
                or continuity.get("totp_source_target_material_matches") is not True
                or any(staged.get(name) != expected_staged_status for name in ("audit", "rate_limit", "totp"))):
            raise PG75Error(f"{label} does not prove all three staged keys and their continuity checks.")
        guard_state = payload.get("startup_guard", {})
        if (guard_state.get("application_startup_blocked_until_pg75") is not True
                or guard_state.get("pending_marker_present") is not True
                or guard_state.get("ready_marker_present") is not False):
            raise PG75Error(f"{label} does not prove the PG-7.5 startup guard remains active.")

    pg73_apply_ref = r73.get("prior_apply_reference", {})
    if r73.get("status") != "passed" or pg73_apply_ref.get("status") != "passed":
        raise PG75Error("PG-7.3 VerifyOnly does not reference a successfully committed rate-limit migration.")
    for table in ("rate_limit_buckets", "security_events", "rate_limit_last_cleanup_at"):
        _require_report_table_match(r73, table, "PG-7.3")
    retention = r73.get("retention", {})
    if (retention.get("expired_buckets_deleted_during_migration") != 0
            or retention.get("security_events_deleted_during_migration") != 0
            or retention.get("all_source_rows_preserved") is not True):
        raise PG75Error("PG-7.3 report does not prove preservation of the complete security telemetry snapshot.")

    pg74_apply_ref = r74.get("prior_report_reference", {})
    if (r74.get("status") != "passed" or pg74_apply_ref.get("status") != "passed"
            or r74.get("active_verification_grants") != 0):
        raise PG75Error("PG-7.4 VerifyOnly does not prove committed recovery state with zero active grants.")
    src74 = r74.get("source_inventory", {}).get("tables", {})
    dst74 = r74.get("target_inventory", {})
    for table in ("totp_recovery_codes", "security_verification_grants"):
        src_item = src74.get(table)
        dst_item = dst74.get(table)
        if not isinstance(src_item, Mapping) or not isinstance(dst_item, Mapping) or not _same(src_item, dst_item):
            raise PG75Error(f"PG-7.4 VerifyOnly does not prove source/target equality for {table}.")

    return {"pg71": r71.get("generated_at"), "pg72_marker": r72m.get("generated_at"),
            "pg72_key_apply": r72a.get("generated_at"), "pg72_key_verify": r72v.get("generated_at"),
            "pg73_verify": r73.get("generated_at"), "pg74_verify": r74.get("generated_at"),
            "pg73_source_snapshot_verified": True, "pg74_source_snapshot_verified": True}


def _verify_prior_security_source_snapshots(source: sqlite3.Connection, pg73_report: Mapping[str, Any],
                                             pg74_report: Mapping[str, Any]) -> dict[str, Any]:
    """Reject source drift between PG-7.3/7.4 acceptance and the audit-chain import."""
    current_rate = {
        table: digest_rows(source, table, SECURITY_TABLES[table])
        for table in ("rate_limit_buckets", "security_events")
    }
    current_cleanup_rows = source.execute(
        "SELECT key,value,updated_at,updated_by_user_id FROM server_settings WHERE key='rate_limit_last_cleanup_at'"
    ).fetchall()
    if len(current_cleanup_rows) != 1:
        raise PG75Error("The source rate-limit cleanup marker is missing or duplicated before PG-7.5.")
    cleanup_digest = hashlib.sha256()
    _hash_record(cleanup_digest, tuple(current_cleanup_rows[0]))
    current_cleanup = {"rows": 1, "sha256": cleanup_digest.hexdigest()}
    report73_source = pg73_report.get("source_inventory", {})
    report73_tables = report73_source.get("tables", {})
    for table in ("rate_limit_buckets", "security_events"):
        if not isinstance(report73_tables.get(table), Mapping) or not _same(current_rate[table], report73_tables[table]):
            raise PG75Error(f"SQLite {table} changed after accepted PG-7.3 VerifyOnly; rerun the source preflight and dependent phases.")
    if not isinstance(report73_source.get("rate_limit_last_cleanup_at"), Mapping) or not _same(
            current_cleanup, report73_source["rate_limit_last_cleanup_at"]):
        raise PG75Error("SQLite rate_limit_last_cleanup_at changed after PG-7.3 VerifyOnly.")

    current_recovery = {
        table: digest_rows(source, table, SECURITY_TABLES[table])
        for table in ("totp_recovery_codes", "security_verification_grants")
    }
    report74_tables = pg74_report.get("source_inventory", {}).get("tables", {})
    for table in current_recovery:
        if not isinstance(report74_tables.get(table), Mapping) or not _same(current_recovery[table], report74_tables[table]):
            raise PG75Error(f"SQLite {table} changed after accepted PG-7.4 VerifyOnly; rerun the source preflight and dependent phases.")
    return {"pg73_rate_limit_snapshot_unchanged": True, "pg73_security_events_snapshot_unchanged": True,
            "pg73_cleanup_setting_unchanged": True, "pg74_recovery_snapshot_unchanged": True}


def _guard_state(staging_data_dir: Path, target_database: str) -> dict[str, bool]:
    descriptor = staging_data_dir / DESCRIPTOR_NAME
    pending = staging_data_dir / PENDING_NAME
    ready = staging_data_dir / READY_NAME
    if not descriptor.is_file() or not pending.is_file() or ready.exists():
        raise PG75Error("PG-7.5 requires the active startup guard and pending marker, with no ready marker.")
    try:
        payload = json.loads(descriptor.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PG75Error("PG-7 staging descriptor is invalid.") from exc
    if payload.get("target_database") != target_database or payload.get("format_version") != 1:
        raise PG75Error("PG-7 staging descriptor does not match the requested target database.")
    return {"descriptor_present": True, "pending_marker_present": True, "ready_marker_absent": True}


def _plan(source_inventory: Mapping[str, Any], target_inventory: Mapping[str, Any]) -> dict[str, str]:
    state_src = source_inventory["security_state"]
    state_dst = target_inventory["security_state"]
    if not _same(state_src, state_dst):
        raise PG75Error("PG-7.5 security_state marker rows do not exactly match PG-7.2; refusing to rewrite markers.")
    plans: dict[str, str] = {}
    nonempty_already_present = False
    nonempty_pending = False
    for table in AUDIT_TABLES:
        src = source_inventory["tables"][table]
        dst = target_inventory["tables"][table]
        source_rows = int(src["rows"])
        target_rows = int(dst["rows"])
        if _same(src, dst):
            # Empty source/target tables are a legitimate no-op, not evidence
            # that another table was partially imported in an earlier run.
            plan = "already_matches_source" if source_rows else "no_op_both_empty"
            if source_rows:
                nonempty_already_present = True
        elif target_rows == 0:
            plan = "insert_source_snapshot"
            if source_rows:
                nonempty_pending = True
        else:
            raise PG75Error(f"PG-7.5 target {table} contains conflicting/partial records; refusing overwrite.")
        plans[table] = plan
    if nonempty_already_present and nonempty_pending:
        raise PG75Error("PG-7.5 target contains a partially imported non-empty audit chain; stop for forensic reconciliation.")
    return plans


def _report(*, mode: str, status: str, target_database: str, source_inventory: Mapping[str, Any],
            target_inventory: Mapping[str, Any], source_chain: Mapping[str, Any], target_chain: Mapping[str, Any] | None,
            plans: Mapping[str, str], inserted: Mapping[str, int], sequences: Mapping[str, Any],
            prerequisites: Mapping[str, Any], guard: Mapping[str, Any], writes: bool, committed: bool,
            startup_released: bool = False, prior: Mapping[str, Any] | None = None) -> dict[str, Any]:
    comparisons = {table: {"matches": _same(source_inventory["tables"][table], target_inventory["tables"][table]),
                           "source_rows": source_inventory["tables"][table]["rows"],
                           "target_rows": target_inventory["tables"][table]["rows"],
                           "source_sha256": source_inventory["tables"][table]["sha256"],
                           "target_sha256": target_inventory["tables"][table]["sha256"]} for table in AUDIT_TABLES}
    state_match = _same(source_inventory["security_state"], target_inventory["security_state"])
    return {"report_version": 1, "phase": PHASE, "mode": mode, "generated_at": utc_now(), "status": status,
            "issues": [], "source_inventory": source_inventory, "target_inventory": target_inventory,
            "reconciliation": {"tables": comparisons, "security_state_matches_pg72": state_match,
                               "all_audit_tables_match": all(v["matches"] for v in comparisons.values())},
            "migration_plan": dict(plans), "inserted_rows": dict(inserted),
            "source_audit_chain": dict(source_chain), "audit_chain": dict(target_chain or {"status": "not_verified_in_dry_run"}),
            "sequences": dict(sequences), "startup_guard": {**dict(guard), "released": startup_released},
            "prerequisites": dict(prerequisites), "target": {"database": target_database, "schema": "xaciona"},
            "legacy_baseline_preserved": True, "event_hashes_recomputed": False,
            "sqlite_source_modified": False, "postgresql_data_modified": writes,
            "writes_performed": writes, "data_transaction_committed": committed,
            "production_cutover_authorized": False, "redis": {"used": False, "required": False, "authoritative": False},
            **({"prior_apply_reference": dict(prior)} if prior else {})}


def _write_signed_ready_marker(staging_data_dir: Path, target_database: str, verification_report: Mapping[str, Any]) -> None:
    from app.pg7_startup_guard import release_marker_payload, READY_NAME
    key = safe_bytes(staging_data_dir / "audit.key", "staged audit key")
    payload = release_marker_payload(target_database=target_database, verification_report=dict(verification_report), audit_key=key)
    path = staging_data_dir / READY_NAME
    if path.exists() or path.is_symlink():
        existing = safe_bytes(path, "existing PG-7.5 ready marker")
        if not hmac.compare_digest(existing, payload):
            raise PG75Error("An existing PG-7.5 ready marker conflicts with the verified release payload.")
        return
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(temp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def run_pg75(*, sqlite_path: Path, source_data_dir: Path, staging_data_dir: Path, target_database: str,
             pg71_report: Path, pg72_marker_apply_report: Path, pg72_key_apply_report: Path,
             pg72_key_verify_report: Path, pg73_verify_report: Path, pg74_verify_report: Path,
             mode: str = "dry_run", dry_run_report: Path | None = None,
             state_migration_report: Path | None = None, release_startup: bool = False,
             report_path: Path) -> dict[str, Any]:
    prereq = _validate_prerequisites(target_database, pg71_report, pg72_marker_apply_report,
                                     pg72_key_apply_report, pg72_key_verify_report, pg73_verify_report, pg74_verify_report)
    source = open_sqlite_readonly(sqlite_path)
    backend = open_backend(target_database)
    try:
        source_chain = _verify_source_chain(source, source_data_dir)
        source_inventory = _source_inventory(source)
        pg73_snapshot = read_json(pg73_verify_report, "PG-7.3 VerifyOnly")
        pg74_snapshot = read_json(pg74_verify_report, "PG-7.4 VerifyOnly")
        source_phase_snapshots = _verify_prior_security_source_snapshots(source, pg73_snapshot, pg74_snapshot)
        staged_audit_key = safe_bytes(staging_data_dir / "audit.key", "staged audit key")
        source_audit_key = safe_bytes(source_data_dir / "audit.key", "source audit key")
        if not hmac.compare_digest(source_audit_key, staged_audit_key):
            raise PG75Error("Staged audit key does not exactly match the verified source key.")
        guard = _guard_state(staging_data_dir, target_database)
        with backend.transaction() as target:
            target.execute("SET TRANSACTION READ ONLY")
            identity = check_migrator_owner(target)
            target_identity(target, target_database, read_only=True)
            target_inventory = _target_inventory(target)
            plans = _plan(source_inventory, target_inventory)
            sequences = {table: sequence_snapshot(target, table) for table in SEQUENCE_TABLES}
            if any(not item["safe"] for item in sequences.values()):
                raise PG75Error("One or more audit identity sequences are unsafe before PG-7.5.")
        if mode == "dry_run":
            if release_startup:
                raise PG75Error("Startup release is not permitted during dry-run.")
            inserted = {table: 0 for table in AUDIT_TABLES}
            report = _report(mode=mode, status="ready_for_apply", target_database=target_database,
                             source_inventory=source_inventory, target_inventory=target_inventory,
                             source_chain=source_chain, target_chain=None, plans=plans, inserted=inserted,
                             sequences=sequences, prerequisites=prereq, guard=guard, writes=False, committed=False)
        elif mode == "apply":
            if dry_run_report is None:
                raise PG75Error("PG-7.5 Apply requires an accepted dry-run report.")
            dry = validate_report(read_json(dry_run_report, "PG-7.5 dry-run"), phase=PHASE,
                                  mode="dry_run", target_database=target_database, accepted={"ready_for_apply"})
            if dry.get("source_inventory") != source_inventory:
                raise PG75Error("Audit source inventory changed after PG-7.5 dry-run.")
            inserted = {table: 0 for table in AUDIT_TABLES}
            with backend.transaction() as target:
                target.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                target.execute("SET LOCAL lock_timeout='20s'")
                target.execute("SET LOCAL statement_timeout='600s'")
                target.execute("SET LOCAL synchronous_commit=on")
                check_migrator_owner(target)
                acquire_advisory_xact_lock(target, ADVISORY_LOCK)
                target.execute("LOCK TABLE xaciona.security_audit_events, xaciona.security_audit_checkpoints, xaciona.security_audit_chain_state, xaciona.security_audit_alerts, xaciona.security_state IN SHARE ROW EXCLUSIVE MODE")
                before = _target_inventory(target)
                current_plans = _plan(source_inventory, before)
                for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state", "security_audit_alerts"):
                    if current_plans[table] == "insert_source_snapshot":
                        inserted[table] = _insert_table(source, target, table)
                seq_after = {table: advance_sequence(target, table) for table in SEQUENCE_TABLES}
                after = _target_inventory(target)
                for table in AUDIT_TABLES:
                    if not _same(source_inventory["tables"][table], after["tables"][table]):
                        raise PG75Error(f"PG-7.5 transactional hash reconciliation failed for {table}.")
                if not _same(source_inventory["security_state"], after["security_state"]):
                    raise PG75Error("PG-7.5 modified the PG-7.2 security-state markers; rolling back.")
                target_chain = _verify_target_chain(target, staging_data_dir)
                if (int(target_chain.get("last_event_id", -1)) != int(source_chain.get("last_event_id", -2))
                    or int(target_chain.get("checkpoint_count", -1)) != int(source_chain.get("checkpoint_count", -2))):
                    raise PG75Error("Imported audit chain high-water mark or checkpoint count differs from SQLite.")
            report = _report(mode=mode, status="passed", target_database=target_database,
                             source_inventory=source_inventory, target_inventory=after, source_chain=source_chain,
                             target_chain=target_chain, plans=plans, inserted=inserted, sequences=seq_after,
                             prerequisites=prereq, guard=guard, writes=True, committed=True,
                             prior={"generated_at": dry.get("generated_at"), "status": dry.get("status")})
        elif mode == "verify_only":
            if state_migration_report is None:
                raise PG75Error("PG-7.5 VerifyOnly requires the original Apply report.")
            apply_report = validate_report(read_json(state_migration_report, "PG-7.5 Apply"), phase=PHASE,
                                           mode="apply", target_database=target_database)
            if apply_report.get("data_transaction_committed") is not True or apply_report.get("source_inventory") != source_inventory:
                raise PG75Error("PG-7.5 Apply report does not match the current source inventory.")
            with backend.transaction() as target:
                target.execute("SET TRANSACTION READ ONLY")
                check_migrator_owner(target)
                target_identity(target, target_database, read_only=True)
                after = _target_inventory(target)
                for table in AUDIT_TABLES:
                    if not _same(source_inventory["tables"][table], after["tables"][table]):
                        raise PG75Error(f"PG-7.5 VerifyOnly row/hash mismatch for {table}.")
                if not _same(source_inventory["security_state"], after["security_state"]):
                    raise PG75Error("PG-7.5 VerifyOnly security_state mismatch.")
                target_chain = _verify_target_chain(target, staging_data_dir)
                seq_after = {table: sequence_snapshot(target, table) for table in SEQUENCE_TABLES}
                if any(not item["safe"] for item in seq_after.values()):
                    raise PG75Error("PG-7.5 VerifyOnly found an unsafe audit identity sequence.")
            if int(target_chain.get("last_event_id", -1)) != int(source_chain.get("last_event_id", -2)):
                raise PG75Error("PG-7.5 VerifyOnly audit high-water mark mismatch.")
            report = _report(mode=mode, status="passed", target_database=target_database,
                             source_inventory=source_inventory, target_inventory=after, source_chain=source_chain,
                             target_chain=target_chain, plans={table: "already_matches_source" for table in AUDIT_TABLES},
                             inserted={table: 0 for table in AUDIT_TABLES}, sequences=seq_after,
                             prerequisites=prereq, guard=guard, writes=False, committed=False,
                             prior={"generated_at": apply_report.get("generated_at"), "status": apply_report.get("status")})
            if release_startup:
                _write_signed_ready_marker(staging_data_dir, target_database, report)
                report["startup_guard"]["released"] = True
                report["startup_guard"]["ready_marker_signed"] = True
        else:
            raise PG75Error("Unsupported PG-7.5 mode.")
        report["source_phase_snapshot_validation"] = source_phase_snapshots
        report["generated_at"] = utc_now()
        write_json(report_path, report)
        return report
    finally:
        source.rollback()
        source.close()
        backend.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.5 audit history and integrity-chain migration")
    parser.add_argument("--sqlite-path", required=True, type=Path)
    parser.add_argument("--source-data-directory", required=True, type=Path)
    parser.add_argument("--staging-data-directory", required=True, type=Path)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--pg71-report", required=True, type=Path)
    parser.add_argument("--pg72-marker-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-verify-report", required=True, type=Path)
    parser.add_argument("--pg73-verify-report", required=True, type=Path)
    parser.add_argument("--pg74-verify-report", required=True, type=Path)
    parser.add_argument("--mode", choices=("dry_run", "apply", "verify_only"), default="dry_run")
    parser.add_argument("--dry-run-report", type=Path)
    parser.add_argument("--state-migration-report", type=Path)
    parser.add_argument("--release-startup", action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = run_pg75(sqlite_path=args.sqlite_path, source_data_dir=args.source_data_directory,
                          staging_data_dir=args.staging_data_directory, target_database=args.target_database,
                          pg71_report=args.pg71_report, pg72_marker_apply_report=args.pg72_marker_apply_report,
                          pg72_key_apply_report=args.pg72_key_apply_report, pg72_key_verify_report=args.pg72_key_verify_report,
                          pg73_verify_report=args.pg73_verify_report, pg74_verify_report=args.pg74_verify_report,
                          mode=args.mode, dry_run_report=args.dry_run_report,
                          state_migration_report=args.state_migration_report, release_startup=args.release_startup,
                          report_path=args.report)
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if report["status"] in {"ready_for_apply", "passed"} else 2
    except Exception as exc:
        payload = {"report_version": 1, "phase": PHASE, "mode": args.mode, "generated_at": utc_now(),
                   "status": "blocked", "issues": [{"code": "pg75_blocked", "severity": "error", "message": str(exc)}],
                   "writes_performed": False, "sqlite_source_modified": False, "production_cutover_authorized": False}
        try:
            write_json(args.report, payload)
            print(json.dumps(payload, indent=2))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(payload), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
