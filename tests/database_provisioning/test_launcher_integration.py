"""Launcher integration checks for the explicit PG-2.8 provisioning mode.

These are structural tests. Windows UAC, PowerShell, PostgreSQL service and
DPAPI behaviour still require Windows runtime acceptance.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START_BAT = (ROOT / "start.bat").read_text(encoding="ascii")
START_SH = (ROOT / "start.sh").read_text(encoding="utf-8")
WINDOWS_SCRIPTS = ROOT / "scripts" / "database" / "windows"
ORCHESTRATOR = (WINDOWS_SCRIPTS / "ensure-postgresql.ps1").read_text(encoding="utf-8")


def test_batch_launcher_requires_an_explicit_postgresql_switch():
    assert 'if /I "%~1"=="--prepare-postgresql" goto prepare_postgresql' in START_BAT
    assert '"%PWSH%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\\database\\windows\\ensure-postgresql.ps1"' in START_BAT
    assert '".venv\\Scripts\\python.exe" run.py --https %*' in START_BAT
    assert "Usage: start.bat --prepare-postgresql" in START_BAT


def test_batch_launcher_runs_one_click_bootstrap_before_default_app_launch():
    bootstrap_call = 'bootstrap\\windows\\bootstrap-xaciona.ps1'
    assert START_BAT.index('if /I "%~1"=="--prepare-postgresql"') < START_BAT.index(bootstrap_call)
    assert START_BAT.index(bootstrap_call) < START_BAT.index('run.py --https %*')
    assert 'ensure-postgresql.ps1' not in START_BAT.split(":prepare_postgresql", 1)[0]
    assert 'XACIONA_NO_PAUSE' in START_BAT


def test_shell_launcher_reports_windows_only_provisioning_without_mutation():
    assert '[ "${1:-}" = "--prepare-postgresql" ]' in START_SH
    assert "currently supported on 64-bit Windows only" in START_SH
    assert "No installation, service, database, credential, or application configuration was changed." in START_SH
    assert 'exec .venv/bin/python run.py --https "$@"' in START_SH


def test_orchestrator_runs_detection_download_install_service_and_database_steps():
    for required in (
        "detect-postgresql.ps1",
        "resolve-installer.ps1",
        "install-postgresql.ps1",
        "ensure-postgresql-service.ps1",
        "initialize-xaciona-database.ps1",
        "-Verb RunAs",
        "ExpectedUserSid",
    ):
        assert required in ORCHESTRATOR


def test_orchestrator_fails_closed_on_unrecognized_installation_states():
    assert "$inventory.Status -eq 'NotInstalled'" in ORCHESTRATOR
    assert "$inventory.Status -eq 'Compatible'" in ORCHESTRATOR
    assert "is not eligible for automatic installation or reuse" in ORCHESTRATOR
    assert "will not automatically adopt or reconfigure it" in ORCHESTRATOR


def test_orchestrator_keeps_sqlite_active_and_never_rotates_or_deletes_data():
    assert "ApplicationBackendChanged = $false" in ORCHESTRATOR
    assert "ActiveApplicationDatabase = 'SQLite'" in ORCHESTRATOR
    assert "SQLiteChanged = $false" in ORCHESTRATOR
    assert "No automatic uninstall, database deletion, credential rotation, or SQLite migration was attempted." in ORCHESTRATOR
