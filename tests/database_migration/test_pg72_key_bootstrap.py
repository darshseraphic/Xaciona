from __future__ import annotations

import hashlib
import hmac

import pytest

from tools.database_migration.pg7_key_bootstrap import (
    PG72Error,
    SourceMarker,
    _plan,
    _marker_verification_result,
)


def marker(value: str, key: str) -> SourceMarker:
    return SourceMarker(key=key, value=value, updated_at=1234567890)


def rows(*, audit=None, rate=None, bootstrap="1"):
    return {
        "audit_key_check": audit,
        "rate_limit_key_check": rate,
        "bootstrap_completed": {"key": "bootstrap_completed", "value": bootstrap, "updated_at": 10},
    }


def test_plan_inserts_only_missing_key_markers_and_preserves_bootstrap():
    source = {
        "audit": marker("a" * 64, "audit_key_check"),
        "rate_limit": marker("b" * 64, "rate_limit_key_check"),
    }
    result = _plan(source, marker("1", "bootstrap_completed"), rows())
    assert result == {
        "bootstrap_completed": "preserved_and_value_matches_source",
        "audit_key_check": "insert_verified_source_marker",
        "rate_limit_key_check": "insert_verified_source_marker",
    }


def test_plan_is_idempotent_when_markers_already_match():
    source = {
        "audit": marker("a" * 64, "audit_key_check"),
        "rate_limit": marker("b" * 64, "rate_limit_key_check"),
    }
    target = rows(
        audit={"key": "audit_key_check", "value": "a" * 64, "updated_at": 20},
        rate={"key": "rate_limit_key_check", "value": "b" * 64, "updated_at": 30},
    )
    result = _plan(source, marker("1", "bootstrap_completed"), target)
    assert result["audit_key_check"] == "already_present_and_verified"
    assert result["rate_limit_key_check"] == "already_present_and_verified"


def test_plan_refuses_to_overwrite_mismatched_audit_marker():
    source = {
        "audit": marker("a" * 64, "audit_key_check"),
        "rate_limit": marker("b" * 64, "rate_limit_key_check"),
    }
    target = rows(audit={"key": "audit_key_check", "value": "c" * 64, "updated_at": 20})
    with pytest.raises(PG72Error, match="refusing to overwrite"):
        _plan(source, marker("1", "bootstrap_completed"), target)


def test_plan_refuses_to_overwrite_mismatched_rate_limit_marker():
    source = {
        "audit": marker("a" * 64, "audit_key_check"),
        "rate_limit": marker("b" * 64, "rate_limit_key_check"),
    }
    target = rows(rate={"key": "rate_limit_key_check", "value": "c" * 64, "updated_at": 20})
    with pytest.raises(PG72Error, match="refusing to overwrite"):
        _plan(source, marker("1", "bootstrap_completed"), target)


def test_plan_requires_existing_bootstrap_completed_marker():
    source = {
        "audit": marker("a" * 64, "audit_key_check"),
        "rate_limit": marker("b" * 64, "rate_limit_key_check"),
    }
    target = rows()
    target["bootstrap_completed"] = None
    with pytest.raises(PG72Error, match="will not recreate it"):
        _plan(source, marker("1", "bootstrap_completed"), target)


def test_plan_refuses_bootstrap_completed_value_mismatch():
    source = {
        "audit": marker("a" * 64, "audit_key_check"),
        "rate_limit": marker("b" * 64, "rate_limit_key_check"),
    }
    with pytest.raises(PG72Error, match="differs from SQLite"):
        _plan(source, marker("1", "bootstrap_completed"), rows(bootstrap="0"))


def test_integrity_marker_domains_are_distinct():
    key = b"k" * 32
    audit = hmac.new(key, b"xaciona-audit-key-integrity-v1", hashlib.sha256).hexdigest()
    rate = hmac.new(key, b"xaciona-rate-limit-key-integrity-v1", hashlib.sha256).hexdigest()
    assert len(audit) == 64 and len(rate) == 64
    assert audit != rate


def test_dry_run_reports_missing_marker_as_planned_insert():
    expected = marker("a" * 64, "audit_key_check")
    assert _marker_verification_result(
        None, expected, allow_missing_as_planned=True
    ) == "planned_insert"


def test_apply_or_verify_requires_missing_marker_to_exist():
    expected = marker("a" * 64, "audit_key_check")
    assert _marker_verification_result(
        None, expected, allow_missing_as_planned=False
    ) == "missing_or_mismatch"


def test_existing_marker_must_match_expected_value():
    expected = marker("a" * 64, "audit_key_check")
    matching = {"key": "audit_key_check", "value": "a" * 64}
    conflicting = {"key": "audit_key_check", "value": "b" * 64}
    assert _marker_verification_result(
        matching, expected, allow_missing_as_planned=True
    ) == "verified"
    assert _marker_verification_result(
        conflicting, expected, allow_missing_as_planned=True
    ) == "missing_or_mismatch"
