[CmdletBinding()]
param(
    [string]$ExpectedWindowsIdentity,
    [string]$ReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.4.3 credential-store verification requires Windows and a loaded current-user profile.'
}

$CurrentIdentity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$SystemSid = 'S-1-5-18'
$SecretsDirectory = Join-Path (Join-Path $env:LOCALAPPDATA 'XACIONA') 'Secrets'
$ReportDirectory = Join-Path (Join-Path $env:LOCALAPPDATA 'XACIONA') 'PG9-Reports'
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
    $ReportPath = Join-Path $ReportDirectory ('PG943-credential-store-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $RunId + '.json')
}
$ReportDirectory = [System.IO.Path]::GetFullPath($ReportDirectory)
$ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
if (-not [string]::Equals([System.IO.Path]::GetDirectoryName($ReportPath), $ReportDirectory, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Credential-store reports must remain directly inside the local XACIONA PG9-Reports directory.'
}

$RoleFiles = @(
    [pscustomobject]@{ Role = 'xaciona_app'; File = 'postgresql-xaciona-app.dpapi'; Required = $true; Purpose = 'application_runtime' },
    [pscustomobject]@{ Role = 'xaciona_migrator'; File = 'postgresql-xaciona-migrator.dpapi'; Required = $false; Purpose = 'schema_migrations' },
    [pscustomobject]@{ Role = 'postgres'; File = 'postgresql-superuser-bootstrap.dpapi'; Required = $false; Purpose = 'controlled_administration' }
)

function Test-XacionaRestrictedAcl {
    param([Parameter(Mandatory)][string]$LiteralPath)

    $acl = Get-Acl -LiteralPath $LiteralPath -ErrorAction Stop
    if (-not $acl.AreAccessRulesProtected) { return $false }
    $rules = $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    $seen = @{}
    foreach ($rule in $rules) {
        $sid = $rule.IdentityReference.Value
        if ($sid -notin @($CurrentSid, $SystemSid)) { return $false }
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { return $false }
        $rights = [System.Security.AccessControl.FileSystemRights]$rule.FileSystemRights
        if (($rights -band [System.Security.AccessControl.FileSystemRights]::FullControl) -ne [System.Security.AccessControl.FileSystemRights]::FullControl) {
            return $false
        }
        $seen[$sid] = $true
    }
    return ($seen.ContainsKey($CurrentSid) -and $seen.ContainsKey($SystemSid))
}

$DirectoryExists = Test-Path -LiteralPath $SecretsDirectory -PathType Container
$DirectoryRegular = $false
$DirectoryAclRestricted = $false
if ($DirectoryExists) {
    $directoryItem = Get-Item -LiteralPath $SecretsDirectory -Force
    $DirectoryRegular = (($directoryItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)
    if ($DirectoryRegular) {
        try { $DirectoryAclRestricted = Test-XacionaRestrictedAcl -LiteralPath $SecretsDirectory } catch { $DirectoryAclRestricted = $false }
    }
}

$Results = @()
foreach ($RoleFile in $RoleFiles) {
    $Path = Join-Path $SecretsDirectory $RoleFile.File
    # Never traverse a missing, symlinked or reparse-point secrets directory.
    $Exists = $DirectoryRegular -and (Test-Path -LiteralPath $Path -PathType Leaf)
    $Regular = $false
    $AclRestricted = $false
    $DpapiVerified = $false
    $LastWriteUtc = $null
    $LengthBytes = $null
    if ($Exists) {
        $item = Get-Item -LiteralPath $Path -Force
        $Regular = (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0) -and -not $item.PSIsContainer
        if ($Regular) {
            $LastWriteUtc = $item.LastWriteTimeUtc.ToString('o')
            $LengthBytes = [int64]$item.Length
            try { $AclRestricted = Test-XacionaRestrictedAcl -LiteralPath $Path } catch { $AclRestricted = $false }
            $protectedText = $null
            $secureValue = $null
            try {
                $protectedText = [System.IO.File]::ReadAllText($Path).Trim()
                if ($protectedText -match '^01000000[0-9A-Fa-f]+$') {
                    $secureValue = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $protectedText -ErrorAction Stop
                    try { $DpapiVerified = ($secureValue.Length -ge 32) }
                    finally { $secureValue.Dispose() }
                }
            }
            catch {
                $DpapiVerified = $false
            }
            finally {
                $protectedText = $null
                $secureValue = $null
            }
        }
    }

    $roleStatus = if (-not $Exists) {
        if ($RoleFile.Required) { 'blocked_missing_required_credential' } else { 'not_present_in_runtime_profile' }
    }
    elseif (-not $Regular) { 'blocked_non_regular_or_reparse_file' }
    elseif (-not $AclRestricted) { 'blocked_acl_not_restricted' }
    elseif (-not $DpapiVerified) { 'blocked_dpapi_decryption_failed' }
    else { 'verified' }

    $Results += [pscustomobject]@{
        role = $RoleFile.Role
        purpose = $RoleFile.Purpose
        required_for_application_runtime = $RoleFile.Required
        file_present = $Exists
        regular_file = $Regular
        acl_restricted_to_current_user_and_system = $AclRestricted
        current_user_dpapi_decryption_verified = $DpapiVerified
        last_write_time_utc = $LastWriteUtc
        encrypted_file_size_bytes = $LengthBytes
        status = $roleStatus
        secret_material_reported = $false
    }
}

$IdentityMatch = $null
if (-not [string]::IsNullOrWhiteSpace($ExpectedWindowsIdentity)) {
    $IdentityMatch = [string]::Equals($CurrentIdentity, $ExpectedWindowsIdentity.Trim(), [StringComparison]::OrdinalIgnoreCase)
}
$RequiredApp = $Results | Where-Object { $_.role -eq 'xaciona_app' } | Select-Object -First 1
$PrivilegedCredentialsPresent = @($Results | Where-Object { $_.role -in @('xaciona_migrator', 'postgres') -and $_.file_present -eq $true }).Count -gt 0
$IdentityReady = ($IdentityMatch -eq $true)
$OverallStatus = if (-not $DirectoryExists -or -not $DirectoryRegular -or -not $DirectoryAclRestricted -or $RequiredApp.status -ne 'verified') {
    'blocked'
} elseif (-not $IdentityReady -or $PrivilegedCredentialsPresent) {
    'review_required'
} else {
    'credential_store_verified'
}

$Report = [ordered]@{
    report_version = 1
    phase = 'PG-9.4.3'
    mode = 'read_only_credential_store_verification'
    generated_at_utc = [DateTime]::UtcNow.ToString('o')
    current_windows_identity = $CurrentIdentity
    expected_windows_identity_supplied = (-not [string]::IsNullOrWhiteSpace($ExpectedWindowsIdentity))
    expected_windows_identity_matches = $IdentityMatch
    secrets_directory = [ordered]@{
        present = $DirectoryExists
        regular_directory = $DirectoryRegular
        acl_restricted_to_current_user_and_system = $DirectoryAclRestricted
    }
    credentials = $Results
    safety = [ordered]@{
        postgres_passwords_changed = $false
        credentials_created_or_rotated = $false
        credentials_revoked = $false
        postgresql_roles_or_grants_changed = $false
        secret_material_reported = $false
        source_keys_read_or_modified = $false
        database_accessed = $false
        sqlite_source_accessed = $false
        production_cutover_authorized = $false
        privileged_credentials_exposed_to_application_runtime = $PrivilegedCredentialsPresent
    }
    status = $OverallStatus
}

New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$ReportDirectoryItem = Get-Item -LiteralPath $ReportDirectory -Force
if (($ReportDirectoryItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw 'The local PG9-Reports directory must not be a reparse point.'
}
$TemporaryReport = $ReportPath + '.tmp'
try {
    [System.IO.File]::WriteAllText($TemporaryReport, ($Report | ConvertTo-Json -Depth 8), [System.Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $TemporaryReport -Destination $ReportPath -Force
}
finally {
    if (Test-Path -LiteralPath $TemporaryReport -PathType Leaf) {
        Remove-Item -LiteralPath $TemporaryReport -Force -ErrorAction SilentlyContinue
    }
}

Write-Host 'XACIONA PG-9.4.3 CREDENTIAL STORE VERIFICATION'
Write-Host ('Status: ' + $OverallStatus)
Write-Host ('Report: ' + $ReportPath)
Write-Host ('Privileged role credentials present in application runtime profile: ' + $PrivilegedCredentialsPresent)
Write-Host 'Only xaciona_app may be available to the application identity; keep migrator/admin credentials in separately controlled profiles.'
Write-Host 'No plaintext passwords, DPAPI payloads, keys, or credential values are included in the report.'
if ($OverallStatus -eq 'credential_store_verified') { exit 0 }
if ($OverallStatus -eq 'review_required') { exit 1 }
exit 2
