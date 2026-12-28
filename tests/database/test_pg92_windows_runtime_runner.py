from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = PROJECT_ROOT / "scripts" / "database" / "windows" / "PG9-Run-RuntimeAcceptance.ps1"


def _runner_text() -> str:
    return RUNNER.read_text(encoding="utf-8-sig")


def test_pg92_runner_applies_pending_migrations_0007_and_0008_to_the_disposable_clone():
    source = _runner_text()
    clone_baseline = source.index("$BaselineLedger = & $Psql")
    prepare = source.index("$MigrationProcess = Start-Process")
    final_ledger = source.index("$LedgerDetails = & $Psql")
    runtime_tests = source.index("$TestProcess = Start-Process")

    assert "pg92_prepare_runtime_clone.py" in source
    assert "XACIONA_DB_USER='xaciona_migrator'" in source
    assert "XACIONA_DB_USER='xaciona_app'" in source
    assert "0001,0002,0003,0004,0005,0006" in source
    assert "baseline.current_version -ne '0006'" in source
    assert "baseline.pending_versions -join ','" in source
    assert "-ne '0007,0008'" in source
    assert "result.current_version -ne '0008'" in source
    assert "migrations_applied" in source
    assert "0006-to-0008 transition" in source
    assert "0008:pg92_scoped_member_account_cleanup" in source
    assert clone_baseline < prepare < final_ledger < runtime_tests


def test_pg92_runner_keeps_historical_pg91_report_separate_from_live_clone_baseline():
    source = _runner_text()
    assert "$PgLedger.current_version -ne '0005'" in source
    assert "PG-9.1 evidence does not confirm migration 0005" in source
    assert "Disposable runtime clone must begin at the exact live staging baseline 0001-0006" in source


def test_pg92_runner_records_migration_preparation_and_restores_environment():
    source = _runner_text()
    assert "pg92_migration_preparation=$MigrationPreparation" in source
    assert "'PYTHONPATH'" in source
    assert "foreach ($Name in $EnvNames) { [Environment]::SetEnvironmentVariable($Name, $OldEnv[$Name], 'Process') }" in source
    assert "source_staging_database_modified=$false" in source
    assert "sqlite_source_modified=$false" in source
    assert "production_cutover_authorized=$false" in source
