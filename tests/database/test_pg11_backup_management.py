"""Local safety tests for the managed backup utilities."""
import io
import tarfile

import pytest

from tools.database_backup import manager, wal
from tools.database_backup.storage import BackupError, protected_directory


def test_retention_without_approval_preserves_everything(tmp_path, monkeypatch):
    entries = [{"id": "one", "status": "verified", "protected": False}]
    monkeypatch.setattr(manager, "root_for", lambda config: tmp_path)
    monkeypatch.setattr(manager, "inventory", lambda config: entries)
    assert manager.retention({}) == {"status": "preserve_all", "eligible": [], "preserved": ["one"]}


def test_retention_keeps_legal_holds_and_protected(monkeypatch, tmp_path):
    ids = [f"2026010{i}T000000Z-000000000000000{i}" for i in range(1, 5)]
    entries = [{"id": ident, "status": "verified", "protected": i == 1,
                "created_at": f"2026-01-0{i+1}T00:00:00+00:00"} for i, ident in enumerate(ids)]
    monkeypatch.setattr(manager, "root_for", lambda config: tmp_path)
    monkeypatch.setattr(manager, "inventory", lambda config: entries)
    result = manager.retention({"retention": {"approval_reference": "test", "daily": 1, "weekly": 0,
                               "monthly": 0, "legal_holds": [ids[0]]}})
    assert result["eligible"] == [ids[2]]
    assert set(result["preserved"]) == {ids[0], ids[1], ids[3]}


def test_corrupt_backup_prevents_retention(monkeypatch, tmp_path):
    monkeypatch.setattr(manager, "root_for", lambda config: tmp_path)
    monkeypatch.setattr(manager, "inventory", lambda config: [{"id": "bad", "status": "invalid"}])
    result = manager.retention({"retention": {"approval_reference": "test", "daily": 1, "weekly": 0,
                               "monthly": 0, "legal_holds": []}})
    assert result["status"] == "preserve_all"


def test_unpack_rejects_traversal(tmp_path):
    archive = tmp_path / "state.tar"
    with tarfile.open(archive, "w") as tar:
        entry = tarfile.TarInfo("files/../../outside")
        entry.size = 1
        tar.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(BackupError, match="Unsafe"):
        manager.unpack_state(archive, tmp_path / "restore")
    assert not (tmp_path / "outside").exists()


def test_wal_publication_is_idempotent_and_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(wal, "protected_directory", lambda path: path)
    source = tmp_path / "source"
    archive = tmp_path / "archive"
    archive.mkdir()
    source.write_bytes(b"first")
    name = "000000010000000000000001"
    wal.archive_file(source, name, archive)
    wal.archive_file(source, name, archive)
    source.write_bytes(b"different")
    with pytest.raises(BackupError, match="differs"):
        wal.archive_file(source, name, archive)
    assert (archive / name).read_bytes() == b"first"


def test_wal_rejects_untrusted_names(tmp_path):
    with pytest.raises(BackupError, match="Invalid"):
        wal.archive_file(tmp_path / "source", "../escape", tmp_path)


def test_schedule_and_alert_fail_closed():
    with pytest.raises(BackupError, match="schedule"):
        manager.scheduled({})
    with pytest.raises(BackupError, match="receiver"):
        manager.dispatch_monitor({}, {"status": "critical", "checks": {}})


def test_connection_requires_explicit_tls_and_no_libpq_inheritance(monkeypatch, tmp_path):
    cert = tmp_path / "ca.crt"
    cert.write_bytes(b"test")
    config = {"connection": {"host": "localhost", "port": 5432, "database": "test", "user": "test", "ca": str(cert)}}
    monkeypatch.setenv("XACIONA_BACKUP_PASSWORD", "synthetic")
    monkeypatch.setenv("PGSERVICE", "unexpected")
    with pytest.raises(BackupError, match="libpq"):
        manager.connection_options(config)
    monkeypatch.delenv("PGSERVICE")
    for key in list(__import__("os").environ):
        if key.upper().startswith("PG"):
            monkeypatch.delenv(key)
    opts = manager.connection_options(config)
    assert opts["sslmode"] == "verify-full" and opts["gssencmode"] == "disable"


@pytest.mark.parametrize("user", ["xaciona_app", "xaciona_migrator", "xaciona_owner", "postgres", "rehearsal_admin"])
def test_backup_rejects_non_dedicated_identity(monkeypatch, tmp_path, user):
    for key in list(__import__("os").environ):
        if key.upper().startswith("PG"):
            monkeypatch.delenv(key)
    cert = tmp_path / "ca.crt"
    cert.write_bytes(b"synthetic")
    monkeypatch.setenv("XACIONA_BACKUP_PASSWORD", "synthetic")
    with pytest.raises(BackupError, match="dedicated"):
        manager.connection_options({"connection": {"host": "localhost", "port": 5432,
                                   "database": "test", "user": user, "ca": str(cert)}})


@pytest.mark.parametrize("flags", [
    (False, False, True, False, False),
    (False, False, False, False, True),
])
def test_backup_rejects_administrative_role_flags(flags):
    class Cursor:
        def fetchone(self):
            return flags

    class Connection:
        def execute(self, query):
            return Cursor()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(manager, "verify_connection", lambda conn, opts: 180007)
        with pytest.raises(BackupError, match="administrative"):
            manager.verify_backup_connection(Connection(), {})


def test_low_disk_is_critical_and_failed_alert_is_not_logged(monkeypatch, tmp_path):
    import shutil
    from types import SimpleNamespace
    monkeypatch.setattr(manager, "root_for", lambda config: tmp_path)
    monkeypatch.setattr(manager, "inventory", lambda config: [])
    monkeypatch.setattr(shutil, "disk_usage", lambda root: SimpleNamespace(free=0))
    result = manager.monitor({"monitoring": {"min_free_bytes": 1, "max_backup_age_seconds": 60}})
    assert result["status"] == "critical" and result["checks"]["capacity"] == "failed"
    monkeypatch.setenv("XACIONA_BACKUP_ALERT_URL", "https://example.invalid/alert")
    monkeypatch.setattr("scripts.database.pg94_alert_dispatch._post_json",
                        lambda *a, **kw: (_ for _ in ()).throw(BackupError("delivery failed")))
    with pytest.raises(BackupError, match="delivery failed"):
        manager.dispatch_monitor({"monitoring": {"receiver_approval_reference": "test"}}, result)
    assert "monitor_alert_delivered" not in (tmp_path / "events.jsonl").read_text()


def test_corrupt_backup_is_not_verified(monkeypatch, tmp_path):
    import hashlib
    import json
    monkeypatch.setattr(manager, "root_for", lambda config: tmp_path)
    ident = "20260101T000000Z-0123456789abcdef"
    folder = tmp_path / ("backup-" + ident)
    folder.mkdir()
    original = b"synthetic encrypted archive"
    (folder / "database.cms").write_bytes(b"corrupt")
    (folder / "manifest.json").write_text(json.dumps({"version": 1, "id": ident, "status": "completed",
        "created_at": "2026-01-01T00:00:00+00:00", "artifacts": {"database.cms": {
            "bytes": len(original), "sha256": hashlib.sha256(original).hexdigest()}}}), encoding="utf-8")
    assert manager.inventory({})[0]["status"] == "invalid"
    assert manager.retention({})["status"] == "preserve_all"


def test_restore_rejects_wrong_target_before_decryption(monkeypatch, tmp_path):
    monkeypatch.setattr(manager, "root_for", lambda config: tmp_path)
    ident = "20260101T000000Z-0123456789abcdef"
    monkeypatch.setattr(manager, "inventory", lambda config: [{"id": ident, "status": "verified",
                                                               "external_state": True, "quiesced": True}])
    config = {"connection": {"database": "source"}, "restore_connection": {"database": "production"}}
    with pytest.raises(BackupError, match="disposable"):
        manager._restore(config, ident, tmp_path / "new", key=tmp_path / "unused")
    assert not (tmp_path / "new").exists()


def test_missing_wal_cannot_create_recovery_segment(monkeypatch, tmp_path):
    monkeypatch.setattr(wal, "protected_directory", lambda path: path)
    archive, cluster = tmp_path / "archive", tmp_path / "cluster"
    archive.mkdir()
    (cluster / "pg_wal").mkdir(parents=True)
    (cluster / ".xaciona-pg11-recovery").write_text("isolated-recovery-v1\n", encoding="utf-8")
    target = cluster / "pg_wal" / "RECOVERYXLOG"
    with pytest.raises((BackupError, FileNotFoundError)):
        wal.fetch_file("000000010000000000000001", archive, target, cluster)
    assert not target.exists()


def test_incomplete_state_archive_is_rejected(tmp_path):
    archive = tmp_path / "state.tar"
    with tarfile.open(archive, "w") as tar:
        entry = tarfile.TarInfo("state-index.json")
        payload = b'{"audit.key":{"bytes":1,"sha256":"bad"}}'
        entry.size = len(payload)
        tar.addfile(entry, io.BytesIO(payload))
    with pytest.raises((BackupError, FileNotFoundError)):
        manager.unpack_state(archive, tmp_path / "restore")
