"""Read-only PG-8.6 query/index profiling and PG-8.7 bounded load acceptance.

The utility targets only a local xaciona_pg*_test database using xaciona_app.
It profiles actual schema/index catalog statistics, captures EXPLAIN plans
without ANALYZE, benchmarks representative SELECT-only XACIONA query shapes,
and exercises bounded pool concurrency/saturation. It performs no DML, DDL,
migrations, temporary-table creation, service restarts, or SQLite access.

The report intentionally excludes row values, SQL text, bind values, credentials,
session tokens, and driver exception messages.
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
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database.backends.postgresql import PostgreSQLBackend  # noqa: E402
from app.database.config import DatabaseSettings, load_database_settings  # noqa: E402

PHASES = ("PG-8.6", "PG-8.7")
EXPECTED_ROLE = "xaciona_app"
EXPECTED_SCHEMA = "xaciona"
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})
STAGING_DATABASE_RE = re.compile(r"^xaciona_pg[a-z0-9_]*_test$")
CONCURRENCY_LEVELS = (1, 4, 8, 16)
DEFAULT_ITERATIONS_PER_WORKER = 4
MAX_LOAD_WORKERS = 32

# Parameterized SELECTs reflect query shapes found in XACIONA routes and auth
# helpers. Probe values are synthetic sentinels or locally sampled scalar IDs;
# returned row contents are never emitted to the report.
WORKLOAD_SQL: dict[str, str] = {
    "case_insensitive_user_lookup": (
        "SELECT id FROM xaciona.users "
        "WHERE lower(username)=lower(?) LIMIT 1"
    ),
    "session_token_resolution": (
        "SELECT user_id FROM xaciona.sessions "
        "WHERE token_hash=? AND expires_at>? LIMIT 1"
    ),
    "active_user_sessions": (
        "SELECT session_id FROM xaciona.sessions "
        "WHERE user_id=? AND expires_at>? "
        "ORDER BY last_seen_at DESC, created_at DESC LIMIT ?"
    ),
    "message_history_page": (
        "SELECT m.id FROM xaciona.messages AS m "
        "WHERE m.group_id=? AND m.id<? "
        "AND (m.expires_at IS NULL OR m.expires_at>?) "
        "AND NOT EXISTS (SELECT 1 FROM xaciona.message_user_hidden AS mud "
        "WHERE mud.message_id=m.id AND mud.user_id=?) "
        "ORDER BY m.id DESC LIMIT ?"
    ),
    "group_membership_lookup": (
        "SELECT role FROM xaciona.members WHERE group_id=? AND user_id=? LIMIT 1"
    ),
    "conversation_state_list": (
        "SELECT group_id FROM xaciona.conversation_user_state "
        "WHERE user_id=? AND archived_at IS NULL AND hidden_at IS NULL "
        "ORDER BY pinned_at DESC LIMIT ?"
    ),
    "upload_approval_queue": (
        "SELECT id FROM xaciona.file_upload_approval_requests "
        "WHERE status=? ORDER BY created_at DESC LIMIT ?"
    ),
    "security_audit_severity_history": (
        "SELECT id FROM xaciona.security_audit_events "
        "WHERE severity=? ORDER BY created_at DESC LIMIT ?"
    ),
    "rate_limit_bucket_lookup": (
        "SELECT scope FROM xaciona.rate_limit_buckets "
        "WHERE scope=? AND key_hash=? LIMIT 1"
    ),
    "poll_vote_count": (
        "SELECT COUNT(*) FROM xaciona.poll_votes WHERE poll_id=?"
    ),
    "open_security_alerts": (
        "SELECT id FROM xaciona.security_audit_alerts "
        "WHERE status=? ORDER BY created_at DESC LIMIT ?"
    ),
    "user_upload_approval_history": (
        "SELECT id FROM xaciona.file_upload_approval_requests "
        "WHERE user_id=? ORDER BY created_at DESC LIMIT ?"
    ),
}

# Each probe's parameters are built from non-sensitive scalar identifiers held
# only in process memory. No actual usernames, token hashes, or row payloads are
# copied into a report.


def _round(value: float) -> float:
    return round(float(value), 3)


def percentile(values: Iterable[float], quantile: float) -> float | None:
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
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarize_timings(values_ms: Iterable[float]) -> dict[str, Any]:
    values = [float(value) for value in values_ms]
    if not values:
        return {
            "samples": 0, "min_ms": None, "mean_ms": None,
            "p50_ms": None, "p95_ms": None, "p99_ms": None, "max_ms": None,
        }
    return {
        "samples": len(values),
        "min_ms": _round(min(values)),
        "mean_ms": _round(statistics.fmean(values)),
        "p50_ms": _round(percentile(values, 0.50) or 0.0),
        "p95_ms": _round(percentile(values, 0.95) or 0.0),
        "p99_ms": _round(percentile(values, 0.99) or 0.0),
        "max_ms": _round(max(values)),
    }


def _safe_error(exc: BaseException) -> dict[str, str]:
    # Driver exception text can include DSNs or SQL details; retain only class.
    return {
        "type": type(exc).__name__,
        "message": "Sensitive driver details omitted; inspect the local console and database logs.",
    }


def validate_target(settings: DatabaseSettings) -> None:
    if settings.backend != "postgresql":
        raise RuntimeError("PG-8.6/8.7 requires the PostgreSQL backend.")
    if settings.postgres_host.lower() not in ALLOWED_HOSTS:
        raise RuntimeError("PG-8.6/8.7 is restricted to local staging PostgreSQL.")
    if not STAGING_DATABASE_RE.fullmatch(settings.postgres_database):
        raise RuntimeError("PG-8.6/8.7 is restricted to a dedicated xaciona_pg*_test database.")
    if settings.postgres_user != EXPECTED_ROLE:
        raise RuntimeError("PG-8.6/8.7 must use the restricted xaciona_app runtime role.")


@contextmanager
def readonly_connection(backend: PostgreSQLBackend):
    """Yield one confirmed read-only lease and always rollback/release it."""
    connection = backend.connect()
    primary_error: BaseException | None = None
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        mode = connection.execute("SHOW transaction_read_only").fetchone()
        if mode is None or str(mode[0]).strip().lower() not in {"on", "true", "1"}:
            raise RuntimeError("PostgreSQL did not confirm a read-only transaction.")
        yield connection
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        cleanup_error: BaseException | None = None
        try:
            connection.rollback()
        except BaseException as exc:
            cleanup_error = exc
            connection.discard()
        try:
            connection.close()
        except BaseException as exc:
            if cleanup_error is None:
                cleanup_error = exc
        if cleanup_error is not None and primary_error is None:
            raise RuntimeError(
                f"Read-only connection cleanup failed ({type(cleanup_error).__name__})."
            ) from cleanup_error


def _fetch_scalar(connection, sql: str, params: tuple[Any, ...] = (), default: Any = None) -> Any:
    row = connection.execute(sql, params).fetchone()
    return row[0] if row is not None else default


def _sample_ids(backend: PostgreSQLBackend) -> dict[str, int]:
    """Sample only internal numeric IDs; values remain in memory, never report."""
    tables = {"user_id": "users", "group_id": "groups", "poll_id": "polls"}
    result: dict[str, int] = {}
    with readonly_connection(backend) as connection:
        for key, table in tables.items():
            value = _fetch_scalar(
                connection,
                f"SELECT id FROM xaciona.{table} ORDER BY id ASC LIMIT 1",
                default=-1,
            )
            result[key] = int(value) if value is not None else -1
    return result


def build_workload_parameters(sample_ids: Mapping[str, int], now_epoch: int | None = None) -> dict[str, tuple[Any, ...]]:
    now = int(now_epoch if now_epoch is not None else time.time())
    user_id = int(sample_ids.get("user_id", -1))
    group_id = int(sample_ids.get("group_id", -1))
    poll_id = int(sample_ids.get("poll_id", -1))
    return {
        "case_insensitive_user_lookup": ("__xaciona_pg8_nonexistent_probe_user__",),
        "session_token_resolution": ("__xaciona_pg8_nonexistent_probe_token_hash__", now),
        "active_user_sessions": (user_id, now, 20),
        "message_history_page": (group_id, 2**62, now, user_id, 30),
        "group_membership_lookup": (group_id, user_id),
        "conversation_state_list": (user_id, 50),
        "upload_approval_queue": ("pending", 50),
        "security_audit_severity_history": ("informational", 50),
        "rate_limit_bucket_lookup": (
            "__xaciona_pg8_probe_scope__",
            "__xaciona_pg8_probe_key_hash__",
        ),
        "poll_vote_count": (poll_id,),
        "open_security_alerts": ("open", 50),
        "user_upload_approval_history": (user_id, 50),
    }


def _sanitize_plan(raw_plan: Any) -> dict[str, Any]:
    if isinstance(raw_plan, str):
        try:
            raw_plan = json.loads(raw_plan)
        except json.JSONDecodeError:
            return {"nodes": [], "index_names": [], "sequential_scan_relations": []}
    if isinstance(raw_plan, list) and raw_plan:
        top = raw_plan[0]
    elif isinstance(raw_plan, dict):
        top = raw_plan
    else:
        top = {}
    root = top.get("Plan", top) if isinstance(top, dict) else {}
    nodes: list[dict[str, Any]] = []
    indexes: set[str] = set()
    seq_scans: set[str] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict) or len(nodes) >= 80:
            return
        node_type = node.get("Node Type")
        relation = node.get("Relation Name")
        index_name = node.get("Index Name")
        item: dict[str, Any] = {}
        if isinstance(node_type, str):
            item["node_type"] = node_type
        if isinstance(relation, str):
            item["relation"] = relation
        if isinstance(index_name, str):
            item["index"] = index_name
            indexes.add(index_name)
        if node_type == "Seq Scan" and isinstance(relation, str):
            seq_scans.add(relation)
        for source, target in (
            ("Startup Cost", "startup_cost"),
            ("Total Cost", "total_cost"),
            ("Plan Rows", "estimated_rows"),
            ("Plan Width", "estimated_row_width"),
        ):
            value = node.get(source)
            if isinstance(value, (int, float)):
                item[target] = value
        for source, target in (
            ("Index Cond", "index_condition_present"),
            ("Filter", "filter_present"),
            ("Recheck Cond", "recheck_condition_present"),
        ):
            item[target] = bool(node.get(source))
        if item:
            nodes.append(item)
        for child in node.get("Plans", ()) or ():
            walk(child)

    walk(root)
    return {
        "nodes": nodes,
        "index_names": sorted(indexes),
        "sequential_scan_relations": sorted(seq_scans),
        "explain_analyze_used": False,
    }


def collect_database_identity(backend: PostgreSQLBackend) -> dict[str, Any]:
    with readonly_connection(backend) as connection:
        row = connection.execute(
            "SELECT current_database(), current_user, current_schema(), "
            "current_setting('server_version'), pg_database_size(current_database())"
        ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL identity query returned no row.")
        if str(row[1]) != EXPECTED_ROLE or str(row[2]) != EXPECTED_SCHEMA:
            raise RuntimeError("PostgreSQL identity/schema did not match the expected runtime boundary.")
        return {
            "database": str(row[0]),
            "role": str(row[1]),
            "schema": str(row[2]),
            "server_version": str(row[3]),
            "database_size_bytes": int(row[4]),
        }


def collect_catalog_profile(backend: PostgreSQLBackend) -> dict[str, Any]:
    """Capture relation/index sizes and aggregate pg_stat counters for xaciona."""
    with readonly_connection(backend) as connection:
        stats_reset = _fetch_scalar(
            connection,
            "SELECT stats_reset FROM pg_catalog.pg_stat_database "
            "WHERE datname=current_database()",
            default=None,
        )
        table_rows = connection.execute(
            "SELECT c.relname, GREATEST(c.reltuples, 0)::bigint, "
            "pg_catalog.pg_total_relation_size(c.oid), "
            "COALESCE(s.seq_scan, 0), COALESCE(s.seq_tup_read, 0), "
            "COALESCE(s.idx_scan, 0), COALESCE(s.n_live_tup, 0), "
            "COALESCE(s.n_dead_tup, 0), COALESCE(s.n_tup_ins, 0), "
            "COALESCE(s.n_tup_upd, 0), COALESCE(s.n_tup_del, 0) "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace "
            "LEFT JOIN pg_catalog.pg_stat_user_tables AS s "
            "ON s.relid=c.oid WHERE n.nspname=current_schema() AND c.relkind='r' "
            "ORDER BY c.relname"
        ).fetchall()
        index_rows = connection.execute(
            "SELECT t.relname, i.relname, x.indisprimary, x.indisunique, x.indisvalid, "
            "COALESCE(s.idx_scan,0), COALESCE(s.idx_tup_read,0), "
            "COALESCE(s.idx_tup_fetch,0), pg_catalog.pg_relation_size(i.oid), "
            "pg_catalog.pg_get_indexdef(i.oid) "
            "FROM pg_catalog.pg_index AS x "
            "JOIN pg_catalog.pg_class AS i ON i.oid=x.indexrelid "
            "JOIN pg_catalog.pg_class AS t ON t.oid=x.indrelid "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid=t.relnamespace "
            "LEFT JOIN pg_catalog.pg_stat_user_indexes AS s ON s.indexrelid=i.oid "
            "WHERE n.nspname=current_schema() ORDER BY t.relname,i.relname"
        ).fetchall()
        return {
            "stats_reset_at": stats_reset.isoformat() if hasattr(stats_reset, "isoformat") else None,
            "tables": [
                {
                    "table": str(r[0]),
                    "planner_estimated_rows": int(r[1]),
                    "total_relation_size_bytes": int(r[2]),
                    "sequential_scans_since_stats_reset": int(r[3]),
                    "sequential_tuples_read_since_stats_reset": int(r[4]),
                    "index_scans_since_stats_reset": int(r[5]),
                    "estimated_live_rows": int(r[6]),
                    "estimated_dead_rows": int(r[7]),
                    "inserts_since_stats_reset": int(r[8]),
                    "updates_since_stats_reset": int(r[9]),
                    "deletes_since_stats_reset": int(r[10]),
                }
                for r in table_rows
            ],
            "indexes": [
                {
                    "table": str(r[0]),
                    "index": str(r[1]),
                    "is_primary": bool(r[2]),
                    "is_unique": bool(r[3]),
                    "is_valid": bool(r[4]),
                    "index_scans_since_stats_reset": int(r[5]),
                    "tuples_read": int(r[6]),
                    "tuples_fetched": int(r[7]),
                    "size_bytes": int(r[8]),
                    "definition": str(r[9])[:1000],
                    "usage_interpretation": (
                        "observed_use" if int(r[5]) > 0
                        else "no_scans_observed_since_stats_reset_review_context_only"
                    ),
                }
                for r in index_rows
            ],
            "interpretation_note": (
                "pg_stat counters are cumulative since stats_reset and may reflect a short staging "
                "window or sparse data. A zero-scan index is not a drop recommendation."
            ),
        }


def profile_query_plans(
    backend: PostgreSQLBackend,
    workload_parameters: Mapping[str, tuple[Any, ...]],
) -> dict[str, Any]:
    plans: dict[str, Any] = {}
    for name, sql in WORKLOAD_SQL.items():
        params = workload_parameters[name]
        with readonly_connection(backend) as connection:
            row = connection.execute("EXPLAIN (FORMAT JSON, COSTS TRUE) " + sql, params).fetchone()
            plans[name] = _sanitize_plan(row[0] if row else None)
    return plans


def _measure_query(backend: PostgreSQLBackend, name: str, params: tuple[Any, ...]) -> tuple[float, float, bool]:
    sql = WORKLOAD_SQL[name]
    checkout_started = time.perf_counter_ns()
    connection = backend.connect()
    checkout_ms = (time.perf_counter_ns() - checkout_started) / 1_000_000
    try:
        connection.execute("SET TRANSACTION READ ONLY")
        mode = connection.execute("SHOW transaction_read_only").fetchone()
        if mode is None or str(mode[0]).strip().lower() not in {"on", "true", "1"}:
            raise RuntimeError("Load worker did not receive a read-only transaction.")
        query_started = time.perf_counter_ns()
        row = connection.execute(sql, params).fetchone()
        query_ms = (time.perf_counter_ns() - query_started) / 1_000_000
        return checkout_ms, query_ms, row is not None
    finally:
        cleanup_error: BaseException | None = None
        try:
            connection.rollback()
        except BaseException as exc:
            cleanup_error = exc
            connection.discard()
        try:
            connection.close()
        except BaseException as exc:
            if cleanup_error is None:
                cleanup_error = exc
        if cleanup_error is not None:
            raise RuntimeError(f"Load worker lease cleanup failed ({type(cleanup_error).__name__}).")


def run_sequential_query_profile(
    backend: PostgreSQLBackend,
    params: Mapping[str, tuple[Any, ...]],
    iterations: int = 10,
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for name in WORKLOAD_SQL:
        checkout_samples: list[float] = []
        query_samples: list[float] = []
        row_seen = False
        errors = 0
        # Two warm-up calls are deliberately excluded from the sample.
        for _ in range(2):
            _measure_query(backend, name, params[name])
        for _ in range(iterations):
            checkout_ms, query_ms, row_seen = _measure_query(backend, name, params[name])
            checkout_samples.append(checkout_ms)
            query_samples.append(query_ms)
        output[name] = {
            "checkout_latency": summarize_timings(checkout_samples),
            "query_latency": summarize_timings(query_samples),
            "row_present_in_last_sample": row_seen,
            "errors": errors,
            "result_values_recorded": False,
        }
    return output


def _pool_numeric_stats(backend: PostgreSQLBackend) -> dict[str, int | float]:
    try:
        diagnostics = backend.pool_diagnostics()
        raw = diagnostics.get("pool_stats", {}) if isinstance(diagnostics, dict) else {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(key): value
            for key, value in raw.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        }
    except Exception:
        return {}


def _load_worker(
    backend: PostgreSQLBackend,
    worker_index: int,
    iterations: int,
    params: Mapping[str, tuple[Any, ...]],
    barrier: threading.Barrier,
) -> list[dict[str, float]]:
    names = tuple(WORKLOAD_SQL)
    results: list[dict[str, float]] = []
    barrier.wait(timeout=15.0)
    for iteration in range(iterations):
        name = names[(worker_index + iteration) % len(names)]
        operation_started = time.perf_counter_ns()
        checkout_ms, query_ms, _row_present = _measure_query(backend, name, params[name])
        total_ms = (time.perf_counter_ns() - operation_started) / 1_000_000
        results.append({"checkout_ms": checkout_ms, "query_ms": query_ms, "total_ms": total_ms})
    return results


def run_concurrency_scenario(
    backend: PostgreSQLBackend,
    params: Mapping[str, tuple[Any, ...]],
    requested_workers: int,
    iterations_per_worker: int,
    max_accepted_workers: int,
) -> dict[str, Any]:
    workers = max(1, min(requested_workers, max_accepted_workers))
    barrier = threading.Barrier(workers)
    started = time.perf_counter()
    all_results: list[dict[str, float]] = []
    errors: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_load_worker, backend, index, iterations_per_worker, params, barrier)
            for index in range(workers)
        ]
        for future in concurrent.futures.as_completed(futures):
            try:
                all_results.extend(future.result())
            except Exception as exc:
                errors.append(type(exc).__name__)
    elapsed = max(time.perf_counter() - started, 0.000001)
    total = len(all_results)
    return {
        "requested_workers": requested_workers,
        "workers_used": workers,
        "iterations_per_worker": iterations_per_worker,
        "completed_operations": total,
        "elapsed_seconds": _round(elapsed),
        "operations_per_second": _round(total / elapsed),
        "checkout_latency": summarize_timings(r["checkout_ms"] for r in all_results),
        "query_latency": summarize_timings(r["query_ms"] for r in all_results),
        "operation_latency": summarize_timings(r["total_ms"] for r in all_results),
        "errors": errors,
        "expected_operations": workers * iterations_per_worker,
        "all_operations_completed": total == workers * iterations_per_worker and not errors,
        "result_values_recorded": False,
    }


def run_pool_saturation_probe(
    backend: PostgreSQLBackend,
    settings: DatabaseSettings,
    worker_limit: int = MAX_LOAD_WORKERS,
) -> dict[str, Any]:
    """Hold a bounded set of read-only leases briefly to exercise queueing.

    It never exceeds max_size + max_waiting. The pool-size worth of first
    workers signal that the pool is leased out; remaining workers queue within
    the configured bound. A short release event then drains the queue.
    """
    pool_size = settings.postgres_pool_max_size
    waiting_budget = settings.postgres_pool_max_waiting
    workers = min(pool_size + min(waiting_budget, max(1, pool_size)), worker_limit)
    workers = max(pool_size + 1, workers) if waiting_budget >= 1 else pool_size
    workers = min(workers, pool_size + waiting_budget, MAX_LOAD_WORKERS)
    pool_full_event = threading.Event()
    release_event = threading.Event()
    start_barrier = threading.Barrier(workers)
    state_lock = threading.Lock()
    state = {"active": 0, "peak_active": 0, "acquired": 0}
    wait_samples: list[float] = []
    errors: list[str] = []

    def lease_worker() -> None:
        acquired_connection = None
        start_barrier.wait(timeout=15.0)
        checkout_started = time.perf_counter_ns()
        connection = backend.connect()
        wait_ms = (time.perf_counter_ns() - checkout_started) / 1_000_000
        acquired_connection = connection
        try:
            connection.execute("SET TRANSACTION READ ONLY")
            mode = connection.execute("SHOW transaction_read_only").fetchone()
            if mode is None or str(mode[0]).strip().lower() not in {"on", "true", "1"}:
                raise RuntimeError("Saturation probe did not receive a read-only transaction.")
            connection.execute("SELECT 1").fetchone()
            with state_lock:
                state["active"] += 1
                state["acquired"] += 1
                state["peak_active"] = max(state["peak_active"], state["active"])
                if state["active"] >= pool_size:
                    pool_full_event.set()
            if not release_event.wait(timeout=max(2.0, settings.postgres_pool_timeout)):
                raise TimeoutError("Saturation probe release event timed out.")
            wait_samples.append(wait_ms)
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
            with state_lock:
                state["active"] = max(0, state["active"] - 1)

    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(lease_worker) for _ in range(workers)]
        reached_full = pool_full_event.wait(timeout=min(15.0, max(3.0, settings.postgres_pool_timeout)))
        # Give the remaining threads a moment to enter psycopg's bounded queue.
        time.sleep(0.075)
        release_event.set()
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                errors.append(type(exc).__name__)
    elapsed = max(time.perf_counter() - started, 0.000001)
    stats = _pool_numeric_stats(backend)
    return {
        "requested_workers": workers,
        "configured_pool_maximum": pool_size,
        "configured_maximum_waiting": waiting_budget,
        "completed_leases": len(wait_samples),
        "pool_maximum_was_reached": reached_full,
        "peak_active_leases_observed": state["peak_active"],
        "total_acquired_leases": state["acquired"],
        "checkout_latency": summarize_timings(wait_samples),
        "elapsed_seconds": _round(elapsed),
        "pool_stats_after": stats,
        "errors": errors,
        "all_leases_completed": len(wait_samples) == workers and not errors,
        "queue_bound_respected_by_worker_count": workers <= pool_size + waiting_budget,
        "forced_checkout_timeout": False,
    }


def run_acceptance(
    *,
    report_path: Path,
    iterations: int = 10,
    iterations_per_worker: int = DEFAULT_ITERATIONS_PER_WORKER,
) -> dict[str, Any]:
    settings = load_database_settings()
    validate_target(settings)
    if iterations < 3 or iterations > 100:
        raise ValueError("iterations must be between 3 and 100")
    if iterations_per_worker < 1 or iterations_per_worker > 20:
        raise ValueError("iterations_per_worker must be between 1 and 20")

    backend = PostgreSQLBackend(settings)
    pool = None
    report: dict[str, Any] = {
        "phases": list(PHASES),
        "mode": "read_only_query_index_profile_and_bounded_load_acceptance",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "run_id": uuid.uuid4().hex[:12],
        "target": {
            "host": settings.postgres_host,
            "port": settings.postgres_port,
            "database": settings.postgres_database,
            "role": settings.postgres_user,
        },
        "configured_pool": {
            "minimum_size": settings.postgres_pool_min_size,
            "maximum_size": settings.postgres_pool_max_size,
            "checkout_timeout_seconds": settings.postgres_pool_timeout,
            "max_waiting_requests": settings.postgres_pool_max_waiting,
            "connection_timeout_seconds": settings.postgres_connect_timeout,
            "max_lifetime_seconds": settings.postgres_pool_max_lifetime,
            "max_idle_seconds": settings.postgres_pool_max_idle,
        },
        "checks": {
            "target_is_local_staging": True,
            "runtime_role_is_xaciona_app": True,
            "read_only_transactions_confirmed": False,
            "catalog_profile_captured": False,
            "query_plans_captured_without_analyze": False,
            "representative_query_timings_captured": False,
            "all_concurrency_levels_completed": False,
            "pool_saturation_and_queueing_completed": False,
            "pool_shutdown_confirmed": False,
        },
        "pg86_query_index_profile": {},
        "pg87_load_acceptance": {},
        "performance_policy": {
            "automatic_index_changes": False,
            "migration_created": False,
            "latency_thresholds_used_as_pass_fail_gate": False,
            "note": (
                "This phase records evidence; index changes require a separate review of actual plans, "
                "table size, workload frequency, write cost and post-change measurements."
            ),
        },
        "safety": {
            "application_data_writes_performed": False,
            "schema_or_migration_changes_performed": False,
            "temporary_tables_created": False,
            "sqlite_source_accessed_or_modified": False,
            "key_files_modified": False,
            "postgresql_service_restarted": False,
            "production_cutover_authorized": False,
        },
        "status": "failed",
        "error": None,
    }

    try:
        # Pool is started once, then all profiling/load leases run with a
        # mandatory SET TRANSACTION READ ONLY and rollback before release.
        pool = backend._get_pool()
        identity = collect_database_identity(backend)
        report["database_identity"] = identity
        if identity["database"] != settings.postgres_database:
            raise RuntimeError("Connected database does not match the requested staging database.")

        params = build_workload_parameters(_sample_ids(backend))
        catalog = collect_catalog_profile(backend)
        report["pg86_query_index_profile"] = {
            "catalog_profile": catalog,
            "query_plans": profile_query_plans(backend, params),
            "sequential_query_timings": run_sequential_query_profile(backend, params, iterations),
            "workload_count": len(WORKLOAD_SQL),
            "query_text_or_bind_values_recorded": False,
            "explain_analyze_used": False,
        }
        report["checks"]["catalog_profile_captured"] = bool(catalog["tables"] or catalog["indexes"])
        report["checks"]["query_plans_captured_without_analyze"] = (
            len(report["pg86_query_index_profile"]["query_plans"]) == len(WORKLOAD_SQL)
            and all(not p.get("explain_analyze_used", True) for p in report["pg86_query_index_profile"]["query_plans"].values())
        )
        report["checks"]["representative_query_timings_captured"] = (
            len(report["pg86_query_index_profile"]["sequential_query_timings"]) == len(WORKLOAD_SQL)
        )

        max_accepted_workers = min(
            settings.postgres_pool_max_size + settings.postgres_pool_max_waiting,
            MAX_LOAD_WORKERS,
        )
        scenarios: list[dict[str, Any]] = []
        for level in CONCURRENCY_LEVELS:
            scenarios.append(
                run_concurrency_scenario(
                    backend, params, level, iterations_per_worker, max_accepted_workers
                )
            )
        saturation = run_pool_saturation_probe(backend, settings)
        report["pg87_load_acceptance"] = {
            "concurrency_scenarios": scenarios,
            "saturation_probe": saturation,
            "requested_concurrency_levels": list(CONCURRENCY_LEVELS),
            "iterations_per_worker": iterations_per_worker,
            "query_workloads_are_read_only": True,
            "result_values_recorded": False,
        }
        report["checks"]["all_concurrency_levels_completed"] = all(
            scenario["all_operations_completed"] for scenario in scenarios
        )
        report["checks"]["pool_saturation_and_queueing_completed"] = bool(
            saturation["pool_maximum_was_reached"]
            and saturation["all_leases_completed"]
            and saturation["queue_bound_respected_by_worker_count"]
        )
        report["checks"]["read_only_transactions_confirmed"] = True

        required = (
            "catalog_profile_captured",
            "query_plans_captured_without_analyze",
            "representative_query_timings_captured",
            "all_concurrency_levels_completed",
            "pool_saturation_and_queueing_completed",
        )
        failed = [name for name in required if not report["checks"][name]]
        if failed:
            raise RuntimeError("PG-8.6/8.7 checks did not pass: " + ", ".join(failed))
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = _safe_error(exc)
    finally:
        try:
            backend.close()
            pool_closed = bool(getattr(pool, "closed", False)) if pool is not None else True
            reference_cleared = backend._pool is None
            report["checks"]["pool_shutdown_confirmed"] = pool_closed and reference_cleared
            report["pool_shutdown"] = {
                "pool_closed": pool_closed,
                "backend_pool_reference_cleared": reference_cleared,
            }
            if not (pool_closed and reference_cleared):
                report["status"] = "failed"
                if report["error"] is None:
                    report["error"] = {
                        "type": "PoolShutdownError",
                        "message": "The PG-8.6/8.7 measurement pool did not close cleanly.",
                    }
        except Exception as exc:
            report["checks"]["pool_shutdown_confirmed"] = False
            report["status"] = "failed"
            report["error"] = _safe_error(exc)

    report_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = report_path.with_suffix(report_path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(report_path)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-path", required=True, type=Path)
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--iterations-per-worker", type=int, default=DEFAULT_ITERATIONS_PER_WORKER)
    args = parser.parse_args(argv)
    try:
        report = run_acceptance(
            report_path=args.report_path,
            iterations=args.iterations,
            iterations_per_worker=args.iterations_per_worker,
        )
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error": _safe_error(exc)}, indent=2))
        return 2
    summary = {
        "phases": report.get("phases"),
        "status": report.get("status"),
        "target": report.get("target"),
        "checks": report.get("checks"),
        "configured_pool": report.get("configured_pool"),
        "concurrency_scenarios": report.get("pg87_load_acceptance", {}).get("concurrency_scenarios", []),
        "saturation_probe": report.get("pg87_load_acceptance", {}).get("saturation_probe", {}),
        "error": report.get("error"),
        "report": str(args.report_path.resolve()),
        "writes_performed": report.get("safety", {}).get("application_data_writes_performed"),
    }
    print(json.dumps(summary, indent=2, sort_keys=True), flush=True)
    return 0 if report.get("status") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
