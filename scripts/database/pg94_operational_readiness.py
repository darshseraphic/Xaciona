"""Read-only PG-9.4.1 PostgreSQL operational-readiness inventory.

This first PG-9.4 utility inventories local staging health, role separation,
TLS state, connection budgets, activity/lock/deadlock counters, storage
capacity and PG-9.3 recovery evidence. It never executes DML/DDL, changes
configuration, rotates credentials, restarts services, or accesses SQLite.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import stat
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
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class PG94Error(RuntimeError):
    """A safe-to-report operational inventory error."""


def validate_target(settings: Any, application_processes: int) -> None:
    if settings.backend != "postgresql":
        raise PG94Error("PG-9.4 requires the PostgreSQL backend.")
    if str(settings.postgres_host).lower() not in _ALLOWED_HOSTS:
        raise PG94Error("PG-9.4 inventory is restricted to loopback staging PostgreSQL.")
    if not _ALLOWED_DATABASE.fullmatch(str(settings.postgres_database)):
        raise PG94Error("PG-9.4 inventory requires a dedicated xaciona_pg*_test database.")
    if settings.postgres_user != "xaciona_app":
        raise PG94Error("PG-9.4 runtime inventory must use xaciona_app.")
    if isinstance(application_processes, bool) or not isinstance(application_processes, int) or application_processes < 1:
        raise PG94Error("application_processes must be a positive integer.")


def calculate_connection_budget(
    *,
    max_connections: int,
    superuser_reserved: int,
    reserved: int,
    cluster_connections: int,
    app_connections: int,
    pool_max_size: int,
    application_processes: int,
) -> dict[str, int | bool]:
    values = (max_connections, superuser_reserved, reserved, cluster_connections,
              app_connections, pool_max_size, application_processes)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values):
        raise ValueError("Connection-budget inputs must be non-negative integers.")
    if application_processes < 1 or pool_max_size < 1 or max_connections < 1:
        raise ValueError("Pool size, process count, and max_connections must be positive.")
    non_app_connections = max(0, cluster_connections - app_connections)
    application_pool_budget = pool_max_size * application_processes
    usable_server_slots = max(0, max_connections - superuser_reserved - reserved)
    projected_connections = non_app_connections + application_pool_budget
    headroom = usable_server_slots - projected_connections
    return {
        "server_max_connections": max_connections,
        "superuser_reserved_connections": superuser_reserved,
        "reserved_connections": reserved,
        "observed_cluster_connections": cluster_connections,
        "observed_xaciona_app_connections": app_connections,
        "observed_non_app_connections": non_app_connections,
        "configured_pool_max_per_process": pool_max_size,
        "application_processes_assumed": application_processes,
        "theoretical_application_pool_budget": application_pool_budget,
        "projected_connections_including_non_app": projected_connections,
        "headroom_after_reserved_slots_and_pool_budget": headroom,
        "budget_fits_server_limit": headroom >= 0,
    }


def evaluate_role_security(row: Any | None) -> dict[str, Any]:
    if row is None:
        return {"passed": False, "reason": "required_database_roles_or_schema_not_found"}
    # Query order is deliberately fixed by _role_security_query below.
    app_can_login = bool(row[0])
    app_superuser, app_createdb, app_createrole = bool(row[1]), bool(row[2]), bool(row[3])
    app_replication, app_bypassrls, app_inherit = bool(row[4]), bool(row[5]), bool(row[6])
    app_memberships = int(row[7])
    owner_can_login, migrator_can_login = bool(row[8]), bool(row[9])
    app_is_owner_member, app_is_migrator_member = bool(row[10]), bool(row[11])
    schema_owned_by_owner = bool(row[12])
    non_owner_object_count = int(row[13])
    passed = all((
        app_can_login,
        not app_superuser,
        not app_createdb,
        not app_createrole,
        not app_replication,
        not app_bypassrls,
        not app_inherit,
        app_memberships == 0,
        not owner_can_login,
        migrator_can_login,
        not app_is_owner_member,
        not app_is_migrator_member,
        schema_owned_by_owner,
        non_owner_object_count == 0,
    ))
    return {
        "passed": passed,
        "xaciona_app_can_login": app_can_login,
        "xaciona_app_superuser": app_superuser,
        "xaciona_app_createdb": app_createdb,
        "xaciona_app_createrole": app_createrole,
        "xaciona_app_replication": app_replication,
        "xaciona_app_bypassrls": app_bypassrls,
        "xaciona_app_inherit": app_inherit,
        "xaciona_app_direct_role_memberships": app_memberships,
        "xaciona_owner_can_login": owner_can_login,
        "xaciona_migrator_can_login": migrator_can_login,
        "xaciona_app_is_member_of_owner": app_is_owner_member,
        "xaciona_app_is_member_of_migrator": app_is_migrator_member,
        "xaciona_schema_owned_by_xaciona_owner": schema_owned_by_owner,
        "xaciona_schema_objects_not_owned_by_owner": non_owner_object_count,
    }


def _role_security_query() -> str:
    return """
        SELECT
            app.rolcanlogin,
            app.rolsuper,
            app.rolcreatedb,
            app.rolcreaterole,
            app.rolreplication,
            app.rolbypassrls,
            app.rolinherit,
            (SELECT count(*) FROM pg_catalog.pg_auth_members m WHERE m.member = app.oid),
            owner_role.rolcanlogin,
            migrator_role.rolcanlogin,
            pg_catalog.pg_has_role('xaciona_app', 'xaciona_owner', 'MEMBER'),
            pg_catalog.pg_has_role('xaciona_app', 'xaciona_migrator', 'MEMBER'),
            (n.nspowner = owner_role.oid),
            (SELECT count(*)
               FROM pg_catalog.pg_class c
               JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace
              WHERE ns.nspname = 'xaciona'
                AND c.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
                AND c.relowner <> owner_role.oid)
        FROM pg_catalog.pg_roles app
        CROSS JOIN pg_catalog.pg_roles owner_role
        CROSS JOIN pg_catalog.pg_roles migrator_role
        JOIN pg_catalog.pg_namespace n ON n.nspname = 'xaciona'
        WHERE app.rolname = 'xaciona_app'
          AND owner_role.rolname = 'xaciona_owner'
          AND migrator_role.rolname = 'xaciona_migrator'
    """


def _read_only_confirm(connection: Any) -> None:
    connection.execute("SET TRANSACTION READ ONLY")
    row = connection.execute("SHOW transaction_read_only").fetchone()
    if row is None or str(row[0]).strip().lower() not in {"on", "true", "1"}:
        raise PG94Error("PostgreSQL did not confirm a read-only transaction.")


def _contains_reparse_or_symlink(raw_path: Path) -> bool:
    """Reject a symlink/junction at the requested path or any existing ancestor."""
    candidate = raw_path.absolute()
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    for item in (candidate, *candidate.parents):
        try:
            metadata = item.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if stat.S_ISLNK(metadata.st_mode):
            return True
        if int(getattr(metadata, "st_file_attributes", 0)) & int(reparse_flag):
            return True
    return False


def _disk_snapshot(label: str, raw_path: str | Path | None) -> dict[str, Any]:
    if raw_path is None or not str(raw_path).strip():
        return {"label": label, "available": False, "reason": "path_not_supplied"}
    path = Path(raw_path).expanduser()
    if _contains_reparse_or_symlink(path):
        return {"label": label, "available": False, "reason": "reparse_or_symlink_path_rejected"}
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists() or not probe.is_dir():
        return {"label": label, "available": False, "reason": "no_existing_directory_ancestor"}
    usage = shutil.disk_usage(probe)
    total = int(usage.total)
    free = int(usage.free)
    return {
        "label": label,
        "available": True,
        "total_bytes": total,
        "used_bytes": int(usage.used),
        "free_bytes": free,
        "free_percent": round((free / total * 100.0), 2) if total else None,
        "measurement_path_exactly_reported": False,
    }


def _read_pg93_evidence(path: Path | None, source_database: str) -> dict[str, Any]:
    if path is None:
        return {"available": False, "passed": False, "reason": "report_not_supplied"}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"available": True, "passed": False, "reason": "report_unreadable_or_invalid"}
    if not isinstance(data, dict):
        return {"available": True, "passed": False, "reason": "report_shape_invalid"}

    safety = data.get("safety")
    cleanup = data.get("cleanup")
    restart = data.get("controlled_restart_recovery_drill")
    database_restore = data.get("database_restore")
    durable_data = data.get("durable_data_copy")
    file_refs = data.get("file_payload_references")
    restart_path: Path | None = None
    restart_data: dict[str, Any] | None = None
    restart_reason = "restart_report_missing_or_unreadable"
    if isinstance(restart, dict) and isinstance(restart.get("report"), str):
        restart_path = Path(restart["report"])
        try:
            candidate = json.loads(restart_path.read_text(encoding="utf-8-sig"))
            if isinstance(candidate, dict):
                restart_data = candidate
                restart_reason = "restart_report_not_accepted"
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass

    restart_passed = bool(
        isinstance(restart, dict)
        and restart.get("status") == "passed"
        and isinstance(restart_data, dict)
        and restart_data.get("phase") == "PG-9.3"
        and restart_data.get("mode") == "controlled_restart_recovery_drill"
        and restart_data.get("status") == "passed"
        and isinstance(restart_data.get("target"), dict)
        and restart_data["target"].get("database") == source_database
        and isinstance(restart_data.get("checks"), dict)
        and all(restart_data["checks"].get(key) is True for key in (
            "application_pool_reconnected_after_restart",
            "postgresql_accepted_after_restart",
            "read_query_succeeded_after_restart",
            "no_unexpected_application_row_writes",
        ))
        and isinstance(restart_data.get("comparison"), dict)
        and restart_data["comparison"].get("table_count_snapshot_unchanged") is True
        and isinstance(restart_data.get("safety"), dict)
        and restart_data["safety"].get("database_writes_performed_by_tool") is False
        and restart_data["safety"].get("service_restart_performed_by_tool") is False
        and restart_data["safety"].get("production_cutover_authorized") is False
    )
    restore_passed = bool(
        isinstance(database_restore, dict)
        and database_restore.get("status") == "passed"
        and database_restore.get("audit_chain_status") == "verified"
        and isinstance(durable_data, dict)
        and durable_data.get("matches") is True
        and isinstance(file_refs, dict)
        and file_refs.get("status") == "passed"
        and file_refs.get("exclusion_identity_independently_verified") is True
        and file_refs.get("unclassified_missing_payload_count") == 0
    )
    safety_passed = bool(
        isinstance(safety, dict)
        and safety.get("source_database_modified") is False
        and safety.get("source_files_modified") is False
        and safety.get("source_key_files_modified") is False
        and safety.get("sqlite_source_modified") is False
        and safety.get("production_cutover_authorized") is False
    )
    cleanup_passed = bool(
        isinstance(cleanup, dict)
        and cleanup.get("restore_database_removed") is True
        and cleanup.get("temporary_backup_and_key_bundle_removed") is True
    )
    report_passed = bool(
        data.get("phase") == "PG-9.3"
        and data.get("status") == "passed"
        and data.get("source_database") == source_database
        and safety_passed and cleanup_passed and restore_passed and restart_passed
    )
    return {
        "available": True,
        "passed": report_passed,
        "phase": data.get("phase"),
        "source_database_matches": data.get("source_database") == source_database,
        "restore_integrity_passed": restore_passed,
        "source_safety_passed": safety_passed,
        "restart_attestation_passed": restart_passed,
        "restart_report_file_name": restart_path.name if restart_path else None,
        "cleanup_verified": cleanup_passed,
        "report_file_name": path.name,
        "reason": None if report_passed else restart_reason if not restart_passed else "pg93_restore_safety_or_cleanup_evidence_incomplete",
    }


def _collect_database_snapshot(connection: Any, settings: Any) -> dict[str, Any]:
    server = connection.execute(
        "SELECT current_database(), current_user, current_setting('server_version'), "
        "current_setting('server_version_num')::integer, "
        "current_setting('max_connections')::integer, "
        "current_setting('superuser_reserved_connections')::integer, "
        "COALESCE(NULLIF(current_setting('reserved_connections', true), '')::integer, 0), "
        "current_setting('ssl'), pg_catalog.pg_is_in_recovery()"
    ).fetchone()
    if server is None:
        raise PG94Error("PostgreSQL server identity probe returned no result.")

    tls = connection.execute(
        "SELECT ssl, version, cipher FROM pg_catalog.pg_stat_ssl WHERE pid = pg_catalog.pg_backend_pid()"
    ).fetchone()
    activity = connection.execute(
        "SELECT count(*), "
        "count(*) FILTER (WHERE datname = current_database()), "
        "count(*) FILTER (WHERE usename = current_user), "
        "count(*) FILTER (WHERE state = 'active'), "
        "count(*) FILTER (WHERE state = 'idle'), "
        "count(*) FILTER (WHERE state = 'idle in transaction'), "
        "COALESCE(max(extract(epoch FROM clock_timestamp() - xact_start)) "
        "FILTER (WHERE xact_start IS NOT NULL), 0)::bigint, "
        "COALESCE(max(extract(epoch FROM clock_timestamp() - query_start)) "
        "FILTER (WHERE state = 'active' AND query_start IS NOT NULL), 0)::bigint "
        "FROM pg_catalog.pg_stat_activity WHERE backend_type = 'client backend'"
    ).fetchone()
    locks = connection.execute(
        "SELECT count(*) FROM pg_catalog.pg_locks l "
        "JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid "
        "WHERE a.datname = current_database() AND l.granted = false"
    ).fetchone()
    database_stats = connection.execute(
        "SELECT deadlocks, temp_bytes, xact_commit, xact_rollback "
        "FROM pg_catalog.pg_stat_database WHERE datname = current_database()"
    ).fetchone()
    size = connection.execute("SELECT pg_catalog.pg_database_size(current_database())").fetchone()
    role_row = connection.execute(_role_security_query()).fetchone()
    wal = connection.execute(
        "SELECT current_setting('wal_level'), current_setting('archive_mode'), "
        "current_setting('max_wal_senders')::integer"
    ).fetchone()

    return {
        "server": {
            "database": str(server[0]),
            "role": str(server[1]),
            "version": str(server[2]),
            "version_num": int(server[3]),
            "max_connections": int(server[4]),
            "superuser_reserved_connections": int(server[5]),
            "reserved_connections": int(server[6] or 0),
            "ssl_configured": str(server[7]).lower() in {"on", "true", "1"},
            "in_recovery": bool(server[8]),
        },
        "tls": {
            "connection_uses_tls": bool(tls[0]) if tls else False,
            "protocol_version": str(tls[1]) if tls and tls[1] else None,
            "cipher": str(tls[2]) if tls and tls[2] else None,
            "configured_ssl_mode": str(getattr(settings, "postgres_ssl_mode", "") or "default"),
            "scope": "loopback_staging_only; remote deployment requires separate TLS policy acceptance",
        },
        "activity": {
            "cluster_client_connections": int(activity[0]),
            "current_database_connections": int(activity[1]),
            "current_role_connections": int(activity[2]),
            "active_connections": int(activity[3]),
            "idle_connections": int(activity[4]),
            "idle_in_transaction_connections": int(activity[5]),
            "oldest_open_transaction_seconds": int(activity[6] or 0),
            "oldest_active_query_seconds": int(activity[7] or 0),
        },
        "lock_waits": {"ungranted_locks_in_current_database": int(locks[0]) if locks else 0},
        "database_counters": {
            "deadlocks_since_stats_reset": int(database_stats[0]) if database_stats else 0,
            "temporary_bytes_since_stats_reset": int(database_stats[1]) if database_stats else 0,
            "committed_transactions_since_stats_reset": int(database_stats[2]) if database_stats else 0,
            "rolled_back_transactions_since_stats_reset": int(database_stats[3]) if database_stats else 0,
        },
        "database_size_bytes": int(size[0]) if size else 0,
        "role_security": evaluate_role_security(role_row),
        "wal": {
            "wal_level": str(wal[0]) if wal else None,
            "archive_mode": str(wal[1]) if wal else None,
            "max_wal_senders": int(wal[2]) if wal else None,
            "replication_policy": "informational_only; no replication/HA acceptance is implied",
        },
    }


def _safe_pool_diagnostics(diagnostics: dict[str, Any]) -> dict[str, Any]:
    numeric_pool_keys = {
        "pool_min", "pool_max", "pool_size", "pool_available", "requests_waiting",
        "usage_ms", "requests_num", "requests_queued", "requests_wait_ms",
        "requests_errors", "returns_bad", "connections_num", "connections_ms",
        "connections_errors", "connections_lost",
    }
    metrics: dict[str, dict[str, int | float]] = {}
    for name in ("checkouts", "queries", "transactions", "health_checks"):
        raw = diagnostics.get("application_metrics", {}).get(name, {})
        if isinstance(raw, dict):
            metrics[name] = {
                key: value for key, value in raw.items()
                if key in {"count", "failures", "committed", "failed", "duration_ms_total", "duration_ms_max"}
                and isinstance(value, (int, float)) and not isinstance(value, bool)
            }
    return {
        "pool_initialized": diagnostics.get("pool_initialized") is True,
        "pool_open": diagnostics.get("pool_open") is True,
        "pool_stats_available": diagnostics.get("pool_stats_available") is True,
        "configuration": {
            key: value for key, value in diagnostics.get("configuration", {}).items()
            if key in {
                "minimum_size", "maximum_size", "checkout_timeout_seconds", "maximum_waiting_requests",
                "connection_timeout_seconds", "reconnect_timeout_seconds", "shutdown_timeout_seconds",
                "maximum_connection_lifetime_seconds", "maximum_idle_seconds",
                "checkout_connection_check_enabled", "background_reconnection_enabled",
            }
            and isinstance(value, (int, float, bool))
        },
        "pool_stats": {
            key: value for key, value in diagnostics.get("pool_stats", {}).items()
            if key in numeric_pool_keys and isinstance(value, (int, float)) and not isinstance(value, bool)
        },
        "application_metrics": metrics,
        "reconnect_failure_events": int(diagnostics.get("recovery", {}).get("reconnect_failure_events", 0)),
    }


def run_inventory(
    *,
    report_path: Path,
    application_processes: int,
    pg_data_directory: Path | None,
    backup_workspace: Path | None,
    pg93_recovery_report: Path | None,
    credential_store_verified: bool,
    service_status: str,
    service_start_mode: str,
    service_account_class: str,
) -> dict[str, Any]:
    settings = load_database_settings()
    validate_target(settings, application_processes)
    backend = PostgreSQLBackend(settings)
    report: dict[str, Any] = {
        "report_version": 1,
        "phase": "PG-9.4.1",
        "parent_phase": "PG-9.4",
        "mode": "read_only_operational_readiness_inventory",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": {
            "host_class": "loopback",
            "database": settings.postgres_database,
            "role": settings.postgres_user,
        },
        "checks": {},
        "database": {},
        "pool": {},
        "connection_budget": {},
        "storage_volumes": [],
        "windows_service": {
            "status": service_status,
            "start_mode": service_start_mode,
            "account_class": service_account_class,
        },
        "credential_store": {
            "provider": "windows_dpapi_current_user",
            "decryption_verified_by_wrapper": bool(credential_store_verified),
            "secret_material_reported": False,
        },
        "pg93_recovery_evidence": {},
        "operational_review_items": [
            "Approve warning and critical free-space thresholds for PostgreSQL data, XACIONA durable storage, and backup workspace.",
            "Assign alert recipients, on-call ownership, escalation windows, and incident response authority.",
            "Record credential rotation owner, schedule, and recovery procedure; this inventory does not rotate passwords.",
            "Approve remote-deployment TLS minimums, certificate validation, renewal owner, and expiry alerts.",
            "Approve audit/data retention periods and the recurring audit-chain and file-store integrity review cadence.",
            "Review connection-budget assumptions against the actual number of application worker processes and other cluster consumers.",
            "Decide whether replication/WAL archiving is required; the current local staging inventory does not assert HA readiness.",
        ],
        "safety": {
            "transactions_confirmed_read_only": False,
            "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False,
            "service_restart_performed": False,
            "credentials_rotated": False,
            "sqlite_source_modified": False,
            "source_key_files_modified": False,
            "production_cutover_authorized": False,
        },
        "status": "blocked",
        "error": None,
    }
    try:
        pool_health = bool(backend.check_pool_connections())
        backend_health = bool(backend.health_check())
        report["checks"]["pool_connection_quality"] = pool_health
        report["checks"]["backend_health"] = backend_health
        if not pool_health or not backend_health:
            raise PG94Error("PostgreSQL pool or backend health check did not pass.")
        with backend.transaction() as connection:
            _read_only_confirm(connection)
            report["safety"]["transactions_confirmed_read_only"] = True
            snapshot = _collect_database_snapshot(connection, settings)
        report["database"] = snapshot
        report["checks"]["role_separation"] = bool(snapshot["role_security"].get("passed"))
        report["checks"]["target_identity"] = (
            snapshot["server"]["database"] == settings.postgres_database
            and snapshot["server"]["role"] == "xaciona_app"
            and snapshot["server"]["in_recovery"] is False
        )
        report["checks"]["tls_state_observed"] = (
            "connection_uses_tls" in snapshot["tls"]
            and "protocol_version" in snapshot["tls"]
        )
        report["checks"]["windows_service_state_observed"] = service_status.lower() in {"running", "stopped"}
        report["checks"]["service_start_mode_observed"] = service_start_mode.lower() in {"automatic", "manual", "disabled"}
        report["checks"]["service_account_identity_classified"] = service_account_class in {
            "local_system", "local_service", "network_service", "domain_account", "local_account"
        }
        report["checks"]["credential_store_decryption"] = bool(credential_store_verified)
        report["checks"]["windows_service_running"] = service_status.lower() == "running"
        diagnostics = backend.pool_diagnostics()
        safe_diagnostics = _safe_pool_diagnostics(diagnostics)
        report["checks"]["pool_stats_available"] = safe_diagnostics.get("pool_stats_available") is True
        report["pool"] = safe_diagnostics
        configuration = safe_diagnostics.get("configuration", {})
        pool_max = int(configuration.get("maximum_size", 0))
        report["checks"]["pool_open_and_configured"] = bool(
            safe_diagnostics.get("pool_initialized")
            and safe_diagnostics.get("pool_open")
            and pool_max > 0
            and int(configuration.get("minimum_size", 0)) <= pool_max
            and configuration.get("checkout_connection_check_enabled") is True
            and configuration.get("background_reconnection_enabled") is True
        )
        activity = snapshot["activity"]
        report["connection_budget"] = calculate_connection_budget(
            max_connections=snapshot["server"]["max_connections"],
            superuser_reserved=snapshot["server"]["superuser_reserved_connections"],
            reserved=snapshot["server"]["reserved_connections"],
            cluster_connections=activity["cluster_client_connections"],
            app_connections=activity["current_role_connections"],
            pool_max_size=pool_max,
            application_processes=application_processes,
        )
        report["checks"]["connection_budget_fits"] = report["connection_budget"]["budget_fits_server_limit"] is True
        report["pg93_recovery_evidence"] = _read_pg93_evidence(pg93_recovery_report, settings.postgres_database)
        report["checks"]["pg93_recovery_evidence"] = report["pg93_recovery_evidence"].get("passed") is True
        report["storage_volumes"] = [
            _disk_snapshot("postgresql_data", pg_data_directory),
            _disk_snapshot("xaciona_data_and_durable_files", settings.data_dir),
            _disk_snapshot("backup_workspace", backup_workspace),
        ]
        report["checks"]["storage_capacity_measured"] = (
            len(report["storage_volumes"]) == 3
            and all(item.get("available") is True for item in report["storage_volumes"])
        )
        report["checks"]["read_only_probe"] = report["safety"]["transactions_confirmed_read_only"]
        critical_checks = (
            "pool_connection_quality", "backend_health", "role_separation", "target_identity",
            "credential_store_decryption", "windows_service_running", "pool_open_and_configured",
            "connection_budget_fits", "pg93_recovery_evidence", "storage_capacity_measured", "read_only_probe",
            "tls_state_observed", "windows_service_state_observed", "service_start_mode_observed",
            "service_account_identity_classified", "pool_stats_available",
        )
        report["status"] = "inventory_complete" if all(report["checks"].get(key) is True for key in critical_checks) else "review_required"
    except Exception as exc:
        report["error"] = {
            "type": type(exc).__name__,
            "message": "Operational inventory failed; inspect local console diagnostics. Sensitive driver text is omitted.",
        }
        report["status"] = "blocked"
    finally:
        try:
            backend.close()
        except Exception as exc:
            report["status"] = "blocked"
            report["error"] = {
                "type": type(exc).__name__,
                "message": "Database pool shutdown could not be confirmed.",
            }

    report_path.parent.mkdir(parents=True, exist_ok=True)
    temp = report_path.with_suffix(report_path.suffix + ".tmp")
    temp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(report_path)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-path", required=True, type=Path)
    parser.add_argument("--application-processes", type=int, default=1)
    parser.add_argument("--pg-data-directory", type=Path)
    parser.add_argument("--backup-workspace", type=Path)
    parser.add_argument("--pg93-recovery-report", required=True, type=Path)
    parser.add_argument("--credential-store-verified", action="store_true")
    parser.add_argument("--service-status", default="not_checked")
    parser.add_argument("--service-start-mode", default="unknown")
    parser.add_argument("--service-account-class", default="unknown")
    args = parser.parse_args()
    try:
        report = run_inventory(
            report_path=args.report_path,
            application_processes=args.application_processes,
            pg_data_directory=args.pg_data_directory,
            backup_workspace=args.backup_workspace,
            pg93_recovery_report=args.pg93_recovery_report,
            credential_store_verified=args.credential_store_verified,
            service_status=args.service_status,
            service_start_mode=args.service_start_mode,
            service_account_class=args.service_account_class,
        )
    except Exception as exc:
        print(json.dumps({
            "phase": "PG-9.4.1",
            "status": "blocked",
            "error": {"type": type(exc).__name__, "message": "Preflight failed; sensitive details omitted."},
        }, indent=2))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "inventory_complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
