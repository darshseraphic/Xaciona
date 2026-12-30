"""Read-only PostgreSQL performance baseline for XACIONA PG-8.1.

Measures the existing application-role connection pool, checkout latency,
representative indexed read paths, query plans, database/table sizes, and a
small bounded concurrent-read workload. It performs no DML, DDL, migrations,
temporary-table creation, or SQLite access. EXPLAIN is used without ANALYZE.

Credentials are supplied by the Windows DPAPI-aware launcher through the
normal XACIONA_DB_* process environment variables.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import re
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(os.environ.get("XACIONA_PG8_PROJECT_ROOT", "")).resolve()
if not PROJECT_ROOT.is_dir():
    raise SystemExit("XACIONA_PG8_PROJECT_ROOT must point to the XACIONA project root.")
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database.config import load_database_settings  # noqa: E402
from app.database.backends.postgresql import PostgreSQLBackend  # noqa: E402
from app.database.backends import postgresql as postgresql_backend_module  # noqa: E402

PHASE = "PG-8.1"
EXPECTED_ROLE = "xaciona_app"
EXPECTED_SCHEMA = "xaciona"
STAGING_DATABASE_RE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")

# Keep probes deliberately small and indexed. No result values are written to
# the report: only timing, row-presence, plans, and aggregate catalog metrics.
READ_PROBES: dict[str, tuple[str, str]] = {
    "users_latest_id": (
        "SELECT id FROM xaciona.users ORDER BY id DESC LIMIT 1",
        "xaciona.users",
    ),
    "groups_latest_id": (
        "SELECT id FROM xaciona.groups ORDER BY id DESC LIMIT 1",
        "xaciona.groups",
    ),
    "messages_latest_id": (
        "SELECT id FROM xaciona.messages ORDER BY id DESC LIMIT 1",
        "xaciona.messages",
    ),
    "sessions_presence": (
        "SELECT EXISTS (SELECT 1 FROM xaciona.sessions LIMIT 1)",
        "xaciona.sessions",
    ),
    "rate_limit_bucket_count": (
        "SELECT COUNT(*) FROM xaciona.rate_limit_buckets",
        "xaciona.rate_limit_buckets",
    ),
}

PLAN_PROBES: dict[str, tuple[str, str]] = {
    "users_latest_id": (
        "SELECT id FROM xaciona.users ORDER BY id DESC LIMIT 1",
        "xaciona.users",
    ),
    "messages_latest_id": (
        "SELECT id FROM xaciona.messages ORDER BY id DESC LIMIT 1",
        "xaciona.messages",
    ),
    "groups_latest_id": (
        "SELECT id FROM xaciona.groups ORDER BY id DESC LIMIT 1",
        "xaciona.groups",
    ),
    "rate_limit_bucket_count": (
        "SELECT COUNT(*) FROM xaciona.rate_limit_buckets",
        "xaciona.rate_limit_buckets",
    ),
}

TABLES_FOR_SIZE = (
    "users",
    "groups",
    "messages",
    "sessions",
    "rate_limit_buckets",
    "security_events",
    "security_audit_events",
)


def _round(value: float) -> float:
    return round(float(value), 3)


def percentile(values: Iterable[float], quantile: float) -> float | None:
    """Return a linearly interpolated percentile; None for no samples."""
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    if not 0.0 <= quantile <= 1.0:
        raise ValueError("quantile must be between 0 and 1")
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def summarize_timings(values_ms: Iterable[float]) -> dict[str, Any]:
    samples = [float(value) for value in values_ms]
    if not samples:
        return {"samples": 0, "min_ms": None, "mean_ms": None, "p50_ms": None,
                "p95_ms": None, "p99_ms": None, "max_ms": None}
    return {
        "samples": len(samples),
        "min_ms": _round(min(samples)),
        "mean_ms": _round(statistics.fmean(samples)),
        "p50_ms": _round(percentile(samples, 0.50) or 0.0),
        "p95_ms": _round(percentile(samples, 0.95) or 0.0),
        "p99_ms": _round(percentile(samples, 0.99) or 0.0),
        "max_ms": _round(max(samples)),
    }


def numeric_pool_stats(raw: Any) -> dict[str, int | float]:
    """Keep only scalar numeric psycopg_pool stats; never serialize objects."""
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): value
        for key, value in raw.items()
        if isinstance(value, (int, float)) and not isinstance(value, complex)
    }


def _plan_nodes(raw_plan: Any) -> list[dict[str, Any]]:
    if isinstance(raw_plan, str):
        try:
            raw_plan = json.loads(raw_plan)
        except json.JSONDecodeError:
            return []
    if isinstance(raw_plan, list) and raw_plan:
        root = raw_plan[0]
    elif isinstance(raw_plan, dict):
        root = raw_plan
    else:
        return []
    if not isinstance(root, dict):
        return []
    root_plan = root.get("Plan", root)
    result: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict) or len(result) >= 40:
            return
        item: dict[str, Any] = {}
        for key in ("Node Type", "Relation Name", "Index Name", "Join Type", "Strategy"):
            value = node.get(key)
            if isinstance(value, (str, int, float)):
                item[key.lower().replace(" ", "_")] = value
        for key in ("Startup Cost", "Total Cost", "Plan Rows", "Plan Width"):
            value = node.get(key)
            if isinstance(value, (int, float)):
                item[key.lower().replace(" ", "_")] = value
        if item:
            result.append(item)
        for child in node.get("Plans", ()) or ():
            walk(child)

    walk(root_plan)
    return result


def _safe_error(exc: BaseException) -> dict[str, str]:
    message = str(exc).replace("\r", " ").replace("\n", " ")
    message = re.sub(r"(?i)(password\s*=\s*)[^\s,;]+", r"\1[REDACTED]", message)
    message = re.sub(r"(?i)(token|secret|credential)\s*[=:]\s*[^\s,;]+", r"\1=[REDACTED]", message)
    return {"type": type(exc).__name__, "message": message[:300]}


def _execute_readonly(backend: PostgreSQLBackend, callback):
    """Run callback in a confirmed read-only transaction and always release lease."""
    connection = backend.connect()
    rollback_error: BaseException | None = None
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        mode = connection.execute("SHOW transaction_read_only").fetchone()
        if mode is None or str(mode[0]).lower() not in {"on", "true", "1"}:
            raise RuntimeError("PostgreSQL did not confirm a read-only transaction.")
        return callback(connection)
    finally:
        try:
            connection.rollback()
        except BaseException as exc:  # a failed reset makes this run unacceptable
            rollback_error = exc
        try:
            connection.close()
        except BaseException as exc:
            if rollback_error is None:
                rollback_error = exc
        if rollback_error is not None:
            raise RuntimeError(
                f"Could not safely reset/release a read-only pool connection: {type(rollback_error).__name__}"
            ) from rollback_error


def _one_row(connection, sql: str, params: tuple[Any, ...] = ()):
    cursor = connection.execute(sql, params)
    return cursor.fetchone()


def _database_metadata(backend: PostgreSQLBackend) -> dict[str, Any]:
    def collect(connection):
        identity = _one_row(
            connection,
            "SELECT current_database(), current_user, current_schema(), "
            "current_setting('server_version'), current_setting('application_name'), "
            "pg_database_size(current_database())",
        )
        if identity is None:
            raise RuntimeError("PostgreSQL identity query returned no row.")
        if str(identity[1]) != EXPECTED_ROLE or str(identity[2]) != EXPECTED_SCHEMA:
            raise RuntimeError("PostgreSQL connection identity/schema did not match the expected application role.")
        database_size = int(identity[5])

        activity = _one_row(
            connection,
            "SELECT COUNT(*) FILTER (WHERE state = 'active'), "
            "COUNT(*) FILTER (WHERE state = 'idle'), COUNT(*) "
            "FROM pg_catalog.pg_stat_activity "
            "WHERE datname = current_database() AND usename = current_user",
        )
        db_stats = _one_row(
            connection,
            "SELECT xact_commit, xact_rollback, blks_hit, blks_read, "
            "tup_returned, tup_fetched FROM pg_catalog.pg_stat_database "
            "WHERE datname = current_database()",
        )

        table_sizes: dict[str, int | None] = {}
        index_usage: dict[str, list[dict[str, Any]]] = {}
        for table in TABLES_FOR_SIZE:
            row = _one_row(
                connection,
                "SELECT pg_catalog.pg_total_relation_size(pg_catalog.to_regclass(?))",
                (f"{EXPECTED_SCHEMA}.{table}",),
            )
            table_sizes[table] = int(row[0]) if row and row[0] is not None else None
            indexes = connection.execute(
                "SELECT indexrelname, idx_scan FROM pg_catalog.pg_stat_user_indexes "
                "WHERE schemaname = ? AND relname = ? ORDER BY indexrelname",
                (EXPECTED_SCHEMA, table),
            ).fetchall()
            index_usage[table] = [
                {"index": str(item[0]), "idx_scan": int(item[1])}
                for item in indexes
            ]

        return {
            "database": str(identity[0]),
            "role": str(identity[1]),
            "schema": str(identity[2]),
            "server_version": str(identity[3]),
            "application_name": str(identity[4]),
            "database_size_bytes": database_size,
            "same_role_activity": {
                "active": int(activity[0]),
                "idle": int(activity[1]),
                "total": int(activity[2]),
            } if activity else None,
            "database_counters": {
                "transactions_committed": int(db_stats[0]),
                "transactions_rolled_back": int(db_stats[1]),
                "blocks_hit": int(db_stats[2]),
                "blocks_read": int(db_stats[3]),
                "tuples_returned": int(db_stats[4]),
                "tuples_fetched": int(db_stats[5]),
            } if db_stats else None,
            "table_sizes_bytes": table_sizes,
            "index_usage_snapshot": index_usage,
        }

    return _execute_readonly(backend, collect)


def _table_select_privileges(backend: PostgreSQLBackend) -> dict[str, bool]:
    def collect(connection):
        result: dict[str, bool] = {}
        for _, relation in READ_PROBES.values():
            if relation in result:
                continue
            row = _one_row(
                connection,
                "SELECT pg_catalog.to_regclass(?), "
                "pg_catalog.has_table_privilege(current_user, ?, 'SELECT')",
                (relation, relation),
            )
            exists = row is not None and row[0] is not None
            result[relation] = bool(exists and row[1])
        return result

    return _execute_readonly(backend, collect)


def _timed_read_batch(backend: PostgreSQLBackend, iterations: int) -> dict[str, Any]:
    checkout_ms: list[float] = []
    query_ms: dict[str, list[float]] = {name: [] for name in READ_PROBES}
    query_rows: dict[str, bool] = {name: False for name in READ_PROBES}

    # A short warm-up establishes the pool and avoids mixing its first-open
    # latency with steady-state checkout/query measurements.
    for _ in range(2):
        _execute_readonly(backend, lambda connection: _one_row(connection, "SELECT 1"))

    for _ in range(iterations):
        checkout_started = time.perf_counter_ns()
        connection = backend.connect()
        checkout_ms.append((time.perf_counter_ns() - checkout_started) / 1_000_000)
        try:
            connection.execute("SET TRANSACTION READ ONLY")
            mode = connection.execute("SHOW transaction_read_only").fetchone()
            if mode is None or str(mode[0]).lower() not in {"on", "true", "1"}:
                raise RuntimeError("PostgreSQL did not confirm a read-only transaction.")
            for name, (sql, _relation) in READ_PROBES.items():
                started = time.perf_counter_ns()
                row = connection.execute(sql).fetchone()
                query_ms[name].append((time.perf_counter_ns() - started) / 1_000_000)
                query_rows[name] = bool(row is not None)
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return {
        "iterations": iterations,
        "pool_checkout_latency": summarize_timings(checkout_ms),
        "read_queries": {
            name: {
                **summarize_timings(samples),
                "row_returned_in_last_sample": query_rows[name],
            }
            for name, samples in query_ms.items()
        },
    }


def _concurrent_worker(backend: PostgreSQLBackend, iterations: int) -> list[dict[str, float]]:
    results: list[dict[str, float]] = []
    for _ in range(iterations):
        total_started = time.perf_counter_ns()
        checkout_started = time.perf_counter_ns()
        connection = backend.connect()
        checkout = (time.perf_counter_ns() - checkout_started) / 1_000_000
        try:
            connection.execute("SET TRANSACTION READ ONLY")
            mode = connection.execute("SHOW transaction_read_only").fetchone()
            if mode is None or str(mode[0]).lower() not in {"on", "true", "1"}:
                raise RuntimeError("Concurrent probe did not receive a read-only transaction.")
            connection.execute("SELECT 1").fetchone()
            connection.execute("SELECT id FROM xaciona.users ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
        elapsed = (time.perf_counter_ns() - total_started) / 1_000_000
        results.append({"checkout_ms": checkout, "total_ms": elapsed})
    return results


def _concurrent_read_baseline(
    backend: PostgreSQLBackend, requested_workers: int, iterations_per_worker: int, pool_max_size: int
) -> dict[str, Any]:
    workers = max(1, min(requested_workers, pool_max_size))
    started = time.perf_counter()
    all_results: list[dict[str, float]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_concurrent_worker, backend, iterations_per_worker)
            for _ in range(workers)
        ]
        for future in concurrent.futures.as_completed(futures):
            all_results.extend(future.result())
    elapsed = time.perf_counter() - started
    total_ops = len(all_results)
    return {
        "requested_workers": requested_workers,
        "workers_used": workers,
        "iterations_per_worker": iterations_per_worker,
        "operations": total_ops,
        "elapsed_seconds": _round(elapsed),
        "operations_per_second": _round(total_ops / elapsed) if elapsed > 0 else None,
        "checkout_latency": summarize_timings(item["checkout_ms"] for item in all_results),
        "operation_latency": summarize_timings(item["total_ms"] for item in all_results),
        "worker_count_reduced_to_pool_max": workers != requested_workers,
    }


def _query_plans(backend: PostgreSQLBackend, privileges: dict[str, bool]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, (sql, relation) in PLAN_PROBES.items():
        if not privileges.get(relation, False):
            result[name] = {"status": "skipped_no_select_privilege"}
            continue

        def collect(connection, statement=sql):
            row = _one_row(connection, "EXPLAIN (FORMAT JSON) " + statement)
            if row is None:
                return []
            return _plan_nodes(row[0])

        nodes = _execute_readonly(backend, collect)
        result[name] = {"status": "captured", "plan_nodes": nodes}
    return result



def _configured_pool_snapshot(settings: Any) -> dict[str, int | float]:
    """Return the effective, already-resolved PostgreSQL pool configuration."""
    return {
        "minimum_size": settings.postgres_pool_min_size,
        "maximum_size": settings.postgres_pool_max_size,
        "checkout_timeout_seconds": settings.postgres_pool_timeout,
        "max_waiting_requests": settings.postgres_pool_max_waiting,
        "connection_timeout_seconds": settings.postgres_connect_timeout,
        "reconnect_timeout_seconds": settings.postgres_pool_reconnect_timeout,
        "close_timeout_seconds": settings.postgres_pool_close_timeout,
    }

def _pool_snapshot(backend: PostgreSQLBackend) -> dict[str, Any]:
    pool = backend._get_pool()
    get_stats = getattr(pool, "get_stats", None)
    if not callable(get_stats):
        return {"available": False, "reason": "installed psycopg_pool exposes no get_stats() method"}
    stats = numeric_pool_stats(get_stats())
    return {"available": True, "metrics": stats}


def build_baseline(
    *, iterations: int = 20, workers: int = 4, concurrent_iterations: int = 5,
) -> dict[str, Any]:
    if iterations < 5 or iterations > 200:
        raise ValueError("iterations must be between 5 and 200")
    if workers < 1 or workers > 16:
        raise ValueError("workers must be between 1 and 16")
    if concurrent_iterations < 1 or concurrent_iterations > 25:
        raise ValueError("concurrent_iterations must be between 1 and 25")

    settings = load_database_settings()
    if settings.backend != "postgresql":
        raise RuntimeError("PG-8.1 requires XACIONA_DB_BACKEND=postgresql")
    if settings.postgres_user != EXPECTED_ROLE:
        raise RuntimeError("PG-8.1 must use the normal xaciona_app runtime role")
    if not STAGING_DATABASE_RE.fullmatch(settings.postgres_database):
        raise RuntimeError("PG-8.1 only permits a dedicated xaciona_pg*_test staging database")
    if settings.postgres_host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("PG-8.1 baseline is restricted to the local staging PostgreSQL host")

    backend = PostgreSQLBackend(settings)
    report: dict[str, Any] = {
        "report_version": 1,
        "phase": PHASE,
        "mode": "read_only_performance_baseline",
        "run_id": uuid.uuid4().hex[:12],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "target": {
            "database": settings.postgres_database,
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "role": settings.postgres_user,
        },
        "configured_pool": _configured_pool_snapshot(settings),
        "workload": {
            "sequential_iterations": iterations,
            "requested_concurrent_workers": workers,
            "concurrent_iterations_per_worker": concurrent_iterations,
            "queries_are_fixed_read_only_selects": True,
            "explain_analyze_used": False,
        },
        "warnings": [],
        "safety": {
            "runtime_role_is_xaciona_app": True,
            "transactions_confirmed_read_only": False,
            "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False,
            "sqlite_source_modified": False,
            "key_files_modified": False,
            "production_cutover_authorized": False,
        },
    }

    pool_instance = None
    try:
        pool_started = time.perf_counter_ns()
        pool_instance = backend._get_pool()
        report["pool_initialization_latency_ms"] = _round(
            (time.perf_counter_ns() - pool_started) / 1_000_000
        )
        report["pool_stats_before"] = _pool_snapshot(backend)
        report["database_metadata"] = _database_metadata(backend)
        privileges = _table_select_privileges(backend)
        report["read_probe_privileges"] = privileges
        denied = [name for name, allowed in privileges.items() if not allowed]
        if denied:
            raise RuntimeError(
                "The runtime role lacks SELECT for required baseline probe relations: "
                + ", ".join(denied)
            )

        report["sequential_read_baseline"] = _timed_read_batch(backend, iterations)
        report["query_plans"] = _query_plans(backend, privileges)
        report["concurrent_read_baseline"] = _concurrent_read_baseline(
            backend, workers, concurrent_iterations, settings.postgres_pool_max_size
        )
        report["pool_stats_after"] = _pool_snapshot(backend)
        report["safety"]["transactions_confirmed_read_only"] = True
        report["status"] = "passed"
        return report
    except Exception as exc:
        report["status"] = "blocked"
        report["error"] = _safe_error(exc)
        return report
    finally:
        try:
            backend.close()
            pool_closed = bool(getattr(pool_instance, "closed", False)) if pool_instance is not None else True
            pool_reference_cleared = backend._pool is None
            report["pool_shutdown"] = {
                "status": "passed" if pool_closed and pool_reference_cleared else "failed",
                "pool_closed": pool_closed,
                "backend_pool_reference_cleared": pool_reference_cleared,
            }
            if not (pool_closed and pool_reference_cleared):
                report["status"] = "blocked"
                report.setdefault("warnings", []).append(
                    "PG-8.1 could not confirm that its measurement pool closed cleanly."
                )
        except Exception as exc:
            report["pool_shutdown"] = {
                "status": "failed",
                "error": _safe_error(exc),
            }
            report["status"] = "blocked"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture the XACIONA PG-8.1 read-only PostgreSQL baseline.")
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--concurrent-iterations", type=int, default=5)
    parser.add_argument("--report-path", required=True)
    args = parser.parse_args(argv)

    report_path = Path(args.report_path).expanduser().resolve()
    report = build_baseline(
        iterations=args.iterations,
        workers=args.workers,
        concurrent_iterations=args.concurrent_iterations,
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    summary = {
        "phase": report.get("phase"),
        "status": report.get("status"),
        "target": report.get("target"),
        "configured_pool": report.get("configured_pool"),
        "sequential_read_baseline": report.get("sequential_read_baseline"),
        "concurrent_read_baseline": report.get("concurrent_read_baseline"),
        "error": report.get("error"),
        "report": str(report_path),
        "writes_performed": report.get("safety", {}).get("application_data_writes_performed"),
    }
    print(json.dumps(summary, indent=2, sort_keys=True), flush=True)
    return 0 if report.get("status") == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
