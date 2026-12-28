from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.database.pg9_recovery_verify import (
    PG93Error,
    _validate_restart_attestation,
    build_durable_data_manifest,
    compare_manifests,
)


def _make_data_root(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "audit.key").write_bytes(b"a" * 32)
    (root / "rate_limit.key").write_bytes(b"r" * 32)
    (root / "totp.key").write_bytes(b"t" * 32)
    (root / "files").mkdir(exist_ok=True)
    (root / "files" / "payload-1").write_bytes(b"payload-data")
    (root / "uploads_tmp").mkdir(exist_ok=True)
    (root / "uploads_tmp" / "incomplete.chunk").write_bytes(b"transient")
    return root


def test_pg93_manifest_includes_keys_and_durable_files_but_excludes_transient_uploads(tmp_path):
    root = _make_data_root(tmp_path / "data")
    manifest = build_durable_data_manifest(root)
    assert set(manifest) == {"audit.key", "rate_limit.key", "totp.key", "files/payload-1"}
    assert all(len(value["sha256"]) == 64 for value in manifest.values())


def test_pg93_manifest_requires_all_cryptographic_keys(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    (root / "audit.key").write_bytes(b"a" * 32)
    with pytest.raises(PG93Error, match="Required cryptographic key"):
        build_durable_data_manifest(root)


def test_pg93_manifest_rejects_symlink_in_durable_files(tmp_path):
    root = _make_data_root(tmp_path / "data")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    link = root / "files" / "linked.bin"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not available for this test account/platform")
    with pytest.raises(PG93Error, match="symbolic link"):
        build_durable_data_manifest(root)


def test_pg93_manifest_comparison_detects_missing_or_changed_entries_without_revealing_paths():
    source = {
        "audit.key": {"bytes": 32, "sha256": "a" * 64},
        "files/private-name": {"bytes": 5, "sha256": "b" * 64},
    }
    restored = {
        "audit.key": {"bytes": 32, "sha256": "a" * 64},
        "files/private-name": {"bytes": 6, "sha256": "c" * 64},
    }
    result = compare_manifests(source, restored)
    assert result["matches"] is False
    assert result["mismatch_entry_count"] == 1
    assert "private-name" not in json.dumps(result)


def test_pg93_manifest_comparison_passes_exact_copy():
    manifest = {"audit.key": {"bytes": 32, "sha256": "a" * 64}}
    result = compare_manifests(manifest, manifest.copy())
    assert result["matches"] is True
    assert result["mismatch_entry_count"] == 0


def test_pg93_restart_attestation_requires_all_checks(tmp_path):
    report = tmp_path / "restart.json"
    report.write_text(json.dumps({
        "phase": "PG-9.3",
        "mode": "controlled_restart_recovery_drill",
        "status": "passed",
        "target": {"database": "xaciona_pg42_test"},
        "checks": {
            "postgresql_accepted_after_restart": True,
            "application_pool_reconnected_after_restart": True,
            "read_query_succeeded_after_restart": True,
            "no_unexpected_application_row_writes": True,
        },
        "production_cutover_authorized": False,
    }), encoding="utf-8")
    assert _validate_restart_attestation(report, "xaciona_pg42_test") is True


def test_pg93_restart_attestation_rejects_wrong_database_or_incomplete_check(tmp_path):
    report = tmp_path / "restart.json"
    report.write_text(json.dumps({
        "phase": "PG-9.3",
        "mode": "controlled_restart_recovery_drill",
        "status": "passed",
        "target": {"database": "xaciona_pg42_other_test"},
        "checks": {
            "postgresql_accepted_after_restart": True,
            "application_pool_reconnected_after_restart": True,
            "read_query_succeeded_after_restart": True,
            "no_unexpected_application_row_writes": False,
        },
        "production_cutover_authorized": False,
    }), encoding="utf-8")
    assert _validate_restart_attestation(report, "xaciona_pg42_test") is False


def test_pg93_restart_attestation_requires_cutover_to_remain_unauthorized(tmp_path):
    report = tmp_path / "restart.json"
    report.write_text(json.dumps({
        "phase": "PG-9.3",
        "mode": "controlled_restart_recovery_drill",
        "status": "passed",
        "target": {"database": "xaciona_pg42_test"},
        "checks": {
            "postgresql_accepted_after_restart": True,
            "application_pool_reconnected_after_restart": True,
            "read_query_succeeded_after_restart": True,
            "no_unexpected_application_row_writes": True,
        },
        "production_cutover_authorized": True,
    }), encoding="utf-8")
    assert _validate_restart_attestation(report, "xaciona_pg42_test") is False


def test_pg93_table_count_probe_starts_read_only(monkeypatch):
    from contextlib import contextmanager
    from app.database.config import DatabaseSettings
    from scripts.database.pg9_recovery_verify import _table_counts
    import app.database.backends.postgresql as postgresql_module

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
        def fetchone(self):
            return self.rows[0] if self.rows else None
        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self):
            self.queries = []
        def execute(self, sql, params=None):
            self.queries.append(sql)
            normalized = sql.lower()
            if normalized.startswith("show transaction_read_only"):
                return Cursor([("on",)])
            if "information_schema.tables" in normalized:
                return Cursor([("example_table",)])
            if normalized.startswith('select count(*) from xaciona."example_table"'):
                return Cursor([(3,)])
            return Cursor([])

    class Backend:
        instance = None
        def __init__(self, settings):
            self.connection = Connection()
            self.closed = False
            Backend.instance = self
        @contextmanager
        def transaction(self):
            yield self.connection
        def close(self):
            self.closed = True

    monkeypatch.setattr(postgresql_module, "PostgreSQLBackend", Backend)
    settings = DatabaseSettings(
        backend="postgresql", data_dir=Path("."), sqlite_path=Path("test.db"), sqlite_timeout=1.0,
        postgres_host="127.0.0.1", postgres_port=5432, postgres_database="xaciona_pg93_restore_abcdef123456_test",
        postgres_user="xaciona_migrator", postgres_password="not-a-real-secret",
    )
    assert _table_counts(settings, "xaciona_pg42_test") == {"example_table": 3}
    assert Backend.instance.connection.queries[0] == "SET TRANSACTION READ ONLY"
    assert Backend.instance.closed is True


def test_pg93_file_reference_probe_starts_read_only(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from app.database.config import DatabaseSettings
    from scripts.database.pg9_recovery_verify import _file_reference_check
    import app.database.backends.postgresql as postgresql_module

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
        def fetchone(self):
            return self.rows[0] if self.rows else None
        def fetchall(self):
            return self.rows

    class Connection:
        def __init__(self):
            self.queries = []
        def execute(self, sql, params=None):
            self.queries.append(sql)
            if sql.lower().startswith("show transaction_read_only"):
                return Cursor([("on",)])
            if sql.lower().startswith("select id, size from xaciona.files"):
                return Cursor([])
            return Cursor([])

    class Backend:
        instance = None
        def __init__(self, settings):
            self.connection = Connection()
            self.closed = False
            Backend.instance = self
        @contextmanager
        def transaction(self):
            yield self.connection
        def close(self):
            self.closed = True

    monkeypatch.setattr(postgresql_module, "PostgreSQLBackend", Backend)
    settings = DatabaseSettings(
        backend="postgresql", data_dir=Path("."), sqlite_path=Path("test.db"), sqlite_timeout=1.0,
        postgres_host="127.0.0.1", postgres_port=5432, postgres_database="xaciona_pg93_restore_abcdef123456_test",
        postgres_user="xaciona_migrator", postgres_password="not-a-real-secret",
    )
    result = _file_reference_check(settings, "xaciona_pg93_restore_abcdef123456_test", tmp_path)
    assert result["database_file_reference_count"] == 0
    assert Backend.instance.connection.queries[0] == "SET TRANSACTION READ ONLY"
    assert Backend.instance.closed is True
