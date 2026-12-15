from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

import pytest

from tools.database_migration import pg6_files_polls as pg6
from tools.database_migration.pg6_runtime_acceptance import re_full_upload_id


HEX_ID = "0123456789abcdef0123456789abcdef"
HEX_ID_2 = "abcdef0123456789abcdef0123456789"


def _inventory_db(path: Path, *, file_size: int, upload_size: int, received: int) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE files(id TEXT PRIMARY KEY, size INTEGER NOT NULL);
        CREATE TABLE uploads(id TEXT PRIMARY KEY, size INTEGER NOT NULL, received INTEGER NOT NULL);
        """
    )
    connection.execute("INSERT INTO files VALUES (?,?)", (HEX_ID, file_size))
    connection.execute("INSERT INTO uploads VALUES (?,?,?)", (HEX_ID_2, upload_size, received))
    connection.commit()
    return connection


def test_open_source_readonly_enforces_query_only_and_snapshot(tmp_path: Path) -> None:
    source_path = tmp_path / "source.db"
    connection = sqlite3.connect(source_path)
    connection.execute("CREATE TABLE t(value INTEGER)")
    connection.execute("INSERT INTO t VALUES (1)")
    connection.commit()
    connection.close()

    readonly = pg6.open_source_readonly(source_path)
    try:
        assert readonly.execute("PRAGMA query_only").fetchone()[0] == 1
        assert readonly.execute("SELECT value FROM t").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            readonly.execute("INSERT INTO t VALUES (2)")
    finally:
        readonly.rollback()
        readonly.close()

    verify = sqlite3.connect(source_path)
    try:
        assert verify.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
    finally:
        verify.close()


def test_source_database_symlink_is_rejected(tmp_path: Path) -> None:
    real = tmp_path / "real.db"
    sqlite3.connect(real).close()
    link = tmp_path / "link.db"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted in this environment")
    with pytest.raises(pg6.PG6MigrationError):
        pg6.open_source_readonly(link)


def test_blob_inventory_hashes_file_and_active_uploads_without_content_reporting(tmp_path: Path) -> None:
    db_path = tmp_path / "inventory.db"
    source_files = tmp_path / "source-files"
    source_tmp = tmp_path / "source-tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    file_bytes = b"file payload\x00" * 19
    upload_bytes = b"partial upload" * 7
    (source_files / HEX_ID).write_bytes(file_bytes)
    (source_tmp / HEX_ID_2).write_bytes(upload_bytes)
    connection = _inventory_db(
        db_path, file_size=len(file_bytes), upload_size=len(upload_bytes) + 10, received=len(upload_bytes)
    )
    try:
        result = pg6._blob_inventory(connection, source_files, source_tmp)
    finally:
        connection.close()

    assert result["files"]["rows"] == 1
    assert result["files"]["total_bytes"] == len(file_bytes)
    assert result["active_upload_blobs"]["rows"] == 1
    assert result["active_upload_blobs"]["total_bytes"] == len(upload_bytes)
    assert result["_file_hashes"][HEX_ID] == (len(file_bytes), hashlib.sha256(file_bytes).hexdigest())
    assert result["_temp_hashes"][HEX_ID_2] == (len(upload_bytes), hashlib.sha256(upload_bytes).hexdigest())
    assert "file payload" not in repr({k: v for k, v in result.items() if not k.startswith("_")})



def test_metadata_only_inventory_accepts_missing_legacy_blobs_without_reading_content(tmp_path: Path) -> None:
    source_files = tmp_path / "source-files"
    source_tmp = tmp_path / "source-tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    (source_tmp / HEX_ID_2).write_bytes(b"")
    connection = _inventory_db(tmp_path / "metadata-only.db", file_size=1234, upload_size=0, received=0)
    try:
        result = pg6._blob_inventory(connection, source_files, source_tmp, metadata_only=True)
    finally:
        connection.close()

    assert result["files"] == {"rows": 0, "total_bytes": 0, "sha256": hashlib.sha256().hexdigest()}
    assert result["file_blob_policy"]["mode"] == "metadata_only"
    assert result["file_blob_policy"]["file_metadata_rows"] == 1
    assert result["file_blob_policy"]["metadata_declared_bytes"] == 1234
    assert result["file_blob_policy"]["source_objects_missing_not_copied"] == 1
    assert result["file_blob_policy"]["legacy_file_payloads_transferred"] == 0
    assert result["file_blob_policy"]["missing_file_ids"] == [HEX_ID]
    assert result["_file_hashes"] == {}
    assert result["active_upload_blobs"]["rows"] == 1


def test_metadata_only_inventory_never_waives_missing_active_upload_fragments(tmp_path: Path) -> None:
    source_files = tmp_path / "source-files"
    source_tmp = tmp_path / "source-tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    connection = _inventory_db(tmp_path / "metadata-only-upload.db", file_size=1234, upload_size=100, received=10)
    try:
        with pytest.raises(pg6.PG6MigrationError, match="missing one or more stored objects"):
            pg6._blob_inventory(connection, source_files, source_tmp, metadata_only=True)
    finally:
        connection.close()


def test_metadata_only_inventory_rejects_reparse_point_even_when_payload_copy_is_waived(tmp_path: Path) -> None:
    source_files = tmp_path / "source-files"
    source_tmp = tmp_path / "source-tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"unused")
    try:
        (source_files / HEX_ID).symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted in this environment")
    connection = _inventory_db(tmp_path / "metadata-only-symlink.db", file_size=1234, upload_size=0, received=0)
    try:
        with pytest.raises(pg6.PG6MigrationError, match="symbolic link"):
            pg6._blob_inventory(connection, source_files, source_tmp, metadata_only=True)
    finally:
        connection.close()

def test_blob_inventory_rejects_metadata_size_mismatch(tmp_path: Path) -> None:
    source_files = tmp_path / "source-files"
    source_tmp = tmp_path / "source-tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    (source_files / HEX_ID).write_bytes(b"not matching declared metadata")
    connection = _inventory_db(tmp_path / "inventory.db", file_size=1, upload_size=0, received=0)
    try:
        with pytest.raises(pg6.PG6MigrationError, match="byte length"):
            pg6._blob_inventory(connection, source_files, source_tmp)
    finally:
        connection.close()


def test_blob_inventory_rejects_symlinked_storage_object(tmp_path: Path) -> None:
    source_files = tmp_path / "source-files"
    source_tmp = tmp_path / "source-tmp"
    source_files.mkdir()
    source_tmp.mkdir()
    real = tmp_path / "outside"
    real.write_bytes(b"payload")
    try:
        (source_files / HEX_ID).symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted in this environment")
    connection = _inventory_db(tmp_path / "inventory.db", file_size=7, upload_size=0, received=0)
    try:
        with pytest.raises(pg6.PG6MigrationError):
            pg6._blob_inventory(connection, source_files, source_tmp)
    finally:
        connection.close()


def test_copy_blob_streams_verifies_and_is_idempotent_without_overwrite(tmp_path: Path) -> None:
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    payload = (b"XACIONA-PG6" * 400_000) + b"tail"
    (source / HEX_ID).write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()

    assert pg6._copy_blob(source, target, HEX_ID, len(payload), sha) == "copied_and_verified"
    assert pg6._file_sha256(target / HEX_ID) == (len(payload), sha)
    assert pg6._copy_blob(source, target, HEX_ID, len(payload), sha) == "already_verified"

    (target / HEX_ID).write_bytes(b"tampered")
    with pytest.raises(pg6.PG6MigrationError, match="fails source integrity"):
        pg6._copy_blob(source, target, HEX_ID, len(payload), sha)
    assert not list(target.glob(".pg6-part-*"))


def test_copy_blob_rejects_path_traversal_before_access(tmp_path: Path) -> None:
    directory = tmp_path / "storage"
    directory.mkdir()
    with pytest.raises(pg6.PG6MigrationError):
        pg6._safe_blob_path(directory, "../../secrets", label="test storage")


def test_destination_inventory_rejects_unknown_or_nonregular_objects(tmp_path: Path) -> None:
    destination = tmp_path / "destination"
    destination.mkdir()
    (destination / "unexpected.txt").write_text("do not adopt", encoding="utf-8")
    with pytest.raises(pg6.PG6MigrationError, match="unexpected object"):
        pg6._validate_destination_directory(destination, {HEX_ID}, require_exact=False, label="test destination")

    (destination / "unexpected.txt").unlink()
    (destination / HEX_ID).write_bytes(b"known key")
    result = pg6._validate_destination_directory(destination, {HEX_ID, HEX_ID_2}, require_exact=False, label="test destination")
    assert result == {"existing_expected_objects": 1, "missing_expected_objects": 1}
    with pytest.raises(pg6.PG6MigrationError, match="exact expected object inventory"):
        pg6._validate_destination_directory(destination, {HEX_ID, HEX_ID_2}, require_exact=True, label="test destination")


def test_destination_storage_paths_must_not_overlap(tmp_path: Path) -> None:
    source_files = tmp_path / "source" / "files"
    source_tmp = tmp_path / "source" / "tmp"
    target_root = tmp_path / "target"
    source_files.mkdir(parents=True)
    source_tmp.mkdir(parents=True)
    with pytest.raises(pg6.PG6MigrationError, match="separate"):
        pg6._assert_disjoint_storage(
            (source_files, source_tmp),
            (target_root / "files", target_root / "files" / "uploads_tmp"),
        )


def test_source_semantic_validation_detects_invalid_poll_vote_relationships(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "semantics.db")
    db.executescript(
        """
        CREATE TABLE files(size INTEGER);
        CREATE TABLE uploads(size INTEGER, received INTEGER);
        CREATE TABLE file_upload_approval_requests(status TEXT);
        CREATE TABLE polls(id INTEGER, message_id INTEGER, allow_multiple INTEGER, anonymous_vote INTEGER);
        CREATE TABLE messages(id INTEGER);
        CREATE TABLE poll_options(id INTEGER, poll_id INTEGER);
        CREATE TABLE poll_votes(poll_id INTEGER, option_id INTEGER, user_id INTEGER);
        CREATE TABLE users(id INTEGER);
        INSERT INTO messages VALUES (5);
        INSERT INTO polls VALUES (7,5,0,0);
        INSERT INTO poll_options VALUES (11,7);
        INSERT INTO users VALUES (2);
        INSERT INTO poll_votes VALUES (7,11,2), (7,11,2);
        """
    )
    try:
        checks = pg6._validate_source_semantics(db)
    finally:
        db.close()
    assert checks["single_choice_polls_with_multiple_votes"] == 1
    assert checks["votes_with_missing_option"] == 0


def test_upload_id_guard_accepts_only_opaque_uuid_hex_keys() -> None:
    assert re_full_upload_id(HEX_ID)
    assert re_full_upload_id(HEX_ID.upper())
    assert not re_full_upload_id("../" + HEX_ID)
    assert not re_full_upload_id("g" * 32)
    assert not re_full_upload_id("short")


def test_storage_capacity_preflight_requires_reserve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files_dir = tmp_path / "target" / "files"
    tmp_dir = tmp_path / "target" / "uploads_tmp"
    inventory = {
        "files": {"total_bytes": 1024},
        "active_upload_blobs": {"total_bytes": 2048},
    }

    class Usage:
        total = 1_000_000
        used = 1
        free = 1024

    monkeypatch.setattr(pg6.shutil, "disk_usage", lambda _path: Usage())
    with pytest.raises(pg6.PG6MigrationError, match="safety reserve"):
        pg6._storage_capacity_preflight((files_dir, tmp_dir), inventory)
