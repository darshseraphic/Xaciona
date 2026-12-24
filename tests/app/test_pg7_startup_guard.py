from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.pg7_startup_guard import (
    DESCRIPTOR_NAME, READY_NAME, assert_pg7_audit_chain_ready, release_marker_payload,
)

TARGET = "xaciona_pg42_test"
AUDIT_KEY = b"a" * 32


def _core(data_dir: Path, backend: str):
    return SimpleNamespace(DATA_DIR=data_dir, get_database_backend=lambda: SimpleNamespace(name=backend))


def _descriptor(data_dir: Path) -> None:
    (data_dir / DESCRIPTOR_NAME).write_text(json.dumps({
        "format_version": 1, "managed_by": "PG-7.2-key-provisioning",
        "target_database": TARGET, "audit_chain_state": "pending_pg7_5",
    }), encoding="utf-8")


def _valid_report() -> dict:
    return {
        "phase": "PG-7.5", "mode": "verify_only", "status": "passed",
        "target": {"database": TARGET}, "audit_chain": {"status": "verified"},
        "sqlite_source_modified": False, "production_cutover_authorized": False,
    }


def test_sqlite_startup_is_unaffected_when_pg7_descriptor_exists(tmp_path):
    (tmp_path / DESCRIPTOR_NAME).write_text("not relevant to sqlite", encoding="utf-8")
    assert_pg7_audit_chain_ready(_core(tmp_path, "sqlite"))


def test_postgresql_staging_startup_is_blocked_until_pg75(tmp_path):
    _descriptor(tmp_path)
    with pytest.raises(RuntimeError, match="PG-7.5"):
        assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))


def test_postgresql_staging_startup_accepts_only_authenticated_matching_marker(tmp_path):
    _descriptor(tmp_path)
    (tmp_path / "audit.key").write_bytes(AUDIT_KEY)
    marker = release_marker_payload(target_database=TARGET, verification_report=_valid_report(), audit_key=AUDIT_KEY)
    (tmp_path / READY_NAME).write_bytes(marker)
    assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))


def test_postgresql_staging_startup_rejects_unsigned_marker(tmp_path):
    _descriptor(tmp_path)
    (tmp_path / "audit.key").write_bytes(AUDIT_KEY)
    (tmp_path / READY_NAME).write_text(json.dumps({
        "format_version": 1, "phase": "PG-7.5", "status": "verified",
        "target_database": TARGET, "audit_chain_status": "verified",
    }), encoding="utf-8")
    with pytest.raises(RuntimeError, match="signature"):
        assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))


def test_postgresql_staging_startup_rejects_tampered_or_wrong_key_marker(tmp_path):
    _descriptor(tmp_path)
    (tmp_path / "audit.key").write_bytes(AUDIT_KEY)
    marker = json.loads(release_marker_payload(
        target_database=TARGET, verification_report=_valid_report(), audit_key=AUDIT_KEY,
    ))
    marker["target_database"] = "xaciona_pg42_other"
    (tmp_path / READY_NAME).write_text(json.dumps(marker), encoding="utf-8")
    with pytest.raises(RuntimeError, match="does not match"):
        assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))


def test_postgresql_staging_startup_rejects_invalid_ready_signature(tmp_path):
    _descriptor(tmp_path)
    (tmp_path / "audit.key").write_bytes(AUDIT_KEY)
    marker = json.loads(release_marker_payload(
        target_database=TARGET, verification_report=_valid_report(), audit_key=AUDIT_KEY,
    ))
    marker["signature"] = "0" * 64
    (tmp_path / READY_NAME).write_text(json.dumps(marker), encoding="utf-8")
    with pytest.raises(RuntimeError, match="authentication failed"):
        assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))


def test_pg75_writer_rejects_existing_ready_marker_symlink(tmp_path):
    from tools.database_migration.pg7_audit import _write_signed_ready_marker

    _descriptor(tmp_path)
    (tmp_path / "audit.key").write_bytes(AUDIT_KEY)
    marker = release_marker_payload(target_database=TARGET, verification_report=_valid_report(), audit_key=AUDIT_KEY)
    external = tmp_path / "external-ready-marker"
    external.write_bytes(marker)
    try:
        (tmp_path / READY_NAME).symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("The current test host does not permit creating symbolic links.")
    with pytest.raises(RuntimeError, match="safe regular file"):
        _write_signed_ready_marker(tmp_path, TARGET, _valid_report())


def test_ready_marker_rejects_unverified_report():
    report = _valid_report()
    report["audit_chain"] = {"status": "failed"}
    with pytest.raises(ValueError):
        release_marker_payload(target_database=TARGET, verification_report=report, audit_key=AUDIT_KEY)


def test_ready_marker_requires_cutover_unauthorized():
    report = _valid_report()
    report["production_cutover_authorized"] = True
    with pytest.raises(ValueError):
        release_marker_payload(target_database=TARGET, verification_report=report, audit_key=AUDIT_KEY)


def test_ready_marker_requires_original_32_byte_audit_key():
    with pytest.raises(ValueError, match="32-byte"):
        release_marker_payload(target_database=TARGET, verification_report=_valid_report(), audit_key=b"short")


def test_incomplete_guard_markers_fail_closed(tmp_path):
    (tmp_path / ".xaciona-pg7-audit-chain-import-pending").write_text(
        "target_database=xaciona_pg42_test\nrequired_phase=PG-7.5\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="markers are incomplete"):
        assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))


def test_pg75_writer_creates_startup_guard_compatible_signed_marker(tmp_path):
    from tools.database_migration.pg7_audit import _write_signed_ready_marker

    _descriptor(tmp_path)
    (tmp_path / "audit.key").write_bytes(AUDIT_KEY)
    _write_signed_ready_marker(tmp_path, TARGET, _valid_report())
    assert_pg7_audit_chain_ready(_core(tmp_path, "postgresql"))
