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
        "safety": {
            "production_cutover_authorized": False,
            "service_restart_performed_by_tool": False,
            "database_writes_performed_by_tool": False,
        },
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
        "safety": {
            "production_cutover_authorized": True,
            "service_restart_performed_by_tool": False,
            "database_writes_performed_by_tool": False,
        },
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
    assert result["exclusion_identity_independently_verified"] is True
    assert result["all_missing_payloads_are_documented_pg6_exclusions"] is True
    assert result["historical_exclusion_payloads_now_present_count"] == 5
    assert result["raw_file_ids_in_manifest"] is False
    assert Backend.instance.connection.queries[0] == "SET TRANSACTION READ ONLY"
    assert Backend.instance.closed is True


# PG-9.3 migration-ledger reconciliation tests. These deliberately model a
# staging database at 0006 while this application build knows about 0007/0008.
def _pg93_migration_records(versions):
    from app.database.backends.postgresql_migrations import (
        POSTGRESQL_MIGRATIONS,
        _postgresql_migration_checksum,
        PostgreSQLMigrationRecord,
    )
    registry = {migration.version: migration for migration in POSTGRESQL_MIGRATIONS}
    return [
        PostgreSQLMigrationRecord(
            version=version,
            name=registry[version].name,
            checksum=_postgresql_migration_checksum(registry[version]),
            applied_at="2026-12-28T00:00:00+00:00",
            execution_time_ms=1,
        )
        for version in versions
    ]


def test_pg93_migration_ledger_accepts_valid_staging_prefix_behind_application_registry():
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS
    from scripts.database.pg9_recovery_verify import _migration_ledger_identity

    versions = [migration.version for migration in POSTGRESQL_MIGRATIONS[:6]]
    result = _migration_ledger_identity(_pg93_migration_records(versions), POSTGRESQL_MIGRATIONS)

    assert result["current_version"] == "0006"
    assert result["applied_versions"] == versions
    assert result["pending_versions"] == [migration.version for migration in POSTGRESQL_MIGRATIONS[6:]]
    assert result["up_to_date_with_application_registry"] is False
    assert len(result["ledger_sha256"]) == 64


def test_pg93_migration_ledger_rejects_non_contiguous_applied_versions():
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS
    from scripts.database.pg9_recovery_verify import PG93Error, _migration_ledger_identity

    versions = [migration.version for migration in POSTGRESQL_MIGRATIONS[:5]]
    versions.append(POSTGRESQL_MIGRATIONS[6].version)
    with pytest.raises(PG93Error, match="contiguous registry prefix"):
        _migration_ledger_identity(_pg93_migration_records(versions), POSTGRESQL_MIGRATIONS)


def test_pg93_migration_ledger_rejects_checksum_drift():
    from dataclasses import replace
    from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS
    from scripts.database.pg9_recovery_verify import PG93Error, _migration_ledger_identity

    records = _pg93_migration_records([POSTGRESQL_MIGRATIONS[0].version])
    records[0] = replace(records[0], checksum="0" * 64)
    with pytest.raises(PG93Error, match="does not match the registered checksum"):
        _migration_ledger_identity(records, POSTGRESQL_MIGRATIONS)


def test_pg93_migration_ledger_comparison_detects_difference_and_reports_only_hashes():
    import json
    from scripts.database.pg9_recovery_verify import compare_migration_ledgers

    source = {
        "current_version": "0006", "applied_count": 6,
        "ledger_sha256": "a" * 64,
        "records": [{"version": "0006", "name": "private-migration-name", "checksum": "b" * 64}],
    }
    restored = {
        "current_version": "0006", "applied_count": 6,
        "ledger_sha256": "c" * 64,
        "records": [{"version": "0006", "name": "private-migration-name", "checksum": "d" * 64}],
    }
    result = compare_migration_ledgers(source, restored)
    assert result["matches"] is False
    assert result["mismatch_count"] == 1
    assert "private-migration-name" not in json.dumps(result)


def test_pg93_migration_ledger_comparison_passes_exact_applied_history():
    from scripts.database.pg9_recovery_verify import compare_migration_ledgers

    records = [{"version": "0001", "name": "baseline", "checksum": "a" * 64}]
    ledger = {"current_version": "0001", "applied_count": 1, "ledger_sha256": "b" * 64, "records": records}
    result = compare_migration_ledgers(ledger, dict(ledger))
    assert result["matches"] is True
    assert result["mismatch_count"] == 0


def test_pg93_migration_snapshot_uses_read_only_transaction_and_target_database(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from app.database.config import DatabaseSettings
    import app.database.backends.postgresql as postgresql_module
    import app.database.backends.postgresql_migrations as migrations_module
    from scripts.database.pg9_recovery_verify import _migration_ledger_snapshot

    records = _pg93_migration_records([migration.version for migration in migrations_module.POSTGRESQL_MIGRATIONS[:6]])
    seen = {}

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
        def fetchone(self):
            return self.rows[0] if self.rows else None

    class Connection:
        def __init__(self):
            self.queries = []
        def execute(self, sql, params=None):
            self.queries.append(sql)
            if sql.lower().startswith("show transaction_read_only"):
                return Cursor([("on",)])
            return Cursor([])

    class Backend:
        def __init__(self, settings):
            seen["database"] = settings.postgres_database
            self.connection = Connection()
            seen["connection"] = self.connection
            self.closed = False
        @contextmanager
        def transaction(self):
            yield self.connection
        def close(self):
            self.closed = True
            seen["closed"] = True

    monkeypatch.setattr(postgresql_module, "PostgreSQLBackend", Backend)
    monkeypatch.setattr(
        migrations_module,
        "postgresql_migration_status",
        lambda connection, backend: SimpleNamespace(applied=records),
    )
    settings = DatabaseSettings(
        backend="postgresql", data_dir=Path("."), sqlite_path=Path("test.db"), sqlite_timeout=1.0,
        postgres_host="127.0.0.1", postgres_port=5432, postgres_database="xaciona_pg93_restore_abcdef123456_test",
        postgres_user="xaciona_migrator", postgres_password="not-a-real-secret",
    )

    result = _migration_ledger_snapshot(settings, "xaciona_pg42_test")

    assert seen["database"] == "xaciona_pg42_test"
    assert seen["closed"] is True
    assert result["current_version"] == "0006"
    assert seen["connection"].queries[0] == "SET TRANSACTION READ ONLY"


def test_pg93_recovery_runner_keeps_pg91_historical_and_requires_passed_pg92_report():
    runner = Path(__file__).resolve().parents[2] / "scripts" / "database" / "windows" / "PG9-Run-RecoveryAcceptance.ps1"
    text = runner.read_text(encoding="utf-8")
    assert "PG91-cross-system-*.json" in text
    assert "$Pg91Ledger.current_version -ne '0005'" in text
    assert "PG92-runtime-*.json" in text
    assert "$Pg92.status -ne 'passed'" in text
    assert "$Pg92.source_staging_database -ne $PostgreSQLDatabase" in text
    assert "source_staging_database_modified -ne $false" in text
    assert "Do not hard-code the current staging ledger version here" in text
    assert "$MigrationText" not in text
    assert text.index("$Pg92.status -ne 'passed'") < text.index("New-Item -ItemType Directory -Path $WorkDir")


def test_pg93_exact_pg6_waived_file_identities_match_historical_manifest():
    from scripts.database.pg9_recovery_verify import reconcile_pg6_waived_file_exclusions

    # SHA-256 digests of the five raw file IDs in the accepted PG-6 verify-only
    # report. The raw identifiers are deliberately not stored in the manifest.
    historical_hashes = [
        "49fc113c25e275705cf48dfe75de3fecff11e8cba316d1df105191a1597aa495",
        "1dea178bc257285d0e23847a52e81d4fd9f6577cbfb19a97143972199365026b",
        "710874b6a6149390b5a4c60324a05cc9ec940f86eaf3b051124202f776d30216",
        "4c1d1580a22437dfe6e3ee84eb7337b3c73d5c33dc8a53f2b2f95a33c1bfac9e",
        "82ffde7a08a12d1c22d95ba157bdb0ecd3908cc3ded8e3e1b362c0e64bb1d11f",
    ]
    result = reconcile_pg6_waived_file_exclusions(historical_hashes)

    assert result["status"] == "passed"
    assert result["exclusion_identity_independently_verified"] is True
    assert result["all_missing_payloads_are_documented_pg6_exclusions"] is True
    assert result["matched_historical_exclusion_count"] == 5
    assert result["unclassified_missing_payload_count"] == 0
    assert result["missing_count_matches_documented_pg6_exclusion"] is True


def test_pg93_pg6_waiver_rejects_same_count_with_different_file_identities():
    from scripts.database.pg9_recovery_verify import reconcile_pg6_waived_file_exclusions

    # Equal counts are insufficient: all five IDs are deliberately unrelated.
    unrelated_hashes = [f"{index:064x}" for index in range(1, 6)]
    result = reconcile_pg6_waived_file_exclusions(unrelated_hashes)

    assert result["status"] == "blocked"
    assert result["missing_count_matches_documented_pg6_exclusion"] is False
    assert result["exclusion_identity_independently_verified"] is False
    assert result["unclassified_missing_payload_count"] == 5


def test_pg93_pg6_waiver_allows_only_subset_of_known_missing_payloads():
    from scripts.database.pg9_recovery_verify import reconcile_pg6_waived_file_exclusions

    result = reconcile_pg6_waived_file_exclusions([
        "49fc113c25e275705cf48dfe75de3fecff11e8cba316d1df105191a1597aa495",
        "1dea178bc257285d0e23847a52e81d4fd9f6577cbfb19a97143972199365026b",
    ])

    assert result["status"] == "passed"
    assert result["exclusion_identity_independently_verified"] is True
    assert result["matched_historical_exclusion_count"] == 2
    assert result["historical_exclusion_payloads_now_present_count"] == 3
    assert result["missing_count_matches_documented_pg6_exclusion"] is False


def test_pg93_pg6_waiver_manifest_rejects_corrupt_or_incomplete_manifest(tmp_path):
    from scripts.database.pg9_recovery_verify import PG93Error, reconcile_pg6_waived_file_exclusions

    corrupt = tmp_path / "pg6-waiver.json"
    corrupt.write_text(json.dumps({"manifest_version": 1, "file_id_sha256": []}), encoding="utf-8")
    with pytest.raises(PG93Error, match="provenance or schema validation"):
        reconcile_pg6_waived_file_exclusions([], corrupt)


def test_pg93_restart_attestation_requires_tool_restart_and_database_writes_to_be_false(tmp_path):
    from scripts.database.pg9_recovery_verify import _validate_restart_attestation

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
        "safety": {
            "production_cutover_authorized": False,
            "service_restart_performed_by_tool": True,
            "database_writes_performed_by_tool": False,
        },
    }), encoding="utf-8")
    assert _validate_restart_attestation(report, "xaciona_pg42_test") is False
