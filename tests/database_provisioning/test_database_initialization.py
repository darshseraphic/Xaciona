"""Structural safety checks for PG-2.6/PG-2.7 Windows database initialization.

These tests do not execute PowerShell or PostgreSQL. The Pester suite and a real
Windows/PostgreSQL integration run remain required for platform acceptance.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "database" / "windows"
INIT = (SCRIPTS / "initialize-xaciona-database.ps1").read_text(encoding="utf-8")
CREDENTIALS = (SCRIPTS / "Xaciona.PostgreSQLCredentials.psm1").read_text(encoding="utf-8")
SERVICE = (SCRIPTS / "ensure-postgresql-service.ps1").read_text(encoding="utf-8")
INSTALL = (SCRIPTS / "install-postgresql.ps1").read_text(encoding="utf-8")


def test_initializer_requires_verified_managed_service_before_database_changes():
    assert "ensure-postgresql-service.ps1" in INIT
    assert "-Action Status" in INIT
    assert "Status -ne 'Ready'" in INIT
    assert "ServiceName -ne $ServiceName" in INIT
    assert "PG_VERSION" in INIT


def test_database_and_roles_have_separate_least_privilege_responsibilities():
    for role in ("xaciona_owner", "xaciona_migrator", "xaciona_app"):
        assert role in INIT
    assert "NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in INIT
    assert "LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS" in INIT
    assert "WITH ADMIN FALSE, INHERIT FALSE, SET TRUE" in INIT
    assert "CREATE SCHEMA IF NOT EXISTS xaciona AUTHORIZATION xaciona_owner" in INIT


def test_initializer_is_idempotent_and_never_drops_or_resets_existing_objects():
    upper = INIT.upper()
    assert "WHERE NOT EXISTS (SELECT 1 FROM PG_ROLES" in upper
    assert "WHERE NOT EXISTS (SELECT 1 FROM PG_DATABASE" in upper
    assert "CREATE SCHEMA IF NOT EXISTS" in upper
    assert "DROP DATABASE" not in upper
    assert "DROP ROLE" not in upper
    assert "ALTER ROLE" not in upper
    assert "PASSWORD NULL" not in upper


def test_existing_database_role_and_schema_ownership_are_checked_before_reuse():
    assert "existing xaciona database has an unexpected owner or encoding" in INIT
    assert "existing xaciona schema is owned by" in INIT
    assert "does not match XACIONA's least-privilege role policy" in INIT
    assert "Existing membership links involving XACIONA-managed roles" in INIT
    assert "WHERE granted_role.rolname IN" in INIT
    assert "OR member_role.rolname IN" in INIT


def test_passwords_are_never_passed_in_psql_arguments_or_written_as_sql_files():
    assert "RedirectStandardInput = $true" in INIT
    assert "StandardInput.Write($SqlText)" in INIT
    assert "EnvironmentVariables['PGPASSWORD']" in INIT
    assert "Arguments =" in INIT
    assert "-f " in INIT  # PowerShell string formatting only; no psql -f/SQL-file invocation.
    assert "WriteAllText" not in INIT
    assert "NoPasswordsLogged = $true" in INIT


def test_stored_credentials_use_current_user_dpapi_and_restricted_acl():
    assert "ConvertFrom-SecureString -SecureString $secure" in CREDENTIALS
    assert "ConvertTo-SecureString -String $protectedText" in CREDENTIALS
    assert "Set-XacionaPrivateDirectoryAcl" in CREDENTIALS
    assert "Set-XacionaPrivateFileAcl" in CREDENTIALS
    assert "provider = 'windows-dpapi'" in CREDENTIALS
    assert "protection_scope = 'CurrentUser'" in CREDENTIALS
    assert "-Key" not in CREDENTIALS
    assert "-SecureKey" not in CREDENTIALS


def test_existing_credentials_are_never_silently_replaced_or_rotated():
    assert "Refusing to replace it" in CREDENTIALS
    assert "Move-Item -LiteralPath $temporaryPath -Destination $path -ErrorAction Stop" in CREDENTIALS
    assert "Get-OrCreate-XacionaProtectedCredential" in INIT
    assert "FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_app' }" in INIT
    assert "FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_migrator' }" in INIT
    assert "FunctionName 'Get-OrCreate-XacionaProtectedCredential'" in INIT


def test_passwords_and_database_changes_stay_out_of_logs_and_sql_temp_files():
    for output_property in ("CredentialFiles", "CredentialIndex", "NoPasswordsLogged"):
        assert output_property in INIT
    assert "Write-Host" not in INIT
    assert "postgresql-initialization.lock" in INIT
    assert "FileShare]::None" in INIT


def test_application_credential_is_verified_to_have_connect_only_at_initial_baseline():
    assert "has_database_privilege('xaciona_app', 'xaciona', 'CONNECT')" in INIT
    assert "has_database_privilege('xaciona_app', 'xaciona', 'TEMPORARY')" in INIT
    assert "has_schema_privilege('xaciona_app', 'xaciona', 'USAGE')" in INIT
    assert "has_schema_privilege('xaciona_app', 'xaciona', 'CREATE')" in INIT
    assert "has_database_privilege('xaciona_migrator', 'xaciona', 'CREATE')" in INIT
    assert "CONNECT only at PG-2.6 baseline" in INIT
    assert "preserved for forward compatibility" in INIT


def test_both_login_credentials_are_authenticated_after_provisioning():
    assert "-User 'xaciona_app'" in INIT
    assert "-User 'xaciona_migrator'" in INIT
    assert "SET ROLE xaciona_owner" in INIT
    assert "could not authenticate" in INIT


def test_installer_and_service_manager_share_the_same_credential_provider():
    assert "Xaciona.PostgreSQLCredentials.psd1" in INSTALL
    assert "FunctionName 'Get-OrCreate-XacionaProtectedCredential'" in INSTALL
    assert "Xaciona.PostgreSQLCredentials.psd1" in SERVICE
    assert "FunctionName 'Get-XacionaProtectedCredential'" in SERVICE
    assert "ConvertTo-SecureString -String $encryptedText" not in SERVICE

