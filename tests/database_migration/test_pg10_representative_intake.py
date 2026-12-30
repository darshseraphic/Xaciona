import hashlib
import json
import os
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from scripts.database.pg10_representative import configured_source, main
from tools.database_migration import pg10_representative_intake as intake


@pytest.fixture
def protected_test_root(tmp_path, monkeypatch):
    # Unit tests exercise the intake with synthetic files only. Windows DACL
    # enforcement is a separate host capability and is never bypassed in the CLI.
    def synthetic_protection(path, root, *, directory=False):
        path, root = path.absolute(), root.absolute()
        assert path.is_relative_to(root)
        assert path.is_dir() if directory else path.is_file()
        return path
    monkeypatch.setattr(intake, "_protect", synthetic_protection)
    monkeypatch.setenv("XACIONACHAT_DATA", str(tmp_path / "not-the-source"))
    return tmp_path


@pytest.fixture
def offline_copy(protected_test_root):
    root = protected_test_root
    source = root / "offline.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT UNIQUE);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT);
            INSERT INTO users VALUES(1, 'synthetic-user');
            INSERT INTO messages VALUES(1, 'synthetic-message');
        """)
    source.chmod(stat.S_IREAD)
    auth = {
        "version": 1, "source_kind": "owner-provided-offline-copy",
        "offline_copy_attested": True, "no_cloud_sync_attested": True,
        "approved_by": "synthetic-owner", "approval_reference": "synthetic-approval",
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "allowed_actions": ["snapshot", "validate", "prepare_migration_copy"],
        "encryption_at_rest": {"status": "not-required-by-owner", "evidence_reference": "synthetic-policy"},
        "source_path": str(source), "source_sha256": intake._sha(source),
    }
    authorization = root / "authorization.json"
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    yield root, source, authorization, auth
    source.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_configuration_resolution_never_opens_database(monkeypatch, tmp_path):
    monkeypatch.setenv("XACIONACHAT_DATA", str(tmp_path))
    result = configured_source()
    assert result["candidate"] == str(tmp_path / "officechat.db")
    assert not result["database_opened"] and not (tmp_path / "officechat.db").exists()


@pytest.mark.parametrize("change", [
    {"allowed_actions": []}, {"offline_copy_attested": False},
    {"no_cloud_sync_attested": False}, {"approved_by": ""},
    {"expires_at": "2000-01-01T00:00:00Z"}, {"encryption_at_rest": {}},
])
def test_authorization_fails_closed(offline_copy, change):
    root, _, path, auth = offline_copy
    path.write_text(json.dumps({**auth, **change}), encoding="utf-8")
    with pytest.raises(intake.IntakeError):
        intake.load_authorization(path, root, "snapshot")


def test_source_requires_pinned_identity_and_no_sidecars(offline_copy):
    root, source, _, auth = offline_copy
    assert intake._offline_source(auth, root) == source
    with pytest.raises(intake.IntakeError, match="source_identity_mismatch"):
        intake._offline_source({**auth, "source_sha256": "0" * 64}, root)
    sidecar = root / "offline.db-wal"
    sidecar.write_bytes(b"synthetic")
    with pytest.raises(intake.IntakeError, match="sqlite_sidecar_present"):
        intake._offline_source(auth, root)


def test_configured_database_is_rejected_without_open(offline_copy, monkeypatch):
    root, source, _, auth = offline_copy
    monkeypatch.setenv("XACIONACHAT_DATA", str(root))
    source.chmod(stat.S_IREAD | stat.S_IWRITE)
    source.rename(root / "officechat.db")
    source = root / "officechat.db"
    source.chmod(stat.S_IREAD)
    try:
        with pytest.raises(intake.IntakeError, match="configured_database_forbidden"):
            intake._offline_source({**auth, "source_path": str(source)}, root)
    finally:
        source.chmod(stat.S_IREAD | stat.S_IWRITE)
        source.rename(root / "offline.db")
        (root / "offline.db").chmod(stat.S_IREAD)


def test_snapshot_and_preparation_preserve_source(offline_copy):
    root, source, authorization, auth = offline_copy
    out = root / "run"
    assert intake.snapshot(authorization, root, out)["status"] == "passed"
    assert intake._sha(source) == auth["source_sha256"]
    snapshot = out / "source-data" / "officechat.db"
    assert intake._readonly(snapshot)
    assert intake.prepare_migration_copy(authorization, root, out)["status"] == "passed"
    migration = out / "migration-data" / "officechat.db"
    with closing(intake._open_immutable(migration)) as conn:
        assert "deleted_for_everyone" in {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
    with closing(intake._open_immutable(snapshot)) as conn:
        assert "deleted_for_everyone" not in {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
    assert intake._sha(source) == auth["source_sha256"]
    with pytest.raises(intake.IntakeError, match="new_output_required"):
        intake.snapshot(authorization, root, out)
    with pytest.raises(intake.IntakeError, match="new_output_required"):
        intake.prepare_migration_copy(authorization, root, out)


def test_schema_inventory_never_returns_row_content(offline_copy):
    _, source, _, _ = offline_copy
    with closing(intake._open_immutable(source)) as conn:
        result = intake.inspect_schema(conn)
    encoded = json.dumps(result)
    assert "synthetic-user" not in encoded and "synthetic-message" not in encoded
    assert result["integrity_ok"] and result["tables"]["users"]["rows"] == 1
    assert result["tables"]["users"]["primary_key"] == ["id"]
    assert result["tables"]["users"]["indexes"][0]["unique"]
    assert result["missing_tables"]
    assert result["migration_metadata"]["status"] == "ledger_absent"


def test_migration_ledger_is_checked_without_applying_it():
    from app.database.backends.sqlite_migrations import _baseline_checksum
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE xaciona_schema_migrations(version TEXT,name TEXT,checksum TEXT,"
                     "applied_at TEXT,execution_time_ms INTEGER)")
        conn.execute("INSERT INTO xaciona_schema_migrations VALUES(?,?,?,?,?)",
                     ("0001", "legacy_sqlite_schema_baseline", _baseline_checksum(), "synthetic", 0))
        tables = {"xaciona_schema_migrations": {}}
        assert intake._migration_metadata(conn, tables)["status"] == "current"
        conn.execute("UPDATE xaciona_schema_migrations SET checksum='invalid'")
        assert intake._migration_metadata(conn, tables)["status"] == "ledger_mismatch"
        assert conn.execute("SELECT checksum FROM xaciona_schema_migrations").fetchone()[0] == "invalid"


def test_changed_snapshot_is_rejected(offline_copy):
    root, _, authorization, auth = offline_copy
    out = root / "run"
    intake.snapshot(authorization, root, out)
    path = out / "source-data" / "officechat.db"
    path.chmod(stat.S_IREAD | stat.S_IWRITE)
    with path.open("ab") as stream:
        stream.write(b"synthetic-tamper")
    path.chmod(stat.S_IREAD)
    with pytest.raises(intake.IntakeError, match="snapshot_identity_mismatch"):
        intake._verified_snapshot(auth, root, out)


def test_unapproved_cli_action_reports_no_sensitive_paths(offline_copy, capsys):
    root, _, authorization, _ = offline_copy
    result = main(["recovery-inventory", "--protected-root", str(root),
                   "--authorization", str(authorization), "--output", str(root)])
    output = capsys.readouterr().out
    assert result == 1 and json.loads(output)["status"] == "blocked"
    assert str(root) not in output


def test_validation_does_not_accept_incomplete_schema(offline_copy):
    root, _, authorization, _ = offline_copy
    out = root / "run"
    intake.snapshot(authorization, root, out)
    result = intake.validate(authorization, root, out)
    assert result["status"] == "review_required"
    report = json.loads(next(out.glob("intake-validation-*.json")).read_text())
    assert report["storage"]["status"] == "not_authorized"
    assert not report["mapping_complete"] and not report["migration_executed"]


def test_storage_inventory_classifies_missing_and_orphan_payloads(protected_test_root):
    root = protected_test_root
    files, uploads = root / "files", root / "uploads"
    files.mkdir()
    uploads.mkdir()
    (files / ("a" * 32)).write_bytes(b"abc")
    (files / ("c" * 32)).write_bytes(b"orphan")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE files(id TEXT PRIMARY KEY,size INTEGER);
            CREATE TABLE uploads(id TEXT PRIMARY KEY,size INTEGER,received INTEGER);
        """)
        conn.executemany("INSERT INTO files VALUES(?,?)", [("a" * 32, 3), ("b" * 32, 1)])
        conn.execute("INSERT INTO uploads VALUES(?,?,?)", ("d" * 32, 5, 2))
        result = intake.storage_inventory(conn, {"files_path": str(files), "uploads_path": str(uploads)}, root)
    assert result["status"] == "blocked"
    assert result["counts"]["unexpected_missing"] == 2
    assert result["counts"]["orphan_entries"] == 1
    assert result["counts"]["bytes_verified"] == 3
    assert "a" * 32 not in json.dumps(result)


def test_recovery_inventory_is_not_restore_acceptance(offline_copy):
    root, _, authorization, auth = offline_copy
    destination = root / "recovery"
    destination.mkdir()
    auth["recovery_directory"] = str(destination)
    dump = destination / "synthetic.dump"
    dump.write_bytes(b"PGDMPsynthetic")
    files, uploads = destination / "files", destination / "uploads"
    files.mkdir()
    uploads.mkdir()
    empty_hash = hashlib.sha256(b"").hexdigest()
    auth["allowed_actions"].append("recovery_inventory")
    auth["recovery"] = {"key_reference": "synthetic-reference", "configuration_reference": "synthetic-config",
                        "pairing_reference": "synthetic-pair", "dump_path": str(dump),
                        "dump_sha256": intake._sha(dump), "files_path": str(files), "uploads_path": str(uploads),
                        "files_sha256": empty_hash, "uploads_sha256": empty_hash}
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    result = intake.recovery_inventory(authorization, root, root)
    assert result == {"status": "inventory_only", "restore_verified": False}
    auth["recovery"]["files_sha256"] = "0" * 64
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="storage_checksum_mismatch"):
        intake.recovery_inventory(authorization, root, root)


def test_recovery_inventory_rejects_other_protected_directory(offline_copy):
    root, _, authorization, auth = offline_copy
    destination = root / "recovery"
    destination.mkdir()
    auth["recovery_directory"] = str(destination)
    auth["allowed_actions"].append("recovery_inventory")
    auth["recovery"] = {"key_reference": "test", "configuration_reference": "test", "pairing_reference": "test",
                        "dump_path": str(root / "other.dump"), "dump_sha256": "0" * 64}
    authorization.write_text(json.dumps(auth), encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="recovery_destination_mismatch"):
        intake.recovery_inventory(authorization, root, root)


@pytest.mark.parametrize("target", [
    {}, {"host": "127.0.0.1", "port": 5432, "database": "xaciona_pg42_test"},
    {"host": "192.0.2.1", "port": 5432, "disposable_attested": True, "system_identifier": "123"},
])
def test_target_rejected_before_connection(protected_test_root, target, monkeypatch):
    import psycopg
    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: pytest.fail("unexpected connection"))
    with pytest.raises(intake.IntakeError):
        with intake._readonly_target({"target": target}, protected_test_root):
            pytest.fail("unexpected target")


@pytest.mark.parametrize("identity_change", ["database", "system_id", "tls", "read_only"])
def test_target_identity_mismatch_rejected_with_readonly_tls(protected_test_root, monkeypatch, identity_change):
    import psycopg

    root = protected_test_root
    cert = root / "synthetic-ca.crt"
    cert.write_bytes(b"synthetic certificate placeholder")
    for name in list(os.environ):
        if name.upper().startswith("PG"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XACIONA_REPRESENTATIVE_MIGRATOR_PASSWORD", "synthetic")
    target = {"host": "127.0.0.1", "port": 5439, "database": "xaciona_pg42_rehearsal_123456789abc_test",
              "system_identifier": "123", "disposable_attested": True, "ca_certificate": str(cert),
              "ca_sha256": intake._sha(cert)}
    identity = {"db": target["database"], "role": "xaciona_migrator", "host": "127.0.0.1", "port": 5439,
                "tls": True, "system_id": "123", "read_only": "on", "version": 180000}
    field = "db" if identity_change == "database" else identity_change
    identity[field] = {"database": "other", "system_id": "456", "tls": False, "read_only": "off"}[identity_change]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, _query):
            return self

        def fetchone(self):
            return identity

    def connect(**kwargs):
        assert kwargs["sslmode"] == "verify-full" and kwargs["gssencmode"] == "disable"
        assert "default_transaction_read_only=on" in kwargs["options"]
        return Connection()

    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(intake.IntakeError, match="target_identity_mismatch"):
        with intake._readonly_target({"target": target}, root):
            pytest.fail("mismatched identity accepted")
