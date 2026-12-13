"""Structural safety checks for the Windows PG-2.4/PG-2.5 adapters.

These complement, but do not replace, Windows/Pester/integration tests.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "database" / "windows"
INSTALL = (SCRIPTS / "install-postgresql.ps1").read_text(encoding="utf-8")
CREDENTIALS = (SCRIPTS / "Xaciona.PostgreSQLCredentials.psm1").read_text(encoding="utf-8")
SERVICE = (SCRIPTS / "ensure-postgresql-service.ps1").read_text(encoding="utf-8")
DETECT = (SCRIPTS / "detect-postgresql.ps1").read_text(encoding="utf-8-sig")


def test_installer_requires_uac_for_the_install_worker():
    assert "-Verb RunAs" in INSTALL
    assert "Test-IsAdministrator" in INSTALL
    assert "-Elevated" in INSTALL
    assert "ExpectedUserSid" in INSTALL
    assert "elevated under a different Windows account" in INSTALL


def test_installer_reverifies_hash_and_authenticode_before_execution():
    assert "Get-FileHash" in INSTALL
    assert "Test-XacionaAuthenticodeSignature" in INSTALL
    assert "installer no longer matches the pinned SHA-256" in INSTALL


def test_installer_passes_secrets_only_through_acl_protected_option_file():
    assert "superpassword=' + $superPassword" in INSTALL
    assert "servicepassword=' + $servicePassword" in INSTALL
    assert "Set-XacionaPrivateFileAcl" in INSTALL
    assert "'--optionfile'" in INSTALL
    assert "$installerArguments = @(" in INSTALL
    assert "'--debuglevel'" in INSTALL
    assert "'--debugtrace'" in INSTALL
    assert "superpassword=$superPassword" not in INSTALL
    assert "servicepassword=$servicePassword" not in INSTALL


def test_installer_uses_only_server_and_command_line_tools():
    assert "enable-components=server,commandlinetools" in INSTALL
    assert "pgAdmin" not in INSTALL
    assert "stackbuilder" not in INSTALL


def test_installer_fails_closed_for_existing_or_ambiguous_instances():
    assert "$inventory.Status -ne 'NotInstalled'" in INSTALL
    assert "InstanceCount" in INSTALL
    assert "will not stop or reconfigure those processes" in INSTALL



def test_installer_only_reuses_the_exact_xaciona_owned_instance():
    assert "exact XACIONA-managed service and paths" in INSTALL
    assert "actualBinaryDirectory.Equals($expectedBinaryDirectory" in INSTALL
    assert "actualDataDirectory.Equals($DataDirectory" in INSTALL
    assert "[int]$existing.Port -ne $Port" in INSTALL
    assert "ReusedExistingInstallation = $true" in INSTALL

def test_installer_persists_bootstrap_secret_with_shared_dpapi_provider():
    assert "Xaciona.PostgreSQLCredentials.psd1" in INSTALL
    assert "FunctionName 'Get-OrCreate-XacionaProtectedCredential'" in INSTALL
    assert "-FunctionName 'Get-OrCreate-XacionaProtectedCredential'" in INSTALL
    assert "-ArgumentTable @{ RoleName = 'postgres' }" in INSTALL
    assert "postgresql-superuser-bootstrap.dpapi" in CREDENTIALS
    assert "ConvertFrom-SecureString -SecureString $secure" in CREDENTIALS
    assert "Set-XacionaPrivateDirectoryAcl" in CREDENTIALS
    assert "Set-XacionaPrivateFileAcl" in CREDENTIALS


def test_service_manager_validates_the_exact_service_paths_and_account():
    assert "Get-XacionaPostgreSQLServiceCommandDetails" in SERVICE
    assert "BinaryDirectory.Equals($expectedBinaryDirectory" in SERVICE
    assert "DataDirectory.Equals($DataDirectory" in SERVICE
    assert "-notmatch ('(?i)(?:^|\\\\)'" in SERVICE


def test_service_manager_enforces_loopback_and_scram():
    assert "listen_addresses = '127.0.0.1'" in SERVICE
    assert "password_encryption = 'scram-sha-256'" in SERVICE
    assert "host all all 127.0.0.1/32 scram-sha-256" in SERVICE
    assert "Assert-XacionaEffectivePostgreSQLSettings" in SERVICE


def test_service_manager_waits_for_service_and_postgres_readiness():
    assert "Set-Service -Name $ServiceName -StartupType Automatic" in SERVICE
    assert "must not be a reparse point" in SERVICE
    assert "Wait-XacionaServiceState" in SERVICE
    assert "pg_isready.exe" in SERVICE
    assert "127.0.0.1" in SERVICE


def test_service_manager_does_not_manage_unrelated_services():
    assert "does not point to the XACIONA-managed PostgreSQL installation" in SERVICE
    assert "Stop-Service -Name $ServiceName" in SERVICE
    assert "Stop-Service -Name '*'" not in SERVICE
    assert "-not [Environment]::Is64BitProcess" in SERVICE


def test_service_manager_preserves_original_configuration_and_fails_on_auto_conflict():
    assert ".xaciona-pg25.bak" in SERVICE
    assert "postgresql.auto.conf overrides listen_addresses" in SERVICE
    assert "postgresql.auto.conf overrides password_encryption" in SERVICE
    assert "postgresql.auto.conf overrides the configured PostgreSQL port" in SERVICE


def test_detector_verifies_service_process_tree_when_windows_hides_executable_path():
    assert "function Test-ListenerOwnedByDetectedService" in DETECT
    assert "ListenerOwner.ExecutablePath" in DETECT
    assert "ListenerOwner.ProcessName" in DETECT
    assert "ListenerOwner.ParentProcessId" in DETECT
    assert "Candidate.ServiceProcessId" in DETECT
    assert "Win32_Service" in DETECT
    assert "Win32_Process" in DETECT
    assert "pg_ctl.exe" in DETECT
    assert "postgres.exe" in DETECT
    assert "serviceParts.DataDirectory" in DETECT
    assert "TrimEnd([char[]]@([char]92))" in DETECT
    assert "TrimEnd('')" not in DETECT
    assert "VerifiedServiceProcessTree" in DETECT


def test_detector_still_fails_closed_when_listener_cannot_be_correlated_to_exact_service():
    assert "$listenerMatchesServiceProcessTree = Test-ListenerOwnedByDetectedService" in DETECT
    assert "$listenerMatchesDetectedPostgres = ($listenerPathMatchesCandidate -or $listenerMatchesServiceProcessTree)" in DETECT
    assert "$listenerIsUnverified = ($tcpListener -and -not $listenerMatchesDetectedPostgres)" in DETECT
    assert "ListenerOwnerUnknown" in DETECT
    assert "elseif ($one.TcpListenerPresent -and $one.ListenerOwnerUnverified)" in DETECT
