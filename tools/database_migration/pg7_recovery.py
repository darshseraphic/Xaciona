"""PG-7.4: migrate TOTP recovery-code and verification-grant state exactly once."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from tools.database_migration.pg7_preflight import ORDER_BY, SECURITY_TABLES
from tools.database_migration.pg7_bulk_common import (
    acquire_advisory_xact_lock, advance_sequence, check_migrator_owner, digest_rows, open_backend, open_sqlite_readonly,
    read_json, safe_bytes, sequence_snapshot, target_digest, target_identity, utc_now, validate_report,
    validate_pg72_marker_bootstrap_contract, write_json,
)

PHASE = "PG-7.4"
TABLES = ("totp_recovery_codes", "security_verification_grants")
ADVISORY_LOCK = (1480667977, 1330538836)
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class PG74Error(RuntimeError):
    pass


def _source_inventory(source: sqlite3.Connection, now: int) -> dict[str, Any]:
    tables: dict[str, Any] = {}
    for table in TABLES:
        columns = SECURITY_TABLES[table]
        tables[table] = digest_rows(source, table, columns)
    bad_codes = int(source.execute("SELECT COUNT(*) FROM totp_recovery_codes WHERE length(code_hash)<>64 OR lower(code_hash) GLOB '*[^0-9a-f]*'").fetchone()[0])
    bad_grants = int(source.execute("SELECT COUNT(*) FROM security_verification_grants WHERE length(token_hash)<>64 OR lower(token_hash) GLOB '*[^0-9a-f]*'").fetchone()[0])
    bad_windows = int(source.execute("SELECT COUNT(*) FROM security_verification_grants WHERE expires_at<=issued_at").fetchone()[0])
    active = int(source.execute("SELECT COUNT(*) FROM security_verification_grants WHERE expires_at>? AND consumed_at IS NULL", (now,)).fetchone()[0])
    orphan_codes = int(source.execute("SELECT COUNT(*) FROM totp_recovery_codes r LEFT JOIN users u ON u.id=r.user_id WHERE u.id IS NULL").fetchone()[0])
    orphan_grants = int(source.execute("SELECT COUNT(*) FROM security_verification_grants g LEFT JOIN users u ON u.id=g.user_id LEFT JOIN sessions s ON s.session_id=g.session_id AND s.user_id=g.user_id WHERE u.id IS NULL OR s.session_id IS NULL").fetchone()[0])
    semantics = {"invalid_recovery_code_hashes": bad_codes, "invalid_verification_grant_hashes": bad_grants,
                 "invalid_verification_grant_windows": bad_windows, "active_verification_grants": active,
                 "recovery_codes_missing_users": orphan_codes, "verification_grants_missing_user_or_session": orphan_grants}
    if any(semantics[key] for key in ("invalid_recovery_code_hashes", "invalid_verification_grant_hashes",
                                      "invalid_verification_grant_windows", "recovery_codes_missing_users",
                                      "verification_grants_missing_user_or_session")):
        raise PG74Error("PG-7.4 source recovery/verification state failed semantic validation.")
    # Step-up grants are capabilities tied to a live session. None may survive the
    # security cutover; if any are active, the operator must let them expire/revoke them
    # in the source and create a fresh PG-7.1 inventory rather than transplanting them.
    if active:
        raise PG74Error("Active session-bound verification grants exist; revoke or allow them to expire before PG-7.4.")
    return {"tables": tables, "semantics": semantics}


def _target_snapshot(connection: Any) -> dict[str, Any]:
    return {table: target_digest(connection, table, SECURITY_TABLES[table]) for table in TABLES}


def _plan(src: Mapping[str, Any], dst: Mapping[str, Any], table: str) -> str:
    a, b = src["tables"][table], dst[table]
    if a["rows"] == b["rows"] and hmac.compare_digest(a["sha256"], b["sha256"]):
        return "already_matches_source"
    if b["rows"] == 0:
        return "insert_source_snapshot"
    raise PG74Error(f"PG-7.4 target {table} contains conflicting or partial records; refusing overwrite.")


def _insert_snapshot(source: sqlite3.Connection, target: Any, table: str) -> int:
    columns = SECURITY_TABLES[table]
    quoted = ",".join(columns)
    placeholders = ",".join("?" for _ in columns)
    cursor = source.execute(f"SELECT {quoted} FROM {table} ORDER BY {','.join(ORDER_BY[table])}")
    inserted = 0
    while True:
        rows = cursor.fetchmany(500)
        if not rows:
            break
        batch = [tuple(row[column] for column in columns) for row in rows]
        target.executemany(f"INSERT INTO xaciona.{table} ({quoted}) VALUES ({placeholders})", batch)
        inserted += len(batch)
    return inserted


def _validate_prerequisites(*, target_database: str, pg71: Path, pg72_marker: Path,
                             pg72_key_apply: Path, pg72_key_verify: Path, pg73_verify: Path) -> dict[str, Any]:
    r71 = validate_report(read_json(pg71, "PG-7.1"), phase="PG-7.1", mode="read_only_preflight",
                          target_database=target_database, accepted={"ready_for_pg7_2_with_warnings", "ready_for_pg7_2"})
    r72m = validate_report(read_json(pg72_marker, "PG-7.2 marker Apply"), phase="PG-7.2", mode="apply", target_database=target_database)
    r72a = validate_report(read_json(pg72_key_apply, "PG-7.2 key Apply"), phase="PG-7.2-key-provisioning", mode="apply", target_database=target_database)
    r72v = validate_report(read_json(pg72_key_verify, "PG-7.2 key VerifyOnly"), phase="PG-7.2-key-provisioning", mode="verify_only", target_database=target_database)
    r73 = validate_report(read_json(pg73_verify, "PG-7.3 VerifyOnly"), phase="PG-7.3", mode="verify_only", target_database=target_database)
    try:
        validate_pg72_marker_bootstrap_contract(r72m)
    except RuntimeError as exc:
        raise PG74Error(str(exc)) from exc
    if r72a.get("key_continuity", {}).get("staged_keys", {}).get("totp") != "copied_and_verified":
        raise PG74Error("PG-7.2 staged TOTP key is not verified.")
    if r72v.get("key_continuity", {}).get("staged_keys", {}).get("totp") != "verified_match":
        raise PG74Error("PG-7.2 TOTP key VerifyOnly is not accepted.")
    if r73.get("reconciliation", {}).get("rate_limit_buckets", {}).get("matches") is not True:
        raise PG74Error("PG-7.3 rate-limit state is not reconciled.")
    return {"pg71": r71.get("generated_at"), "pg72_marker_apply": r72m.get("generated_at"),
            "pg72_key_apply": r72a.get("generated_at"), "pg72_key_verify": r72v.get("generated_at"),
            "pg73_verify": r73.get("generated_at")}


def run_pg74(*, sqlite_path: Path, target_database: str, pg71_report: Path, pg72_marker_apply_report: Path,
             pg72_key_apply_report: Path, pg72_key_verify_report: Path, pg73_verify_report: Path,
             mode: str = "dry_run", dry_run_report: Path | None = None,
             state_migration_report: Path | None = None, report_path: Path) -> dict[str, Any]:
    if mode not in {"dry_run", "apply", "verify_only"}:
        raise PG74Error("Unsupported PG-7.4 mode.")
    prereq = _validate_prerequisites(target_database=target_database, pg71=pg71_report,
                                     pg72_marker=pg72_marker_apply_report, pg72_key_apply=pg72_key_apply_report,
                                     pg72_key_verify=pg72_key_verify_report, pg73_verify=pg73_verify_report)
    source = open_sqlite_readonly(sqlite_path)
    backend = open_backend(target_database)
    try:
        source_inv = _source_inventory(source, __import__('time').time_ns() // 1_000_000_000)
        with backend.transaction() as target:
            target.execute("SET TRANSACTION READ ONLY")
            identity = check_migrator_owner(target)
            target_identity(target, target_database, read_only=True)
            target_state = _target_snapshot(target)
            plans = {table: _plan(source_inv, target_state, table) for table in TABLES}
            sequences = {"totp_recovery_codes": sequence_snapshot(target, "totp_recovery_codes")}
            if not sequences["totp_recovery_codes"]["safe"]:
                raise PG74Error("PG-7.4 recovery-code identity sequence is unsafe.")
            premature = target.execute(
                "SELECT has_table_privilege('xaciona_app','xaciona.totp_recovery_codes','INSERT') OR "
                "has_table_privilege('xaciona_app','xaciona.security_verification_grants','INSERT')"
            ).fetchone()[0]
            if premature:
                raise PG74Error("PG-7.6 security runtime grants appear to have been applied prematurely.")
            audit_counts = {table: int(target.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])
                            for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state")}
            if any(audit_counts.values()):
                raise PG74Error("PG-7.4 unexpectedly found audit-chain rows; PG-7.5 ordering is violated.")
        if mode == "dry_run":
            status = "ready_for_apply"
            inserted = {table: 0 for table in TABLES}
            writes = committed = False
            after = target_state
            seq_after = sequences
            ref = None
        else:
            if mode == "apply":
                if dry_run_report is None:
                    raise PG74Error("PG-7.4 Apply requires a successful dry-run report.")
                dry = read_json(dry_run_report, "PG-7.4 dry-run")
                validate_report(dry, phase=PHASE, mode="dry_run", target_database=target_database, accepted={"ready_for_apply"})
                if dry.get("source_inventory") != source_inv:
                    raise PG74Error("PG-7.4 source state changed after dry-run.")
                inserted = {table: 0 for table in TABLES}
                with backend.transaction() as target:
                    target.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                    target.execute("SET LOCAL lock_timeout='15s'")
                    target.execute("SET LOCAL statement_timeout='300s'")
                    check_migrator_owner(target)
                    acquire_advisory_xact_lock(target, ADVISORY_LOCK)
                    target.execute("LOCK TABLE xaciona.totp_recovery_codes, xaciona.security_verification_grants IN SHARE ROW EXCLUSIVE MODE")
                    before = _target_snapshot(target)
                    current_plans = {table: _plan(source_inv, before, table) for table in TABLES}
                    if current_plans["totp_recovery_codes"] == "insert_source_snapshot":
                        inserted["totp_recovery_codes"] = _insert_snapshot(source, target, "totp_recovery_codes")
                    if current_plans["security_verification_grants"] == "insert_source_snapshot":
                        inserted["security_verification_grants"] = _insert_snapshot(source, target, "security_verification_grants")
                    seq_after = {"totp_recovery_codes": advance_sequence(target, "totp_recovery_codes")}
                    after = _target_snapshot(target)
                    for table in TABLES:
                        if after[table] != source_inv["tables"][table]:
                            raise PG74Error(f"PG-7.4 transactional reconciliation failed for {table}.")
                    audit_counts_after = {table: int(target.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])
                                          for table in ("security_audit_events", "security_audit_checkpoints", "security_audit_chain_state")}
                    if any(audit_counts_after.values()):
                        raise PG74Error("PG-7.4 changed audit-chain tables; rolling back.")
                status, writes, committed = "passed", True, True
                ref = {"generated_at": dry.get("generated_at"), "status": dry.get("status")}
            else:
                if state_migration_report is None:
                    raise PG74Error("PG-7.4 VerifyOnly requires the original Apply report.")
                apply_report = validate_report(read_json(state_migration_report, "PG-7.4 Apply"), phase=PHASE,
                                               mode="apply", target_database=target_database)
                if apply_report.get("data_transaction_committed") is not True or apply_report.get("source_inventory") != source_inv:
                    raise PG74Error("PG-7.4 original Apply report does not match the committed source snapshot.")
                with backend.transaction() as target:
                    target.execute("SET TRANSACTION READ ONLY")
                    check_migrator_owner(target)
                    target_identity(target, target_database, read_only=True)
                    after = _target_snapshot(target)
                    for table in TABLES:
                        if after[table] != source_inv["tables"][table]:
                            raise PG74Error(f"PG-7.4 VerifyOnly reconciliation failed for {table}.")
                    seq_after = {"totp_recovery_codes": sequence_snapshot(target, "totp_recovery_codes")}
                    if not seq_after["totp_recovery_codes"]["safe"]:
                        raise PG74Error("PG-7.4 VerifyOnly found an unsafe recovery-code sequence.")
                inserted = {table: 0 for table in TABLES}
                status, writes, committed = "passed", False, False
                ref = {"generated_at": apply_report.get("generated_at"), "status": apply_report.get("status")}
        report = {
            "report_version": 1, "phase": PHASE, "mode": mode, "generated_at": utc_now(), "status": status,
            "issues": [], "source_inventory": source_inv, "target_inventory": after,
            "migration_plan": plans, "inserted_rows": inserted, "sequences": seq_after,
            "prerequisites": prereq, "target": {"database": target_database, **identity},
            "active_verification_grants_policy": "must_be_zero_at_cutover", "active_verification_grants": 0,
            "audit_chain_initialized": False, "audit_chain_rows_untouched": True,
            "writes_performed": writes, "data_transaction_committed": committed,
            "sqlite_source_modified": False, "production_cutover_authorized": False,
            "redis": {"used": False, "required": False, "authoritative": False},
        }
        if ref:
            report["prior_report_reference"] = ref
        write_json(report_path, report)
        return report
    finally:
        source.rollback()
        source.close()
        backend.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.4 TOTP recovery and verification migration")
    parser.add_argument("--sqlite-path", required=True, type=Path)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--pg71-report", required=True, type=Path)
    parser.add_argument("--pg72-marker-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-apply-report", required=True, type=Path)
    parser.add_argument("--pg72-key-verify-report", required=True, type=Path)
    parser.add_argument("--pg73-verify-report", required=True, type=Path)
    parser.add_argument("--mode", choices=("dry_run", "apply", "verify_only"), default="dry_run")
    parser.add_argument("--dry-run-report", type=Path)
    parser.add_argument("--state-migration-report", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = run_pg74(sqlite_path=args.sqlite_path, target_database=args.target_database,
                          pg71_report=args.pg71_report, pg72_marker_apply_report=args.pg72_marker_apply_report,
                          pg72_key_apply_report=args.pg72_key_apply_report, pg72_key_verify_report=args.pg72_key_verify_report,
                          pg73_verify_report=args.pg73_verify_report, mode=args.mode,
                          dry_run_report=args.dry_run_report, state_migration_report=args.state_migration_report,
                          report_path=args.report)
        print(json.dumps(report, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if report["status"] in {"ready_for_apply", "passed"} else 2
    except Exception as exc:
        payload = {"report_version": 1, "phase": PHASE, "mode": args.mode, "generated_at": utc_now(),
                   "status": "blocked", "issues": [{"code": "pg74_blocked", "severity": "error", "message": str(exc)}],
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
