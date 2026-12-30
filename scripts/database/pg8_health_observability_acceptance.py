"""Read-only live acceptance for PG-8.4 health/recovery and PG-8.5 observability.

This runner validates the existing local staging PostgreSQL pool. It never
stops/restarts PostgreSQL, writes application rows, changes schema, runs
migrations, accesses SQLite, or reads/modifies key files.
"""
from __future__ import annotations

import argparse
import json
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
_REQUIRED_POOL_STATS = frozenset({"pool_size", "pool_available"})


def _safe_error(exc: BaseException) -> dict[str, str]:
    # Deliberately omit exception text: driver errors may include connection
    # details. The report only needs an error class for triage.
    return {
        "type": type(exc).__name__,
        "message": "See the local console output; sensitive driver error text is omitted.",
    }


def _read_only_probe(connection: Any) -> bool:
    connection.execute("SET TRANSACTION READ ONLY")
    mode = connection.execute("SHOW transaction_read_only").fetchone()
    if mode is None or str(mode[0]).strip().lower() not in {"on", "true", "1"}:
        raise RuntimeError("PostgreSQL did not confirm a read-only transaction.")
    row = connection.execute("SELECT 1").fetchone()
    if row is None or int(row[0]) != 1:
        raise RuntimeError("The PostgreSQL read-only probe returned an unexpected result.")
    return True


def _contains_forbidden_key(value: Any) -> bool:
    forbidden = {"password", "secret", "token", "sql", "parameters", "bind_values", "session_id"}
    if isinstance(value, dict):
        return any(
            str(key).lower() in forbidden or _contains_forbidden_key(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_forbidden_key(item) for item in value)
    return False


def run_acceptance(*, report_path: Path) -> dict[str, Any]:
    settings = load_database_settings()
    if settings.backend != "postgresql":
        raise RuntimeError("PG-8.4/8.5 requires the PostgreSQL backend setting.")
    if settings.postgres_host.lower() not in _ALLOWED_HOSTS:
        raise RuntimeError("PG-8.4/8.5 is restricted to local staging PostgreSQL.")
    if not _ALLOWED_DATABASE.fullmatch(settings.postgres_database):
        raise RuntimeError("PG-8.4/8.5 is restricted to a dedicated xaciona_pg*_test database.")
    if settings.postgres_user != "xaciona_app":
        raise RuntimeError("PG-8.4/8.5 must use the restricted xaciona_app runtime role.")

    backend = PostgreSQLBackend(settings)
    pool = None
    report: dict[str, Any] = {
        "phases": ["PG-8.4", "PG-8.5"],
        "mode": "read_only_health_recovery_and_observability_acceptance",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": {
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "database": settings.postgres_database,
            "role": settings.postgres_user,
        },
        "checks": {
            "pool_recycling_configuration": False,
            "pool_connection_quality_check": False,
            "backend_health_check": False,
            "background_reconnection_configuration": False,
            "read_only_transaction_probe": False,
            "pool_statistics_available": False,
            "application_metrics_available": False,
            "diagnostics_sanitized": False,
            "pool_shutdown": False,
        },
        "pool_diagnostics": {},
        "restart_recovery_simulation_performed": False,
        "restart_recovery_simulation_note": (
            "A PostgreSQL service restart was not performed; it requires a separately "
            "scheduled controlled interruption. Runtime pool checks and automatic "
            "reconnection configuration were verified without interrupting staging."
        ),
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
        # This performs Psycopg's idle-connection check and then a live SELECT 1
        # through the configured checkout health-check path.
        report["checks"]["pool_connection_quality_check"] = bool(backend.check_pool_connections())
        if not report["checks"]["pool_connection_quality_check"]:
            raise RuntimeError("Psycopg pool connection quality check did not pass.")
        report["checks"]["backend_health_check"] = bool(backend.health_check())
        if not report["checks"]["backend_health_check"]:
            raise RuntimeError("The PostgreSQL backend health check did not pass.")

        with backend.transaction() as connection:
            report["checks"]["read_only_transaction_probe"] = _read_only_probe(connection)
        report["safety"]["transactions_confirmed_read_only"] = True

        diagnostics = backend.pool_diagnostics()
        report["pool_diagnostics"] = diagnostics
        configuration = diagnostics.get("configuration", {})
        stats = diagnostics.get("pool_stats", {})
        report["checks"]["pool_recycling_configuration"] = bool(
            configuration.get("maximum_connection_lifetime_seconds") == settings.postgres_pool_max_lifetime
            and configuration.get("maximum_idle_seconds") == settings.postgres_pool_max_idle
            and settings.postgres_pool_max_lifetime >= settings.postgres_pool_max_idle
        )
        report["checks"]["background_reconnection_configuration"] = bool(
            configuration.get("background_reconnection_enabled") is True
            and configuration.get("reconnect_timeout_seconds") == settings.postgres_pool_reconnect_timeout
            and configuration.get("checkout_connection_check_enabled") is True
        )
        report["checks"]["pool_statistics_available"] = bool(
            diagnostics.get("pool_initialized") is True
            and diagnostics.get("pool_open") is True
            and diagnostics.get("pool_stats_available") is True
            and _REQUIRED_POOL_STATS.issubset(stats)
        )
        application_metrics = diagnostics.get("application_metrics", {})
        report["checks"]["application_metrics_available"] = bool(
            {"checkouts", "queries", "transactions", "health_checks"}.issubset(application_metrics)
        )
        report["checks"]["diagnostics_sanitized"] = not _contains_forbidden_key(diagnostics)

        failed = [
            name for name, passed in report["checks"].items()
            if name != "pool_shutdown" and not passed
        ]
        if failed:
            raise RuntimeError("One or more PG-8.4/8.5 acceptance checks failed: " + ", ".join(failed))
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = _safe_error(exc)
    finally:
        try:
            pool = backend._pool
            backend.close()
            pool_closed = bool(getattr(pool, "closed", False)) if pool is not None else True
            reference_cleared = backend._pool is None
            report["checks"]["pool_shutdown"] = pool_closed and reference_cleared
            report["pool_shutdown"] = {
                "closed": pool_closed,
                "backend_reference_cleared": reference_cleared,
            }
            if not report["checks"]["pool_shutdown"] and report["error"] is None:
                report["status"] = "failed"
                report["error"] = {
                    "type": "PoolShutdownError",
                    "message": "PG-8.4/8.5 could not confirm clean pool shutdown.",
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
