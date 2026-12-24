from __future__ import annotations

from pathlib import Path

import pytest

from tools.database_migration.pg7_rate_limit_reconcile import (
    PG73ReconciliationError,
    _validate_marker_progress,
    classify_bucket_drift,
)


def _bucket(scope: str, key_hash: str, *, updated_at: int, blocked_until: int = 0,
            tokens: float = 1.0, window_started_at: int = 10, counter: int = 0,
            consecutive_failures: int = 0, penalty_level: int = 0):
    return (scope, key_hash, tokens, updated_at, window_started_at, counter,
            consecutive_failures, blocked_until, penalty_level)


def test_reconcile_allows_only_expired_target_only_rows():
    now = 2_000_000_000
    cleanup = now - 100
    source = {
        ("login", "a" * 64): _bucket("login", "a" * 64, updated_at=cleanup),
    }
    target = dict(source)
    target[("login", "b" * 64)] = _bucket(
        "login", "b" * 64, updated_at=cleanup - 8 * 86400
    )
    target[("session", "c" * 64)] = _bucket(
        "session", "c" * 64, updated_at=cleanup - 9 * 86400
    )

    result = classify_bucket_drift(source, target, cleanup_timestamp=cleanup, now=now)

    assert result["source_only_records"] == 0
    assert result["target_only_records"] == 2
    assert result["target_only_expired_records"] == 2
    assert result["target_only_not_expired_records"] == 0
    assert len(result["delete_candidates"]) == 2


def test_reconcile_refuses_nonexpired_target_only_rows():
    now = 2_000_000_000
    cleanup = now
    source = {}
    target = {
        ("login", "b" * 64): _bucket("login", "b" * 64, updated_at=cleanup - 2 * 86400)
    }
    with pytest.raises(PG73ReconciliationError, match="not safely expired"):
        classify_bucket_drift(source, target, cleanup_timestamp=cleanup, now=now)


def test_reconcile_refuses_active_cooldown_even_when_bucket_is_old():
    now = 2_000_000_000
    cleanup = now
    source = {}
    target = {
        ("login", "b" * 64): _bucket(
            "login", "b" * 64, updated_at=cleanup - 10 * 86400,
            blocked_until=now + 600,
        )
    }
    with pytest.raises(PG73ReconciliationError, match="not safely expired|active cooldown"):
        classify_bucket_drift(source, target, cleanup_timestamp=cleanup, now=now)


def test_reconcile_refuses_source_only_rows():
    now = 2_000_000_000
    cleanup = now
    source = {
        ("login", "a" * 64): _bucket("login", "a" * 64, updated_at=cleanup)
    }
    with pytest.raises(PG73ReconciliationError, match="missing from the accepted PostgreSQL"):
        classify_bucket_drift(source, {}, cleanup_timestamp=cleanup, now=now)


def test_reconcile_refuses_changed_shared_rows():
    now = 2_000_000_000
    cleanup = now
    key = ("login", "a" * 64)
    source = {key: _bucket("login", "a" * 64, updated_at=cleanup, tokens=1.0)}
    target = {key: _bucket("login", "a" * 64, updated_at=cleanup, tokens=0.5)}
    with pytest.raises(PG73ReconciliationError, match="different values"):
        classify_bucket_drift(source, target, cleanup_timestamp=cleanup, now=now)


def test_reconcile_is_bounded():
    now = 2_000_000_000
    cleanup = now
    target = {
        ("login", f"{i:064x}"): _bucket("login", f"{i:064x}", updated_at=cleanup - 10 * 86400)
        for i in range(1, 4)
    }
    with pytest.raises(PG73ReconciliationError, match="bounded reconciliation limit"):
        classify_bucket_drift({}, target, cleanup_timestamp=cleanup, now=now, max_delete_rows=2)


def test_cleanup_marker_must_move_forward():
    _validate_marker_progress(("rate_limit_last_cleanup_at", "200", 200, None),
                              ("rate_limit_last_cleanup_at", "100", 100, None))
    with pytest.raises(PG73ReconciliationError, match="moved backwards"):
        _validate_marker_progress(("rate_limit_last_cleanup_at", "99", 99, None),
                                  ("rate_limit_last_cleanup_at", "100", 100, None))
