from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = PROJECT_ROOT / "scripts" / "database"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pg8_query_index_load_acceptance as pg8  # noqa: E402
from app.database.config import DATABASE_SETTINGS  # noqa: E402


def _staging_settings(**changes):
    base = replace(
        DATABASE_SETTINGS,
        backend="postgresql",
        postgres_host="127.0.0.1",
        postgres_database="xaciona_pg42_test",
        postgres_user="xaciona_app",
        postgres_password="test-only-secret",
    )
    return replace(base, **changes)


def test_target_validation_accepts_local_staging_only():
    pg8.validate_target(_staging_settings())


@pytest.mark.parametrize(
    "changes",
    [
        {"backend": "sqlite"},
        {"postgres_host": "db.example.com"},
        {"postgres_database": "xaciona"},
        {"postgres_database": "xaciona_pg42"},
        {"postgres_user": "xaciona_migrator"},
    ],
)
def test_target_validation_rejects_non_staging_or_elevated_target(changes):
    with pytest.raises(RuntimeError):
        pg8.validate_target(_staging_settings(**changes))


def test_every_profile_workload_is_select_only_and_schema_qualified():
    assert pg8.WORKLOAD_SQL
    for sql in pg8.WORKLOAD_SQL.values():
        normalized = sql.lstrip().upper()
        assert normalized.startswith("SELECT ")
        assert "XACIONA." in normalized
        assert not any(token in normalized for token in ("INSERT ", "UPDATE ", "DELETE ", "CREATE ", "ALTER ", "DROP "))


def test_workload_parameters_use_only_synthetic_tokens_and_scalar_ids():
    params = pg8.build_workload_parameters({"user_id": 8, "group_id": 9, "poll_id": 10}, now_epoch=123)
    assert params["session_token_resolution"][0] == "__xaciona_pg8_nonexistent_probe_token_hash__"
    assert params["rate_limit_bucket_lookup"][1] == "__xaciona_pg8_probe_key_hash__"
    assert params["active_user_sessions"] == (8, 123, 20)
    assert params["message_history_page"] == (9, 2**62, 123, 8, 30)
    assert all(len(values) > 0 for values in params.values())


def test_plan_sanitizer_keeps_estimates_and_drops_runtime_or_filter_text():
    result = pg8._sanitize_plan([
        {
            "Plan": {
                "Node Type": "Index Scan",
                "Relation Name": "sessions",
                "Index Name": "idx_sessions_user_expiry",
                "Startup Cost": 0.1,
                "Total Cost": 8.4,
                "Plan Rows": 4,
                "Plan Width": 8,
                "Actual Rows": 12,
                "Actual Total Time": 0.5,
                "Filter": "token_hash = 'do-not-report'",
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Relation Name": "users",
                        "Filter": "username = 'private'",
                    }
                ],
            },
            "Planning Time": 0.1,
        }
    ])
    assert result["index_names"] == ["idx_sessions_user_expiry"]
    assert result["sequential_scan_relations"] == ["users"]
    serialized = str(result)
    assert "do-not-report" not in serialized
    assert "private" not in serialized
    assert "actual_total_time" not in serialized
    assert result["explain_analyze_used"] is False


def test_percentile_and_empty_timing_summary():
    assert pg8.percentile([1, 2, 3, 4, 5], 0.50) == 3
    assert pg8.summarize_timings([])["samples"] == 0
    assert pg8.summarize_timings([1, 2, 3])["p95_ms"] is not None


def test_readonly_connection_confirms_transaction_and_releases_lease():
    calls = []

    class Cursor:
        def __init__(self, value=None):
            self.value = value

        def fetchone(self):
            return self.value

    class Connection:
        def execute(self, sql, params=()):
            calls.append(sql)
            if sql == "SHOW transaction_read_only":
                return Cursor(("on",))
            return Cursor((1,))

        def rollback(self):
            calls.append("ROLLBACK")

        def close(self):
            calls.append("CLOSE")

        def discard(self):
            calls.append("DISCARD")

    class Backend:
        def connect(self):
            calls.append("CONNECT")
            return Connection()

    with pg8.readonly_connection(Backend()):
        calls.append("BODY")

    assert calls == [
        "CONNECT",
        "SET TRANSACTION READ ONLY",
        "SHOW transaction_read_only",
        "BODY",
        "ROLLBACK",
        "CLOSE",
    ]


def test_readonly_connection_rejects_unconfirmed_readonly_mode_and_cleans_up():
    calls = []

    class Cursor:
        def fetchone(self):
            return ("off",)

    class Connection:
        def execute(self, sql, params=()):
            calls.append(sql)
            return Cursor()

        def rollback(self):
            calls.append("ROLLBACK")

        def close(self):
            calls.append("CLOSE")

        def discard(self):
            calls.append("DISCARD")

    class Backend:
        def connect(self):
            return Connection()

    with pytest.raises(RuntimeError, match="read-only"):
        with pg8.readonly_connection(Backend()):
            pytest.fail("read-only transaction should not have been entered")
    assert "ROLLBACK" in calls
    assert "CLOSE" in calls


def test_numeric_pool_stats_excludes_boolean_and_non_numeric_values(monkeypatch):
    class Backend:
        def pool_diagnostics(self):
            return {"pool_stats": {"pool_size": 5, "pool_available": 3, "enabled": True, "note": "x"}}

    values = pg8._pool_numeric_stats(Backend())
    assert values == {"pool_size": 5, "pool_available": 3}


def test_phase_constants_match_roadmap():
    assert pg8.PHASES == ("PG-8.6", "PG-8.7")
    assert pg8.CONCURRENCY_LEVELS == (1, 4, 8, 16)
