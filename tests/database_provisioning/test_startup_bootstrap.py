"""Structural tests for PG-2.9/PG-2.10 one-click startup bootstrap."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "scripts/bootstrap/common/python-installer-manifest.json"
ENSURE_PYTHON = ROOT / "scripts/bootstrap/windows/ensure-python.ps1"
PYTHON_MODULE = ROOT / "scripts/bootstrap/windows/Xaciona.PythonBootstrap.psm1"
BOOTSTRAP = ROOT / "scripts/bootstrap/windows/bootstrap-xaciona.ps1"
START_BAT = ROOT / "start.bat"


def test_python_installer_manifest_is_pinned_to_official_signed_artifact():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    installer = manifest["installer"]
    assert manifest["product"] == "CPython"
    assert manifest["platform"] == "windows-x64"
    assert manifest["release"]["version"] == "3.14.11"
    assert installer["download_url"] == (
        "https://www.python.org/ftp/python/3.14.11/python-3.14.11-amd64.exe"
    )
    assert installer["filename"] == "python-3.14.11-amd64.exe"
    assert re.fullmatch(r"[a-f0-9]{64}", installer["sha256"])
    assert installer["authenticode"]["required"] is True
    assert installer["authenticode"]["expected_signer_simple_name"] == "Python Software Foundation"


def test_python_manifest_sha256_is_consistent_with_reviewed_pin_in_powershell_module():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    module = PYTHON_MODULE.read_text(encoding="utf-8")
    assert manifest["installer"]["sha256"] in module
    assert manifest["installer"]["download_url"] in module


def test_ensure_python_verifies_hash_and_authenticode_before_installing():
    script = ENSURE_PYTHON.read_text(encoding="utf-8")
    assert "Get-FileHash" in script
    assert "Get-AuthenticodeSignature" in script
    assert "Status -ne 'Valid'" in script
    assert "Start-Process" in script
    assert "InstallAllUsers=0" in script
    assert "TargetDir" in script
    assert "python-3.14.11-install.log" in script


def test_bootstrap_uses_local_venv_and_requirement_hash_to_avoid_reinstalling_every_launch():
    script = BOOTSTRAP.read_text(encoding="utf-8")
    assert "'.venv'" in script
    assert "Get-FileHash" in script
    assert ".xaciona-dependencies.json" in script
    assert "pip install" in script
    assert "pip check" in script


def test_one_click_batch_launcher_calls_bootstrap_before_running_application():
    script = START_BAT.read_text(encoding="ascii")
    bootstrap_call = 'bootstrap\\windows\\bootstrap-xaciona.ps1'
    assert bootstrap_call in script
    assert script.index(bootstrap_call) < script.index('run.py --https %*')
    assert 'python 3.10 or newer was not found' not in script.lower()
    assert 'if /I "%~1"=="--prepare-postgresql" goto prepare_postgresql' in script


def test_startup_prepares_postgresql_automatically_but_keeps_sqlite_as_application_backend():
    script = BOOTSTRAP.read_text(encoding="utf-8")
    stack = (ROOT / "scripts/database/windows/ensure-postgresql-stack.ps1").read_text(encoding="utf-8")
    assert "ensure-postgresql-stack.ps1" in script
    assert "XACIONA_SKIP_POSTGRESQL_SETUP" in script
    assert "if ($requestedBackend -eq 'postgresql')" in script
    assert "PG-3.6 through PG-3.9 and PG-10 acceptance" in script
    assert "PostgreSQLProvisioning = $postgreSQLProvisioning" in script
    for required in (
        "ensure-postgresql.ps1", "initialize-xaciona-database.ps1",
        "postgresql_schema.sql", "apply-postgresql-migrations.ps1",
        "--schema-check", "--compatibility-smoke", "ActiveApplicationDatabase = 'SQLite'",
    ):
        assert required in stack


def test_runtime_marker_contains_no_secrets_or_credentials():
    script = BOOTSTRAP.read_text(encoding="utf-8").lower()
    assert "password" not in script
    assert "credential" not in script
    assert "database_password" not in script


def test_python_bootstrap_ignores_windows_store_execution_aliases_and_managed_reparse_points():
    script = ENSURE_PYTHON.read_text(encoding="utf-8")
    assert r"\\WindowsApps\\" in script
    assert "ReparsePoint" in script
    assert "projectVenvPython" in script and ".venv\\Scripts\\python.exe" in script
    assert "Programs\\Python" in script
    assert "ProgramFiles" in script
    module = PYTHON_MODULE.read_text(encoding="utf-8")
    assert "import pip" in module and "import venv" in module
    assert "GetTempPath" in module and "-I $probePath" in module
    assert "-c $probe" not in module
    assert "python.exe" in script


def test_pg2_acceptance_harness_tests_startup_and_requires_explicit_postgresql_confirmation():
    harness = (ROOT / "tests/windows/Invoke-PG2Acceptance.ps1").read_text(encoding="utf-8")
    assert "Invoke-Pester -Path $pesterPath -PassThru" in harness
    assert "Invoke-PG2Acceptance" in harness or "PG-2.9/PG-2.10" in harness
    assert "start.bat --help" in harness
    assert "ShouldProcess" in harness
    assert "PowerShell\\Modules" in harness
    assert "-ProvisionPostgreSQL" in harness


def test_readme_describes_the_single_windows_entry_point_and_postgresql_boundary():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Double-click `start.bat`" in readme
    assert "does not add Python to the machine-wide `PATH`" in readme
    assert "start.bat --prepare-postgresql" in readme
    assert "automatically detects and prepares PostgreSQL 18" in readme
    assert "start.bat --sqlite-only" in readme
    assert "The application remains on SQLite" in readme
