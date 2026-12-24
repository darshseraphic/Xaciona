from __future__ import annotations

from pathlib import Path

import pytest

from tools.database_migration.pg7_key_provision import (
    PG72ProvisionError, _write_new_file_atomic, _safe_key,
)


def test_atomic_copy_creates_file_and_is_idempotent(tmp_path):
    target = tmp_path / "audit.key"
    payload = b"a" * 32
    _write_new_file_atomic(target, payload)
    assert target.read_bytes() == payload
    _write_new_file_atomic(target, payload)
    assert target.read_bytes() == payload


def test_atomic_copy_refuses_to_overwrite_conflicting_key(tmp_path):
    target = tmp_path / "audit.key"
    target.write_bytes(b"b" * 32)
    with pytest.raises(PG72ProvisionError, match="Refusing to overwrite"):
        _write_new_file_atomic(target, b"a" * 32)
    assert target.read_bytes() == b"b" * 32


def test_safe_key_rejects_wrong_size(tmp_path):
    target = tmp_path / "audit.key"
    target.write_bytes(b"x" * 31)
    with pytest.raises(PG72ProvisionError, match="invalid format"):
        _safe_key(target, 32)


def test_safe_key_rejects_symlink(tmp_path):
    real = tmp_path / "real.key"
    real.write_bytes(b"x" * 32)
    link = tmp_path / "audit.key"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not available on this host.")
    with pytest.raises(PG72ProvisionError, match="symbolic link"):
        _safe_key(link, 32)
