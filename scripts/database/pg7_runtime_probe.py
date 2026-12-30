"""Run PG-7 runtime checks in a process configured with the restricted app role."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main() -> int:
    phase, output_arg, database, data_arg = sys.argv[1:]
    output, data = Path(output_arg).resolve(), Path(data_arg).resolve()
    if (not output.is_relative_to(ROOT / "artifacts") or data != output / "target-data"
            or os.environ.get("XACIONA_DB_USER") != "xaciona_app"
            or not os.environ.get("XACIONA_PG7_DISPOSABLE_PORT")):
        return 2
    try:
        if phase == "continuity":
            from app import main as core
            from app import audit, rate_limit, security_factors
            from app.db import db
            from tools.database_migration.pg7_bulk_common import write_json
            rate_limit.initialize_key()
            with db() as conn:
                digest = rate_limit.fingerprint("fixture_failure", "synthetic-three")
                bucket = conn.execute("SELECT updated_at,blocked_until FROM rate_limit_buckets "
                                      "WHERE scope=? AND key_hash=?", ("fixture_failure", digest)).fetchone()
                remaining = (rate_limit.failure_block_remaining("fixture_failure", "synthetic-three",
                             timestamp=int(bucket["updated_at"])) if bucket else 0)
                user = conn.execute("SELECT totp_secret_enc,totp_pending_secret_enc FROM users WHERE id=2").fetchone()
                pending = conn.execute("SELECT totp_pending_secret_enc FROM users WHERE id=3").fetchone()
                cipher = security_factors._totp_fernet()
                secret = cipher.decrypt(bytes(user["totp_secret_enc"])).decode("ascii")
                cipher.decrypt(bytes(pending["totp_pending_secret_enc"]))
                counter = int(__import__("time").time()) // 30
                code = security_factors._totp_code(secret, counter)
                valid = security_factors._verify_totp(secret, code, timestamp=counter * 30) is not None
                chain = audit.verify_chain(conn)
            checks = {"migrated_rate_bucket_used": remaining > 0, "active_totp_verified": valid,
                      "pending_totp_decrypted": True, "audit_chain_verified": chain.get("status") == "verified"}
            report = {"status": "passed" if all(checks.values()) else "failed", "checks": checks}
            write_json(output / "continuity.json", report)
        elif phase == "pg77":
            from tools.database_migration.pg7_runtime_acceptance import run_pg77
            report = run_pg77(target_database=database, staging_data_dir=data,
                pg75_verify_report=output / "pg75-verify_only.json",
                pg76_verify_report=output / "pg76-verify_only.json", report_path=output / "pg77.json")
        elif phase == "pg78":
            from tools.database_migration.pg7_integrity import run_pg78_concurrency
            report = run_pg78_concurrency(target_database=database,
                pg76_verify_report=output / "pg76-verify_only.json",
                pg77_runtime_report=output / "pg77.json", report_path=output / "pg78.json",
                workers=4, events_per_worker=4)
        else:
            return 2
        return 0 if report.get("status") == "passed" else 1
    except Exception as exc:
        from tools.database_migration.pg7_bulk_common import write_json
        write_json(output / (phase + ".error.json"), {"error_type": type(exc).__name__})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
