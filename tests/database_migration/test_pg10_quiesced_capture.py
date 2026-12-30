import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tools.database_migration import pg10_representative_intake as intake


def setup_capture(tmp_path, monkeypatch):
    # Only synthetic files are used. Windows DACL enforcement is tested separately.
    monkeypatch.setattr(intake, "_protect", lambda path, root, **kw: path.absolute())
    root = tmp_path / "protected"
    root.mkdir()
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO sample VALUES (1, 'synthetic')")
    conn.close()
    files, uploads = tmp_path / "files", tmp_path / "uploads"
    files.mkdir()
    uploads.mkdir()
    (files / "nested").mkdir()
    (files / "nested" / "sample.bin").write_bytes(b"synthetic")
    auth = {"version": 1, "source_kind": "owner-approved-quiesced-source", "quiescence_attested": True,
            "paired_storage_boundary_attested": True, "no_cloud_sync_attested": True,
            "approved_by": "test", "approval_reference": "test", "allowed_actions": ["capture_quiesced"],
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "encryption_at_rest": {"status": "not-required-by-owner", "evidence_reference": "test"},
            "source_path": str(source), "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "files_path": str(files), "uploads_path": str(uploads)}
    set_boundary(root, auth)
    authorization = root / "authorization.json"
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    return root, source, authorization, auth


def set_boundary(root, auth, **changes):
    receipt = {"status": "owner-verified", "boundary_id": "synthetic-boundary", "source_sha256": auth["source_sha256"],
               "writers_stopped": True, "paired_storage_same_boundary": True,
               "checkpoint": {"mode": "TRUNCATE", "busy": 0, "log_frames": 0, "checkpointed_frames": 0}}
    receipt.update(changes)
    path = root / "quiescence.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    auth["quiescence_evidence"] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def test_capture_preserves_source_and_paired_storage(tmp_path, monkeypatch):
    root, source, authorization, _ = setup_capture(tmp_path, monkeypatch)
    before = source.read_bytes()
    output = root / "capture"
    assert intake.capture_quiesced(authorization, root, output)["status"] == "passed"
    assert source.read_bytes() == before
    assert (output / "files" / "nested" / "sample.bin").read_bytes() == b"synthetic"
    with sqlite3.connect((output / "officechat.db").as_uri() + "?mode=ro", uri=True) as conn:
        assert conn.execute("SELECT value FROM sample").fetchone() == ("synthetic",)
    conn.close()
    assert json.loads((output / "capture.json").read_text())["source_opened_read_only"] is True


def test_checkpointed_wal_requires_attestation_and_produces_standalone_copy(tmp_path, monkeypatch):
    root, source, authorization, auth = setup_capture(tmp_path, monkeypatch)
    conn = sqlite3.connect(source)
    assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    conn.close()
    auth["source_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    set_boundary(root, auth)
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError):
        intake.capture_quiesced(authorization, root, root / "rejected")
    auth["wal_checkpoint_complete_attested"] = True
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    output = root / "capture"
    assert intake.capture_quiesced(authorization, root, output)["status"] == "passed"
    assert (output / "officechat.db").read_bytes()[18:20] == b"\x01\x01"


def test_wal_busy_checkpoint_is_rejected(tmp_path, monkeypatch):
    root, source, authorization, auth = setup_capture(tmp_path, monkeypatch)
    conn = sqlite3.connect(source)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.close()
    auth.update(source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(), wal_checkpoint_complete_attested=True)
    set_boundary(root, auth, checkpoint={"mode": "FULL", "busy": 1, "log_frames": 3, "checkpointed_frames": 2})
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="wal_checkpoint_incomplete"):
        intake.capture_quiesced(authorization, root, root / "capture")


def test_real_wal_reader_blocks_checkpoint_then_quiesced_capture(tmp_path, monkeypatch):
    root, source, authorization, auth = setup_capture(tmp_path, monkeypatch)
    writer = sqlite3.connect(source, timeout=0)
    reader = sqlite3.connect(source, timeout=0)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM sample").fetchall()
        writer.execute("INSERT INTO sample VALUES (2, 'committed-in-wal')")
        writer.commit()
        busy, frames, done = writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert busy == 1 and frames > done
        auth["wal_checkpoint_complete_attested"] = True
        set_boundary(root, auth, checkpoint={"mode": "TRUNCATE", "busy": busy,
                                             "log_frames": frames, "checkpointed_frames": done})
        authorization.write_text(json.dumps(auth), encoding="utf-8")
        with pytest.raises(intake.IntakeError):
            intake.capture_quiesced(authorization, root, root / "rejected")
        reader.rollback()
        busy, frames, done = writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        assert busy == 0 and frames == done
    finally:
        reader.close()
        writer.close()
    auth["source_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    set_boundary(root, auth, checkpoint={"mode": "TRUNCATE", "busy": busy,
                                       "log_frames": frames, "checkpointed_frames": done})
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    output = root / "capture"
    assert intake.capture_quiesced(authorization, root, output)["status"] == "passed"
    with sqlite3.connect((output / "officechat.db").as_uri() + "?mode=ro", uri=True) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert restored.execute("SELECT count(*) FROM sample").fetchone()[0] == 2
    restored.close()


def test_restore_and_storage_manifest_reject_tampering(tmp_path, monkeypatch):
    root, _, authorization, auth = setup_capture(tmp_path, monkeypatch)
    output = root / "capture"
    intake.capture_quiesced(authorization, root, output)
    manifest = output / "capture.json"
    record = json.loads(manifest.read_text())
    offline = dict(auth, source_kind="owner-provided-offline-copy", offline_copy_attested=True,
        allowed_actions=["verify_capture"], source_path=str(output / "officechat.db"),
        source_sha256=record["snapshot_sha256"], files_path=str(output / "files"),
        uploads_path=str(output / "uploads_tmp"), boundary_id=record["boundary_id"],
        capture_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
    authorization.write_text(json.dumps(offline), encoding="utf-8")
    assert intake.verify_capture(authorization, root, output)["snapshot_integrity_verified"] is True
    payload = output / "files" / "nested" / "sample.bin"
    payload.chmod(0o600)
    payload.write_bytes(b"altered")
    with pytest.raises(intake.IntakeError, match="capture_storage_mismatch"):
        intake.verify_capture(authorization, root, output)


@pytest.mark.parametrize("changes", [{"writers_stopped": False}, {"paired_storage_same_boundary": False}])
def test_unverified_boundary_rejected(tmp_path, monkeypatch, changes):
    root, _, authorization, auth = setup_capture(tmp_path, monkeypatch)
    set_boundary(root, auth, **changes)
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="quiescence_not_verified"):
        intake.capture_quiesced(authorization, root, root / "capture")


@pytest.mark.parametrize("problem", ["unapproved", "sidecar", "changed"])
def test_capture_rejects_unsafe_inputs(tmp_path, monkeypatch, problem):
    root, source, authorization, auth = setup_capture(tmp_path, monkeypatch)
    if problem == "unapproved":
        auth["quiescence_attested"] = False
        authorization.write_text(json.dumps(auth), encoding="utf-8")
    elif problem == "sidecar":
        source.with_name(source.name + "-wal").write_bytes(b"synthetic")
    else:
        auth["source_sha256"] = "0" * 64
        authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError):
        intake.capture_quiesced(authorization, root, root / "capture")
    assert not (root / "capture").exists()


def test_active_wal_writer_is_rejected(tmp_path, monkeypatch):
    root, source, authorization, auth = setup_capture(tmp_path, monkeypatch)
    writer = sqlite3.connect(source)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("INSERT INTO sample VALUES (2, 'uncommitted')")
        assert source.with_name(source.name + "-wal").exists()
        auth["wal_checkpoint_complete_attested"] = True
        authorization.write_text(json.dumps(auth), encoding="utf-8")
        with pytest.raises(intake.IntakeError, match="standalone_quiesced_source_required"):
            intake.capture_quiesced(authorization, root, root / "capture")
        assert not (root / "capture").exists()
    finally:
        writer.rollback()
        writer.close()


@pytest.mark.parametrize("change", ["database", "files", "uploads", "interrupt"])
def test_capture_rejects_changes_and_interruption(tmp_path, monkeypatch, change):
    import shutil

    root, source, authorization, auth = setup_capture(tmp_path, monkeypatch)
    original_copy = shutil.copyfileobj

    def copy_then_change(src, dst, **kwargs):
        original_copy(src, dst, **kwargs)
        if change == "database":
            with sqlite3.connect(source) as conn:
                conn.execute("INSERT INTO sample VALUES (2, 'changed')")
            conn.close()
        elif change == "files":
            (tmp_path / "files" / "nested" / "sample.bin").write_bytes(b"changed")
        elif change == "uploads":
            (tmp_path / "uploads" / "new.bin").write_bytes(b"changed")
        else:
            raise OSError("synthetic interruption")

    monkeypatch.setattr(shutil, "copyfileobj", copy_then_change)
    output = root / "capture"
    error = OSError if change == "interrupt" else intake.IntakeError
    reason = {"database": "source_changed", "files": "storage_changed", "uploads": "storage_changed",
              "interrupt": "synthetic interruption"}[change]
    with pytest.raises(error, match=reason):
        intake.capture_quiesced(authorization, root, output)
    assert not (output / "capture.json").exists()
    offline = dict(auth, source_kind="owner-provided-offline-copy", offline_copy_attested=True,
                   allowed_actions=["verify_capture"], capture_sha256="0" * 64)
    authorization.write_text(json.dumps(offline), encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="capture_incomplete_or_mismatched"):
        intake.verify_capture(authorization, root, output)


def test_capture_permission_cannot_authorize_migration(tmp_path, monkeypatch):
    root, _, authorization, auth = setup_capture(tmp_path, monkeypatch)
    auth["allowed_actions"].append("execute_migration")
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="authorization_required"):
        intake.load_authorization(authorization, root, "execute_migration")
