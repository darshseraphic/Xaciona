"""Structural checks for XACIONA's automatic Windows PostgreSQL startup.

These tests validate wiring and fail-safe policy. Actual Windows UAC, DPAPI,
service management, EDB installer execution and live PostgreSQL verification
remain part of the Windows acceptance test matrix.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START_BAT = (ROOT / "start.bat").read_text(encoding="ascii")
START_SH = (ROOT / "start.sh").read_text(encoding="utf-8")
WINDOWS_SCRIPTS = ROOT / "scripts" / "database" / "windows"
BOOTSTRAP = (ROOT / "scripts" / "bootstrap" / "windows" / "bootstrap-xaciona.ps1").read_text(encoding="utf-8-sig")
ORCHESTRATOR = (WINDOWS_SCRIPTS / "ensure-postgresql-stack.ps1").read_text(encoding="utf-8")
PROVISIONER = (WINDOWS_SCRIPTS / "ensure-postgresql.ps1").read_text(encoding="utf-8-sig")


def test_batch_launcher_runs_the_complete_bootstrap_on_normal_double_click():
    bootstrap_call = 'bootstrap\\windows\\bootstrap-xaciona.ps1'
    assert bootstrap_call in START_BAT
    assert START_BAT.index(bootstrap_call) < START_BAT.index('run.py --https %*')
    assert 'if /I "%~1"=="--prepare-postgresql" goto prepare_postgresql' in START_BAT
    assert 'if /I "%~1"=="--download-postgresql" goto download_postgresql' in START_BAT
    assert 'if /I "%~1"=="--sqlite-only" goto sqlite_only' in START_BAT
    assert 'set "XACIONA_SKIP_POSTGRESQL_SETUP=1"' in START_BAT
    assert 'set "XACIONA_DB_BACKEND=sqlite"' in START_BAT
    assert '".venv\\Scripts\\python.exe" run.py --https %*' in START_BAT
    assert 'Usage: start.bat [--help' in START_BAT


def test_bootstrap_automatically_invokes_postgresql_stack_but_keeps_sqlite_active():
    assert "ensure-postgresql-stack.ps1" in BOOTSTRAP
    assert "XACIONA_SKIP_POSTGRESQL_SETUP" in BOOTSTRAP
    assert "PostgreSQLProvisioning = $postgreSQLProvisioning" in BOOTSTRAP
    assert "ActiveDatabaseBackend = 'sqlite'" in BOOTSTRAP
    assert "PG-3.6 through PG-3.9 and PG-10 acceptance" in BOOTSTRAP


def test_postgresql_stack_contains_the_full_automatic_provisioning_path():
    for required in (
        "detect-postgresql.ps1",
        "ensure-postgresql.ps1",
        "ensure-postgresql-service.ps1",
        "initialize-xaciona-database.ps1",
        "postgresql_schema.sql",
        "apply-postgresql-migrations.ps1",
        "--schema-check",
        "--compatibility-smoke",
        "-Verb RunAs",
        "ExpectedUserSid",
        "Get-XacionaProtectedCredential",
        "PG33Schema = 'Valid'",
        "PG34Migration = 'UpToDate'",
        "PG35LiveCompatibility = 'Passed'",
    ):
        assert required in ORCHESTRATOR
    assert "resolve-installer.ps1" in PROVISIONER
    assert "install-postgresql.ps1" in PROVISIONER


def test_postgresql_stack_reuses_only_explicitly_supported_canonical_profiles():
    assert "$Inventory.Status -ne 'Compatible'" in ORCHESTRATOR
    assert "not eligible for automatic reuse" in ORCHESTRATOR
    assert "Existing EDB NetworkService profile" in ORCHESTRATOR
    assert "XACIONA dedicated service profile" in ORCHESTRATOR
    assert "Program Files\\18" not in ORCHESTRATOR  # canonical path is derived from ProgramFiles\PostgreSQL\18
    assert "canonical PostgreSQL port 5432 is already occupied" in ORCHESTRATOR
    assert "currentPort -notin @(5432, 5433)" in ORCHESTRATOR


def test_one_click_orchestrator_does_not_delete_legacy_cluster_or_switch_application_backend():
    assert "ApplicationBackendChanged = $false" in ORCHESTRATOR
    assert "ActiveApplicationDatabase = 'SQLite'" in ORCHESTRATOR
    assert "SQLiteChanged = $false" in ORCHESTRATOR
    assert "ProgramDataClusterDeleted = $false" in ORCHESTRATOR
    assert "ProgramDataClusterDeleted = $false" in ORCHESTRATOR
    assert "Remove-Item" not in ORCHESTRATOR


def test_postgresql_defaults_use_the_canonical_program_files_data_directory():
    for name in (
        "ensure-postgresql.ps1",
        "ensure-postgresql-service.ps1",
        "initialize-xaciona-database.ps1",
        "install-postgresql.ps1",
    ):
        text = (WINDOWS_SCRIPTS / name).read_text(encoding="utf-8-sig")
        assert "Join-Path $env:ProgramFiles 'PostgreSQL\\18\\data'" in text


def test_shell_launcher_keeps_windows_postgresql_provisioning_opt_in_and_non_destructive():
    assert '[ "${1:-}" = "--prepare-postgresql" ]' in START_SH
    assert "currently supported on 64-bit Windows only" in START_SH
    assert "No installation, service, database, credential, or application configuration was changed." in START_SH
    assert 'exec .venv/bin/python run.py --https "$@"' in START_SH


def test_orchestrator_runs_database_setup_in_dependency_order():
    order = [
        "Detecting PostgreSQL installation and port ownership",
        "Initializing or verifying XACIONA database roles and credentials",
        "Validating or deploying the PG-3.3 application schema",
        "Applying or verifying PG-3.4 versioned migrations",
        "Running live PG-3.5 SQL compatibility smoke checks",
    ]
    positions = [ORCHESTRATOR.index(item) for item in order]
    assert positions == sorted(positions)
    assert "ApplicationBackendChanged = $false" in ORCHESTRATOR
    assert "ActiveApplicationDatabase = 'SQLite'" in ORCHESTRATOR


def test_default_startup_does_not_require_manual_postgresql_commands():
    # The default branch invokes the bootstrap; the bootstrap invokes the
    # complete PostgreSQL orchestrator before run.py. Explicit flags are only
    # alternate/operator modes, not prerequisites for normal startup.
    assert 'if /I "%~1"=="--prepare-postgresql" goto prepare_postgresql' in START_BAT
    default_start = START_BAT[:START_BAT.index(':download_postgresql')]
    assert r'bootstrap\windows\bootstrap-xaciona.ps1' in default_start
    assert 'run.py --https %*' in default_start
    assert 'ensure-postgresql-stack.ps1' in BOOTSTRAP
    assert 'XACIONA_SKIP_POSTGRESQL_SETUP' in BOOTSTRAP
