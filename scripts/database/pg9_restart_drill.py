"""Interactive, operator-controlled PG-9.3 PostgreSQL restart recovery drill.

The program never restarts the PostgreSQL service. It keeps a Psycopg pool
alive while the operator restarts the local staging service, then verifies
that the pool recovers and read-only queries work again.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class RestartDrillError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _snapshot(backend: Any) -> tuple[str, dict[str, int]]:
    with backend.transaction() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        if str(connection.execute("SHOW transaction_read_only").fetchone()[0]).lower() != "on":
            raise RestartDrillError("Restart drill database snapshot is not read-only.")
        started = connection.execute("SELECT pg_postmaster_start_time()::text").fetchone()[0]
        names = connection.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='xaciona' AND table_type='BASE TABLE' ORDER BY table_name"
        ).fetchall()
        counts: dict[str, int] = {}
        for row in names:
            name = str(row[0])
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", name):
                raise RestartDrillError("Unexpected table identifier in xaciona schema.")
            counts[name] = int(connection.execute(f'SELECT COUNT(*) FROM xaciona."{name}"').fetchone()[0])
        return str(started), counts


def run_drill(*, timeout_seconds: int, report_path: Path, input_fn=input) -> dict[str, Any]:
    from app.db import get_database_backend
    from app.database.config import load_database_settings

    settings = load_database_settings()
    if settings.backend != "postgresql" or settings.postgres_user != "xaciona_app":
        raise RestartDrillError("PG-9.3 restart drill must use the xaciona_app runtime role.")
    if not re.fullmatch(r"xaciona_pg42_[a-z0-9_]+", settings.postgres_database):
        raise RestartDrillError("PG-9.3 restart drill is restricted to a local xaciona_pg42_* staging database.")
    # Use the same application-facing backend manager/factory as XACIONA,
    # rather than constructing a separate low-level pool implementation.
    backend = get_database_backend()
    result: dict[str, Any] = {
        "report_version": 1,
        "phase": "PG-9.3",
        "mode": "controlled_restart_recovery_drill",
        "generated_at": _now(),
        "status": "blocked",
        "target": {
            "database": settings.postgres_database,
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "role": settings.postgres_user,
            "classification": "local_staging_only",
        },
        "checks": {
            "postgresql_accepted_after_restart": False,
            "application_pool_reconnected_after_restart": False,
            "read_query_succeeded_after_restart": False,
            "no_unexpected_application_row_writes": False,
        },
        "safety": {
            "service_restart_performed_by_tool": False,
            "database_writes_performed_by_tool": False,
            "production_cutover_authorized": False,
        },
    }
    try:
        if not backend.health_check():
            raise RestartDrillError("The staging database was not healthy before the restart drill.")
        before_start, before_counts = _snapshot(backend)
        result["before"] = {"postgres_postmaster_start_time": before_start, "table_row_counts": before_counts}
        print("\nPG-9.3 restart drill is ready.")
        print(f"Target: {settings.postgres_database} on {settings.postgres_host}:{settings.postgres_port}")
        print("The pool is initialized and remains alive in this process.")
        print("Restart ONLY the local PostgreSQL staging service using Windows Services.")
        print("Do not restart a production database. Do not close this PowerShell window.")
        input_fn("After PostgreSQL has restarted and is accepting connections, press Enter here: ")

        deadline = time.monotonic() + timeout_seconds
        last_error: str | None = None
        after_start: str | None = None
        after_counts: dict[str, int] | None = None
        while time.monotonic() < deadline:
            try:
                if backend.check_pool_connections():
                    after_start, after_counts = _snapshot(backend)
                    if after_start != before_start:
                        break
                    last_error = "PostgreSQL postmaster start time has not changed; a restart is not yet confirmed."
            except Exception as exc:  # sanitized to exception class only
                last_error = type(exc).__name__
            time.sleep(2)

        restarted = bool(after_start and after_start != before_start and after_counts is not None)
        query_ok = restarted
        counts_unchanged = bool(restarted and before_counts == after_counts)
        result["after"] = {
            "postgres_postmaster_start_time": after_start,
            "table_row_counts": after_counts,
        }
        result["checks"] = {
            "postgresql_accepted_after_restart": restarted,
            "application_pool_reconnected_after_restart": restarted,
            "read_query_succeeded_after_restart": query_ok,
            "no_unexpected_application_row_writes": counts_unchanged,
        }
        result["comparison"] = {
            "table_count_snapshot_unchanged": counts_unchanged,
            "note": "Read-only row counts were compared before and after. No database write was issued by this drill; unrelated external writers must be quiesced during the exercise.",
        }
        if not restarted:
            result["failure_type"] = "RestartNotConfirmedOrPoolDidNotRecover"
            if last_error:
                result["last_observation"] = last_error
        result["status"] = "passed" if all(result["checks"].values()) else "blocked"
    finally:
        backend.close()

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Operator-controlled PostgreSQL pool recovery after local staging restart")
    parser.add_argument("--timeout-seconds", type=int, default=180)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    if not 30 <= args.timeout_seconds <= 900:
        parser.error("--timeout-seconds must be between 30 and 900")
    try:
        result = run_drill(timeout_seconds=args.timeout_seconds, report_path=args.report)
        print(json.dumps(result, indent=2, sort_keys=True))
        print(f"Report: {args.report}")
        return 0 if result["status"] == "passed" else 2
    except Exception as exc:
        result = {
            "report_version": 1,
            "phase": "PG-9.3",
            "mode": "controlled_restart_recovery_drill",
            "generated_at": _now(),
            "status": "blocked",
            "error_type": type(exc).__name__,
            "message": "Restart recovery drill did not complete; inspect the operator console for the safe recovery step.",
            "production_cutover_authorized": False,
        }
        try:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(json.dumps(result, indent=2, sort_keys=True))
            print(f"Report: {args.report}")
        except Exception:
            print(json.dumps(result))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
