from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools.database_migration.pg7_key_provision import (
    PG72ProvisionError,
    _quarantine_then_write_atomic,
    _validate_stale_rate_limit_candidate,
)


def _stale_file(path: Path, old: bytes = b"x" * 32) -> bytes:
    path.write_bytes(old)
    stale = datetime.now(timezone.utc) - timedelta(days=3)
    import os
    os.utime(path, (stale.timestamp(), stale.timestamp()))
    return old


def _evidence(**overrides):
    data = {
        "marker_apply_report": {"generated_at": datetime.now(timezone.utc).isoformat()},
        "target_state": {"rate_limit_bucket_rows": 0, "security_event_rows": 0},
        "operator_opt_in": True,
        "staging_acl_verified": True,
        "staging_process_quiescence_verified": True,
    }
    data.update(overrides)
    return data


def test_stale_candidate_is_accepted_only_with_all_evidence(tmp_path):
    target = tmp_path / "rate_limit.key"
    old = _stale_file(target)
    result = _validate_stale_rate_limit_candidate(
        target, source_key=b"s" * 32, **_evidence()
    )
    assert result == old


@pytest.mark.parametrize(
    "override",
    [
        {"operator_opt_in": False},
        {"staging_acl_verified": False},
        {"staging_process_quiescence_verified": False},
        {"target_state": {"rate_limit_bucket_rows": 1, "security_event_rows": 0}},
        {"target_state": {"rate_limit_bucket_rows": 0, "security_event_rows": 1}},
    ],
)
def test_stale_candidate_blocks_when_any_safety_precondition_fails(tmp_path, override):
    target = tmp_path / "rate_limit.key"
    _stale_file(target)
    with pytest.raises(PG72ProvisionError):
        _validate_stale_rate_limit_candidate(
            target, source_key=b"s" * 32, **_evidence(**override)
        )


def test_stale_candidate_blocks_if_created_after_marker_bootstrap(tmp_path):
    target = tmp_path / "rate_limit.key"
    target.write_bytes(b"x" * 32)
    now = datetime.now(timezone.utc)
    import os
    os.utime(target, (now.timestamp(), now.timestamp()))
    with pytest.raises(PG72ProvisionError, match="not older"):
        _validate_stale_rate_limit_candidate(
            target,
            source_key=b"s" * 32,
            marker_apply_report={"generated_at": (now - timedelta(seconds=10)).isoformat()},
            target_state={"rate_limit_bucket_rows": 0, "security_event_rows": 0},
            operator_opt_in=True,
            staging_acl_verified=True,
            staging_process_quiescence_verified=True,
        )


def test_quarantine_preserves_old_key_and_installs_exact_source_key(tmp_path):
    destination = tmp_path / "rate_limit.key"
    quarantine = tmp_path / ".pg7-key-quarantine"
    quarantine.mkdir()
    old = _stale_file(destination, b"o" * 32)
    original = b"n" * 32

    artifact = _quarantine_then_write_atomic(destination, original, quarantine, old)

    assert destination.read_bytes() == original
    assert (quarantine / artifact).read_bytes() == old
    assert artifact.startswith("rate_limit.key.stale-")
    assert artifact.endswith(".quarantined")


def test_quarantine_refuses_key_changed_after_dry_run(tmp_path):
    destination = tmp_path / "rate_limit.key"
    quarantine = tmp_path / ".pg7-key-quarantine"
    quarantine.mkdir()
    _stale_file(destination, b"a" * 32)

    with pytest.raises(PG72ProvisionError, match="changed after dry-run"):
        _quarantine_then_write_atomic(destination, b"n" * 32, quarantine, b"b" * 32)

    assert destination.read_bytes() == b"a" * 32
    assert list(quarantine.iterdir()) == []


def test_quarantine_refuses_missing_or_reparse_like_quarantine_path(tmp_path):
    destination = tmp_path / "rate_limit.key"
    _stale_file(destination)
    missing = tmp_path / "missing-quarantine"

    with pytest.raises(PG72ProvisionError, match="directory is missing"):
        _quarantine_then_write_atomic(destination, b"s" * 32, missing, b"x" * 32)

    assert destination.read_bytes() == b"x" * 32


def test_quarantine_rejects_symlink_directory(tmp_path):
    destination = tmp_path / "rate_limit.key"
    _stale_file(destination)
    real_dir = tmp_path / "real-quarantine"
    real_dir.mkdir()
    link = tmp_path / ".pg7-key-quarantine"
    link.symlink_to(real_dir, target_is_directory=True)

    with pytest.raises(PG72ProvisionError, match="reparse point"):
        _quarantine_then_write_atomic(destination, b"s" * 32, link, b"x" * 32)

    assert destination.read_bytes() == b"x" * 32
    assert list(real_dir.iterdir()) == []


def test_quarantine_rolls_back_old_key_if_install_rename_fails(tmp_path, monkeypatch):
    import tools.database_migration.pg7_key_provision as module

    destination = tmp_path / "rate_limit.key"
    quarantine = tmp_path / ".pg7-key-quarantine"
    quarantine.mkdir()
    old = _stale_file(destination, b"o" * 32)
    original_rename = module.os.rename
    calls = {"count": 0}

    def fail_second_rename(src, dst):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("simulated destination rename failure")
        return original_rename(src, dst)

    monkeypatch.setattr(module.os, "rename", fail_second_rename)
    with pytest.raises(PG72ProvisionError, match="Could not safely quarantine"):
        _quarantine_then_write_atomic(destination, b"n" * 32, quarantine, old)

    assert destination.read_bytes() == old
    assert list(quarantine.iterdir()) == []
