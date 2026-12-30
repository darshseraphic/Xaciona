[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('xaciona_migrator', 'postgres')]
    [string]$RoleName,
    [Parameter(Mandatory)]
    [ValidateNotNullOrEmpty()]
    [string]$ExpectedWindowsIdentity,
    [string]$ReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.4.3 role credential verification requires Windows and a loaded CurrentUser profile.'
}

$CurrentIdentityObject = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$CurrentIdentity = $CurrentIdentityObject.Name
$CurrentSid = $CurrentIdentityObject.User.Value
$SystemSid = 'S-1-5-18'
$IdentityMatches = [string]::Equals($CurrentIdentity, $ExpectedWindowsIdentity.Trim(), [StringComparison]::OrdinalIgnoreCase)
$SecretsDirectory = Join-Path (Join-Path $env:LOCALAPPDATA 'XACIONA') 'Secrets'
$ReportDirectory = Join-Path (Join-Path $env:LOCALAPPDATA 'XACIONA') 'PG9-Reports'

$RoleFiles = [ordered]@{
    xaciona_app = 'postgresql-xaciona-app.dpapi'
    xaciona_migrator = 'postgresql-xaciona-migrator.dpapi'
    postgres = 'postgresql-superuser-bootstrap.dpapi'
}
$ExpectedFile = $RoleFiles[$RoleName]
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
    $ReportPath = Join-Path $ReportDirectory ('PG943-' + $RoleName + '-credential-store-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $RunId + '.json')
}
$ReportDirectory = [System.IO.Path]::GetFullPath($ReportDirectory)
$ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
if (-not [string]::Equals([System.IO.Path]::GetDirectoryName($ReportPath), $ReportDirectory, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Role credential reports must remain directly inside the current identity local XACIONA PG9-Reports directory.'
}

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
        if (($rights -band [System.Security.AccessControl.FileSystemRights]::FullControl) -ne [System.Security.AccessControl.FileSystemRights]::FullControl) { return $false }
        $seen[$sid] = $true
    }
    return ($seen.ContainsKey($CurrentSid) -and $seen.ContainsKey($SystemSid))
}

$DirectoryExists = Test-Path -LiteralPath $SecretsDirectory -PathType Container
$DirectoryRegular = $false
$DirectoryAclRestricted = $false
if ($DirectoryExists) {
    $DirectoryItem = Get-Item -LiteralPath $SecretsDirectory -Force
    $DirectoryRegular = (($DirectoryItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)
    if ($DirectoryRegular) {
        try { $DirectoryAclRestricted = Test-XacionaRestrictedAcl -LiteralPath $SecretsDirectory } catch { $DirectoryAclRestricted = $false }
    }
}

$ExpectedCredential = [ordered]@{
    role = $RoleName
    file_name = $ExpectedFile
    file_present = $false
    regular_file = $false
    acl_restricted_to_current_user_and_system = $false
    current_user_dpapi_decryption_verified = $false
    encrypted_file_size_bytes = $null
    status = 'blocked_missing_credential'
    secret_material_reported = $false
}
$OtherCredentialFilesAbsent = $true
$OtherFiles = @()
if ($DirectoryRegular) {
    foreach ($Entry in $RoleFiles.GetEnumerator()) {
        $Path = Join-Path $SecretsDirectory $Entry.Value
        $Present = Test-Path -LiteralPath $Path -PathType Leaf
        if ($Entry.Key -ne $RoleName) {
            if ($Present) { $OtherCredentialFilesAbsent = $false }
            $OtherFiles += [pscustomobject]@{ role = $Entry.Key; file_present = [bool]$Present }
            continue
        }
        if (-not $Present) { continue }
        $Item = Get-Item -LiteralPath $Path -Force
        $ExpectedCredential.file_present = $true
        $ExpectedCredential.regular_file = (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0) -and -not $Item.PSIsContainer
        if (-not $ExpectedCredential.regular_file) {
            $ExpectedCredential.status = 'blocked_non_regular_or_reparse_file'
            continue
        }
        $ExpectedCredential.encrypted_file_size_bytes = [int64]$Item.Length
        try { $ExpectedCredential.acl_restricted_to_current_user_and_system = Test-XacionaRestrictedAcl -LiteralPath $Path } catch { $ExpectedCredential.acl_restricted_to_current_user_and_system = $false }
        $ProtectedText = $null
        $SecureValue = $null
        try {
            $ProtectedText = [System.IO.File]::ReadAllText($Path).Trim()
            if ($ProtectedText -match '^01000000[0-9A-Fa-f]+$') {
                $SecureValue = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $ProtectedText -ErrorAction Stop
                $ExpectedCredential.current_user_dpapi_decryption_verified = ($SecureValue.Length -ge 32)
            }
        }
        catch {
            $ExpectedCredential.current_user_dpapi_decryption_verified = $false
        }
        finally {
            if ($SecureValue) { $SecureValue.Dispose() }
            $ProtectedText = $null
            $SecureValue = $null
        }
        $ExpectedCredential.status = if (-not $ExpectedCredential.acl_restricted_to_current_user_and_system) {
            'blocked_acl_not_restricted'
        } elseif (-not $ExpectedCredential.current_user_dpapi_decryption_verified) {
            'blocked_dpapi_decryption_failed'
        } else {
            'verified'
        }
    }
}

$OtherRolesClean = $DirectoryRegular -and $OtherCredentialFilesAbsent
$CredentialVerified = $ExpectedCredential.status -eq 'verified'
$Status = if (-not $DirectoryExists -or -not $DirectoryRegular -or -not $DirectoryAclRestricted -or -not $CredentialVerified) {
    'blocked'
} elseif (-not $IdentityMatches -or -not $OtherRolesClean) {
    'review_required'
} else {
    'role_credential_store_verified'
}

$Report = [ordered]@{
    report_version = 1
    phase = 'PG-9.4.3'
    mode = 'read_only_privileged_credential_store_verification'
    generated_at_utc = [DateTime]::UtcNow.ToString('o')
    role = $RoleName
    current_windows_identity = $CurrentIdentity
    expected_windows_identity_supplied = $true
    expected_windows_identity_matches = $IdentityMatches
    secrets_directory = [ordered]@{
        present = $DirectoryExists
        regular_directory = $DirectoryRegular
        acl_restricted_to_current_user_and_system = $DirectoryAclRestricted
    }
    credential = $ExpectedCredential
    other_credential_roles_absent = $OtherRolesClean
    other_role_presence = $OtherFiles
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
    }
    status = $Status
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

Write-Host 'XACIONA PG-9.4.3 SEPARATED ROLE CREDENTIAL VERIFICATION'
Write-Host ('Role: ' + $RoleName)
Write-Host ('Status: ' + $Status)
Write-Host ('Report: ' + $ReportPath)
Write-Host 'The expected role credential must decrypt only under its designated Windows identity; all other PostgreSQL credential files must be absent from this profile.'
Write-Host 'No plaintext passwords, DPAPI payloads, cryptographic keys, or credential values are included in the report.'
if ($Status -eq 'role_credential_store_verified') { exit 0 }
if ($Status -eq 'review_required') { exit 1 }
exit 2
