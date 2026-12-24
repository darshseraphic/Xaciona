"""PG-7.8 integrity, concurrent-writer and restored-backup verification helpers."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from app.database.config import load_database_settings
from app.database.backends.postgresql import PostgreSQLBackend
from tools.database_migration.pg7_bulk_common import read_json, safe_bytes, utc_now, write_json, target_identity

PHASE = "PG-7.8"


class PG78Error(RuntimeError):
    pass


def _count_run_audit_events(connection: Any, *, audit_scope: str, before_event_id: int) -> int:
    """Count only append-only evidence created by this unique PG-7.8 run."""
    if not audit_scope.startswith("pg7.8.concurrent.audit.") or before_event_id < 0:
        raise PG78Error("PG-7.8 audit evidence scope or starting event ID is invalid.")
    row = connection.execute(
        "SELECT COUNT(*) FROM security_audit_events WHERE action_scope=? AND id>?",
        (audit_scope, before_event_id),
    ).fetchone()
    return int(row[0])


def _require_reports(target_database: str, pg76: Path, pg77: Path) -> dict[str, Any]:
    p76 = read_json(pg76, "PG-7.6 VerifyOnly")
    p77 = read_json(pg77, "PG-7.7 runtime acceptance")
    if p76.get("phase") != "PG-7.6" or p76.get("mode") != "verify_only" or p76.get("status") != "passed":
        raise PG78Error("PG-7.6 VerifyOnly must pass before PG-7.8.")
    if p77.get("phase") != "PG-7.7" or p77.get("mode") != "runtime_acceptance" or p77.get("status") != "passed":
        raise PG78Error("PG-7.7 real HTTP runtime acceptance must pass before PG-7.8.")
    if p76.get("target", {}).get("database") != target_database or p77.get("target", {}).get("database") != target_database:
        raise PG78Error("PG-7.6/7.7 prerequisite reports target a different database.")
    if p77.get("sqlite_source_modified") is not False or p77.get("production_cutover_authorized") is not False:
        raise PG78Error("PG-7.7 report violates the production safety boundary.")
    return {"pg76_verify": p76.get("generated_at"), "pg77_runtime": p77.get("generated_at")}


def run_pg78_concurrency(*, target_database: str, pg76_verify_report: Path,
                         pg77_runtime_report: Path, report_path: Path,
                         workers: int = 8, events_per_worker: int = 10) -> dict[str, Any]:
    if not (2 <= workers <= 32 and 2 <= events_per_worker <= 100):
        raise PG78Error("PG-7.8 concurrency bounds must be workers 2..32 and events 2..100.")
    prerequisites = _require_reports(target_database, pg76_verify_report, pg77_runtime_report)
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_app" or settings.postgres_database != target_database:
        raise PG78Error("PG-7.8 concurrency acceptance must use xaciona_app.")
    from app import audit, rate_limit
    from app.db import db

    with db() as conn:
        before = audit.verify_chain(conn)
        if before.get("status") != "verified":
            raise PG78Error("Audit chain is not valid before concurrent-writer acceptance.")
        before_id = int(before.get("last_event_id", 0))

    total = workers * events_per_worker
    errors: list[str] = []
    event_ids: list[int] = []
    elapsed = 0.0
    run_id = secrets.token_hex(12)
    rate_scope = "pg78_hot_bucket_" + run_id
    audit_scope = "pg7.8.concurrent.audit." + run_id
    raw_key = secrets.token_urlsafe(32)
    fingerprint: str | None = None
    rate_calls = max(20, total)
    retries: list[int] = []
    telemetry_count = 0
    retained = 0
    bucket_seen = False
    cleanup_ok = False
    cleanup_exception: str | None = None
    chain_after: dict[str, Any] = {"status": "not_checked"}
    final_chain: dict[str, Any] = {"status": "not_checked"}

    try:
        def append_event(worker: int, ordinal: int) -> int:
            with db() as conn:
                conn.execute("SET LOCAL lock_timeout='20s'")
                conn.execute("SET LOCAL statement_timeout='60s'")
                return audit.write_event(
                    conn, event_type="pg78_concurrency_probe", result="success",
                    action_scope=audit_scope, metadata={"worker": worker, "ordinal": ordinal, "run_id": run_id},
                    source_hint="local/unknown", severity="informational",
                )

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="xaciona-pg78-audit") as pool:
            futures = [pool.submit(append_event, w, i) for w in range(workers) for i in range(events_per_worker)]
            for future in as_completed(futures):
                try:
                    event_ids.append(int(future.result()))
                except Exception as exc:
                    errors.append(type(exc).__name__)
        elapsed = time.perf_counter() - started
        if not errors and len(set(event_ids)) != total:
            errors.append("duplicate_audit_event_id")

        # A single synthetic bucket exercises the persistent token budget under
        # contention. The new per-bucket advisory lock must ensure exactly ten
        # successful consumes from a ten-token budget.
        rate_limit.initialize_key()
        fingerprint = rate_limit.fingerprint(rate_scope, raw_key)

        def consume_one(_index: int) -> int:
            return int(rate_limit.consume_request_budget(rate_scope, raw_key, 10, 3600))

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="xaciona-pg78-rate") as pool:
            for result in pool.map(consume_one, range(rate_calls)):
                retries.append(result)

        with db() as conn:
            bucket_seen = conn.execute(
                "SELECT 1 FROM rate_limit_buckets WHERE scope=? AND key_hash=?", (rate_scope, fingerprint)
            ).fetchone() is not None
            telemetry_count = int(conn.execute(
                "SELECT COUNT(*) FROM security_events WHERE scope=?", (rate_scope,)
            ).fetchone()[0])
            chain_after = audit.verify_chain(conn)
            retained = _count_run_audit_events(conn, audit_scope=audit_scope, before_event_id=before_id)
    except Exception as exc:
        errors.append(type(exc).__name__)
    finally:
        # Cleanup is attempted even if a concurrent worker or assertion fails.
        # Only this run's unpredictable synthetic scope/fingerprint is removed.
        try:
            if fingerprint is not None:
                with db() as conn:
                    conn.execute("DELETE FROM security_events WHERE scope=?", (rate_scope,))
                    conn.execute("DELETE FROM rate_limit_buckets WHERE scope=? AND key_hash=?", (rate_scope, fingerprint))
                with db() as conn:
                    remaining = conn.execute(
                        "SELECT 1 FROM rate_limit_buckets WHERE scope=? AND key_hash=?", (rate_scope, fingerprint)
                    ).fetchone()
                    telemetry_remaining = int(conn.execute(
                        "SELECT COUNT(*) FROM security_events WHERE scope=?", (rate_scope,)
                    ).fetchone()[0])
                    final_chain = audit.verify_chain(conn)
                cleanup_ok = remaining is None and telemetry_remaining == 0
            else:
                cleanup_ok = True
        except Exception as exc:
            cleanup_exception = type(exc).__name__
            cleanup_ok = False

    allowed = sum(1 for value in retries if value == 0)
    expected_success = min(10, rate_calls)
    checks = {
        "audit_chain_valid_before": before.get("status") == "verified",
        "concurrent_audit_events_unique": len(set(event_ids)) == total and not errors,
        "concurrent_audit_events_retained": retained == total,
        "audit_chain_valid_after_concurrency": chain_after.get("status") == "verified",
        "rate_limit_hot_bucket_enforced": allowed == expected_success and len(retries) == rate_calls,
        "rate_limit_bucket_created": bucket_seen,
        "rate_limit_telemetry_created": telemetry_count >= 1,
        "rate_limit_fixture_and_telemetry_cleaned": cleanup_ok,
        "audit_chain_valid_after_cleanup": final_chain.get("status") == "verified",
    }
    passed = all(checks.values())
    report = {"report_version": 1, "phase": PHASE, "mode": "concurrency_acceptance",
              "generated_at": utc_now(), "status": "passed" if passed else "blocked",
              "issues": [] if passed else [{"code": "pg78_concurrency_failed", "severity": "error",
                                             "message": "One or more PG-7.8 concurrency, chain-integrity or cleanup checks failed."}],
              "checks": checks, "workers": workers, "audit_events_requested": total,
              "audit_events_retained": retained, "audit_event_ids_unique": len(set(event_ids)),
              "audit_worker_failures": len(errors), "audit_elapsed_seconds": round(elapsed, 3),
              "audit_events_per_second": round(total / max(elapsed, 0.001), 2),
              "rate_limit_calls": rate_calls, "rate_limit_allowed": allowed,
              "rate_limit_throttled": len(retries) - allowed, "security_telemetry_rows_created": telemetry_count,
              "synthetic_rate_limit_rows_remaining": 0 if cleanup_ok else None,
              "cleanup_exception_type": cleanup_exception,
              "audit_chain_before": before, "audit_chain_after": final_chain,
              "prerequisites": prerequisites, "target": {"database": target_database, "application_role": "xaciona_app"},
              "sqlite_source_modified": False, "production_cutover_authorized": False,
              "redis": {"used_for_durable_state": False, "required": False, "authoritative": False}}
    write_json(report_path, report)
    return report


def verify_restored_database(*, target_database: str, staging_data_dir: Path) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_migrator" or settings.postgres_database != target_database:
        raise PG78Error("Backup restore verification must connect as xaciona_migrator to the restore database.")
    from app import audit
    from cryptography.fernet import Fernet
    import hashlib, hmac
    backend = PostgreSQLBackend(settings)
    try:
        with backend.transaction() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL ROLE xaciona_owner")
            identity = target_identity(conn, target_database, read_only=True)
            state = conn.execute("SELECT value FROM xaciona.security_state WHERE key='audit_key_check'").fetchone()
            rl = conn.execute("SELECT value FROM xaciona.server_settings WHERE key='rate_limit_key_check'").fetchone()
            if not state or not rl:
                raise PG78Error("Restored backup is missing cryptographic database markers.")
            audit_key = safe_bytes(Path(staging_data_dir) / "audit.key", "restored-audit verification key")
            rate_key = safe_bytes(Path(staging_data_dir) / "rate_limit.key", "restored-rate-limit verification key")
            totp_key = safe_bytes(Path(staging_data_dir) / "totp.key", "restored-TOTP verification key")
            if len(audit_key) != 32 or len(rate_key) != 32:
                raise PG78Error("Restored audit or rate-limit key has an invalid format.")
            if not hmac.compare_digest(str(state[0]), hmac.new(audit_key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()):
                raise PG78Error("Restored audit marker does not match the staged audit key.")
            if not hmac.compare_digest(str(rl[0]), hmac.new(rate_key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest()):
                raise PG78Error("Restored rate-limit marker does not match the staged rate-limit key.")
            old = audit.AUDIT_KEY_PATH
            try:
                audit.AUDIT_KEY_PATH = Path(staging_data_dir) / "audit.key"
                chain = audit.verify_chain(conn)
            finally:
                audit.AUDIT_KEY_PATH = old
            if chain.get("status") != "verified":
                raise PG78Error("Restored backup audit chain failed verification.")
            from cryptography.fernet import InvalidToken
            fernet = Fernet(totp_key)
            encrypted = conn.execute(
                "SELECT totp_secret_enc,totp_pending_secret_enc FROM xaciona.users "
                "WHERE totp_secret_enc IS NOT NULL OR totp_pending_secret_enc IS NOT NULL"
            ).fetchall()
            decrypted = 0
            for row in encrypted:
                for value in row:
                    if value is None:
                        continue
                    try:
                        fernet.decrypt(bytes(value))
                    except InvalidToken as exc:
                        raise PG78Error("Restored PostgreSQL backup contains an undecryptable TOTP ciphertext.") from exc
                    decrypted += 1
            counts = {}
            for table in ("rate_limit_buckets", "security_events", "totp_recovery_codes", "security_audit_events", "security_audit_checkpoints", "security_audit_chain_state", "security_audit_alerts"):
                counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM xaciona.{table}").fetchone()[0])
            versions = [str(row[0]) for row in conn.execute("SELECT version FROM xaciona.xaciona_schema_migrations ORDER BY version")]
            if "0003" not in versions:
                raise PG78Error("Restored backup does not contain the accepted PG-7.6 schema migration 0003.")
        return {"status": "passed", "target": identity, "audit_chain": chain, "totp_ciphertexts_decrypted": decrypted,
                "key_markers_verified": True, "row_counts": counts, "schema_versions": versions}
    finally:
        backend.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="XACIONA PG-7.8 concurrency acceptance or restored-database verifier")
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--mode", choices=("concurrency", "verify-restore"), default="concurrency")
    parser.add_argument("--staging-data-directory", required=True, type=Path)
    parser.add_argument("--pg76-verify-report", type=Path)
    parser.add_argument("--pg77-runtime-report", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--events-per-worker", type=int, default=10)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "concurrency":
            if not args.pg76_verify_report or not args.pg77_runtime_report:
                raise PG78Error("Concurrency mode requires PG-7.6 and PG-7.7 reports.")
            result = run_pg78_concurrency(target_database=args.target_database,
                                          pg76_verify_report=args.pg76_verify_report,
                                          pg77_runtime_report=args.pg77_runtime_report,
                                          report_path=args.report, workers=args.workers,
                                          events_per_worker=args.events_per_worker)
        else:
            result = {"report_version": 1, "phase": PHASE, "mode": "verify_restore", "generated_at": utc_now(),
                      **verify_restored_database(target_database=args.target_database, staging_data_dir=args.staging_data_directory),
                      "sqlite_source_modified": False, "production_cutover_authorized": False}
            write_json(args.report, result)
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if result.get("status") == "passed" else 2
    except Exception as exc:
        result = {"report_version": 1, "phase": PHASE, "mode": args.mode, "generated_at": utc_now(),
                  "status": "blocked", "issues": [{"code": "pg78_blocked", "severity": "error", "message": str(exc)}],
                  "sqlite_source_modified": False, "production_cutover_authorized": False}
        try:
            write_json(args.report, result)
            print(json.dumps(result, indent=2))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(result))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
