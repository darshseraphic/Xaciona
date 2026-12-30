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
