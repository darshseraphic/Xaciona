from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = PROJECT_ROOT / "scripts" / "database" / "pg8_performance_baseline.py"
SPEC = importlib.util.spec_from_file_location("pg8_performance_baseline", MODULE_PATH)
assert SPEC and SPEC.loader
pg8 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pg8)


def test_percentile_interpolates_and_handles_single_sample():
    assert pg8.percentile([10, 20, 30, 40], 0.50) == 25
    assert pg8.percentile([10], 0.99) == 10
    assert pg8.percentile([], 0.50) is None


def test_percentile_rejects_invalid_quantile():
    with pytest.raises(ValueError, match="quantile"):
        pg8.percentile([1, 2], 1.1)


def test_timing_summary_has_expected_percentiles():
    summary = pg8.summarize_timings([1, 2, 3, 4, 5])
    assert summary["samples"] == 5
    assert summary["min_ms"] == 1.0
    assert summary["p50_ms"] == 3.0
    assert summary["max_ms"] == 5.0


def test_empty_timing_summary_is_explicit():
    summary = pg8.summarize_timings([])
    assert summary["samples"] == 0
    assert summary["p95_ms"] is None


def test_pool_stats_keep_only_scalar_numeric_values():
    result = pg8.numeric_pool_stats({
        "pool_size": 4,
        "pool_available": 2,
        "name": "sensitive-not-needed",
        "nested": {"count": 3},
        "ratio": 1.5,
        "flag": True,
    })
    assert result == {
        "pool_size": 4,
        "pool_available": 2,
        "ratio": 1.5,
        "flag": True,
    }


def test_plan_summary_drops_unapproved_fields():
    plan = [{"Plan": {
        "Node Type": "Index Scan",
        "Relation Name": "users",
        "Index Name": "users_pkey",
        "Total Cost": 2.5,
        "Actual Rows": 999,
        "Output": ["password_hash"],
        "Plans": [{"Node Type": "Index Only Scan", "Index Name": "messages_pkey"}],
    }}]
    result = pg8._plan_nodes(plan)
    assert result == [
        {"node_type": "Index Scan", "relation_name": "users", "index_name": "users_pkey", "total_cost": 2.5},
        {"node_type": "Index Only Scan", "index_name": "messages_pkey"},
    ]
    assert "password_hash" not in str(result)
    assert "actual_rows" not in str(result)


def test_error_sanitization_redacts_secret_assignments():
    result = pg8._safe_error(RuntimeError("database password=supersecret token=abc123 failed"))
    assert "supersecret" not in result["message"]
    assert "abc123" not in result["message"]


def test_probe_definitions_are_read_only_selects():
    for sql, _table in pg8.READ_PROBES.values():
        assert sql.lstrip().upper().startswith("SELECT ")
    for sql, _table in pg8.PLAN_PROBES.values():
        assert sql.lstrip().upper().startswith("SELECT ")


def test_baseline_refuses_production_database_before_connecting(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(pg8, "load_database_settings", lambda: SimpleNamespace(
        backend="postgresql", postgres_user="xaciona_app",
        postgres_database="xaciona", postgres_host="127.0.0.1",
        postgres_pool_min_size=2, postgres_pool_max_size=10,
        postgres_pool_timeout=10.0,
    ))
    class NeverBackend:
        def __init__(self, settings):
            pytest.fail("Backend must not be constructed for a production database")
    monkeypatch.setattr(pg8, "PostgreSQLBackend", NeverBackend)
    with pytest.raises(RuntimeError, match="dedicated.*staging"):
        pg8.build_baseline()


def test_configured_pool_snapshot_uses_resolved_settings():
    from types import SimpleNamespace

    settings = SimpleNamespace(
        postgres_pool_min_size=3,
        postgres_pool_max_size=12,
        postgres_pool_timeout=7.5,
        postgres_pool_max_waiting=19,
        postgres_connect_timeout=17,
        postgres_pool_reconnect_timeout=42.5,
        postgres_pool_close_timeout=8.5,
    )
    assert pg8._configured_pool_snapshot(settings) == {
        "minimum_size": 3,
        "maximum_size": 12,
        "checkout_timeout_seconds": 7.5,
        "max_waiting_requests": 19,
        "connection_timeout_seconds": 17,
        "reconnect_timeout_seconds": 42.5,
        "close_timeout_seconds": 8.5,
    }
