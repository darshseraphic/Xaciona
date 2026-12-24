"""Read-only live acceptance for PG-8.3 PostgreSQL connection lifecycle.

This utility uses the application's existing xaciona_app identity and pool.
It exercises successful transaction commit, application-exception rollback,
direct lease cleanup, connection reuse, health checking, and pool shutdown.
All SQL is read-only and no migration, DDL, DML, SQLite, or key-file operation
is performed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database.backends.postgresql import PostgreSQLBackend  # noqa: E402
from app.database.config import load_database_settings  # noqa: E402

_ALLOWED_DATABASE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})


class _ExpectedRollback(Exception):
    """Internal signal used to prove rollback without making a write."""


def _numeric_pool_stats(pool: Any) -> dict[str, int | float]:
    get_stats = getattr(pool, "get_stats", None)
    if not callable(get_stats):
        return {}
    raw = get_stats()
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): value
        for key, value in raw.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }


def _read_only_probe(connection: Any) -> dict[str, Any]:
    connection.execute("SET TRANSACTION READ ONLY")
    mode = connection.execute("SHOW transaction_read_only").fetchone()
    if mode is None or str(mode[0]).strip().lower() not in {"on", "true", "1"}:
        raise RuntimeError("PostgreSQL did not confirm a read-only transaction.")
    identity = connection.execute(
        "SELECT current_database(), current_user, current_schema()"
    ).fetchone()
    probe = connection.execute("SELECT 1").fetchone()
    if identity is None or probe is None or int(probe[0]) != 1:
        raise RuntimeError("The read-only lifecycle probe returned an unexpected result.")
    return {
        "database": str(identity[0]),
        "role": str(identity[1]),
        "schema": str(identity[2]),
        "transaction_read_only": True,
        "select_one_passed": True,
    }


def _safe_error(exc: BaseException) -> dict[str, str]:
    message = str(exc).replace("\r", " ").replace("\n", " ")
    message = re.sub(r"(?i)(password\s*=\s*)[^\s,;]+", r"\1[REDACTED]", message)
    message = re.sub(r"(?i)(token|secret|credential)\s*[=:]\s*[^\s,;]+", r"\1=[REDACTED]", message)
    return {"type": type(exc).__name__, "message": message[:300]}


def run_acceptance(*, report_path: Path) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql":
        raise RuntimeError("PG-8.3 requires the PostgreSQL backend setting.")
    if settings.postgres_host.lower() not in _ALLOWED_HOSTS:
        raise RuntimeError("PG-8.3 is restricted to local staging PostgreSQL.")
    if not _ALLOWED_DATABASE.fullmatch(settings.postgres_database):
        raise RuntimeError("PG-8.3 is restricted to a dedicated xaciona_pg*_test database.")
    if settings.postgres_user != "xaciona_app":
        raise RuntimeError("PG-8.3 must use the restricted xaciona_app runtime role.")

    backend = PostgreSQLBackend(settings)
    pool = None
    report: dict[str, Any] = {
        "phase": "PG-8.3",
        "mode": "read_only_connection_lifecycle_acceptance",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": {
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "database": settings.postgres_database,
            "role": settings.postgres_user,
        },
        "checks": {
            "successful_read_only_transaction_commit": False,
            "application_exception_rollback": False,
            "direct_lease_rollback_and_release": False,
            "connection_reuse_after_release": False,
            "backend_health_check": False,
            "pool_shutdown": False,
        },
        "pool_stats_before_shutdown": {},
        "safety": {
            "transactions_confirmed_read_only": False,
            "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False,
            "sqlite_source_modified": False,
            "key_files_modified": False,
            "production_cutover_authorized": False,
        },
        "status": "failed",
        "error": None,
    }

    try:
        # A read-only transaction that exits normally proves commit handling.
        with backend.transaction() as connection:
            report["commit_probe"] = _read_only_probe(connection)
        report["checks"]["successful_read_only_transaction_commit"] = True

        # Force a Python-side exception after a SELECT so transaction() must
        # roll back and release the lease; no application write is attempted.
        try:
            with backend.transaction() as connection:
                report["rollback_probe"] = _read_only_probe(connection)
                raise _ExpectedRollback("expected PG-8.3 rollback probe")
        except _ExpectedRollback as expected:
            cleanup_notes = getattr(expected, "__notes__", ())
            if any("rollback also failed" in note.lower() or "connection release also failed" in note.lower() for note in cleanup_notes):
                raise RuntimeError("The forced rollback probe did not complete cleanly.") from expected
            report["checks"]["application_exception_rollback"] = True

        # Exercise the lower-level getconn/putconn adapter contract too.
        lease = backend.connect()
        try:
            report["direct_lease_probe"] = _read_only_probe(lease)
            lease.rollback()
            report["checks"]["direct_lease_rollback_and_release"] = True
        finally:
            lease.close()

        # Repeat a short transaction to demonstrate that returned connections
        # remain available after both commit and rollback paths.
        with backend.transaction() as connection:
            report["reuse_probe"] = _read_only_probe(connection)
        report["checks"]["connection_reuse_after_release"] = True
        report["safety"]["transactions_confirmed_read_only"] = True

        report["checks"]["backend_health_check"] = bool(backend.health_check())
        if not report["checks"]["backend_health_check"]:
            raise RuntimeError("PostgreSQL backend health check failed after lifecycle probes.")

        pool = backend._pool
        if pool is None:
            raise RuntimeError("The PostgreSQL connection pool was not initialized.")
        report["pool_stats_before_shutdown"] = _numeric_pool_stats(pool)
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = _safe_error(exc)
    finally:
        try:
            backend.close()
            pool_closed = bool(getattr(pool, "closed", False)) if pool is not None else True
            pool_reference_cleared = backend._pool is None
            report["checks"]["pool_shutdown"] = pool_closed and pool_reference_cleared
            report["pool_shutdown"] = {
                "closed": pool_closed,
                "backend_reference_cleared": pool_reference_cleared,
            }
            if not report["checks"]["pool_shutdown"] and report["error"] is None:
                report["status"] = "failed"
                report["error"] = {
                    "type": "PoolShutdownError",
                    "message": "PG-8.3 could not confirm clean pool shutdown.",
                }
        except Exception as exc:
            report["status"] = "failed"
            report["checks"]["pool_shutdown"] = False
            report["error"] = _safe_error(exc)

    report_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = report_path.with_suffix(report_path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary_path.replace(report_path)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-path", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = run_acceptance(report_path=args.report_path)
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error": _safe_error(exc)}, indent=2))
        return 2

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
