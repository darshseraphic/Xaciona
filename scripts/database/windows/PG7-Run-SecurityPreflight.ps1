[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$DataDirectory,
    [string]$StagingDataDirectory,
    [string]$PG6DataReport,
    [string]$PG6RuntimeReport,
    [string]$ReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-7.1 requires Windows and the existing CurrentUser DPAPI credential store.'
}

function Get-ReadOnlyAclSummary {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$LiteralPath,
        [Parameter(Mandatory)][string[]]$AllowedSids,
        [switch]$AllowMissing
    )
    if (-not (Test-Path -LiteralPath $LiteralPath)) {
        if ($AllowMissing) {
            return @{ exists = $false; reparse_point = $false; acl_protected = $false; unexpected_allow_count = 0 }
        }
        throw "A required security path is missing: $LiteralPath"
    }
    $Item = Get-Item -LiteralPath $LiteralPath -Force
    $IsReparse = (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    if ($IsReparse) {
        return @{ exists = $true; reparse_point = $true; acl_protected = $false; unexpected_allow_count = 1 }
    }
    $Acl = Get-Acl -LiteralPath $LiteralPath -ErrorAction Stop
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    $Unexpected = 0
    foreach ($Rule in $Rules) {
        if ($Rule.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Allow -and
            $Rule.IdentityReference.Value -notin $AllowedSids) {
            $Unexpected++
        }
    }
    return @{
        exists = $true
        reparse_point = $false
        acl_protected = [bool]$Acl.AreAccessRulesProtected
        unexpected_allow_count = $Unexpected
    }
}

$ProjectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$PythonPath = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$CliPath = Join-Path $ProjectRoot 'scripts\database\pg7_preflight.py'
foreach ($RequiredPath in @($PythonPath, $CliPath)) {
    if (-not (Test-Path -LiteralPath $RequiredPath -PathType Leaf)) {
        throw "Required PG-7.1 implementation file not found: $RequiredPath"
    }
}

if ([string]::IsNullOrWhiteSpace($DataDirectory)) {
    if (-not [string]::IsNullOrWhiteSpace($env:XACIONACHAT_DATA)) { $DataDirectory = $env:XACIONACHAT_DATA }
    elseif (-not [string]::IsNullOrWhiteSpace($env:XACIONA_DATA)) { $DataDirectory = $env:XACIONA_DATA }
    else { $DataDirectory = Join-Path $ProjectRoot 'data' }
}
$DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory)
if ([string]::IsNullOrWhiteSpace($StagingDataDirectory)) {
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [System.IO.Path]::GetFullPath($StagingDataDirectory)
if (-not (Test-Path -LiteralPath $StagingDataDirectory -PathType Container)) {
    throw 'The PG-7 protected staging directory is missing.'
}
if ([string]::IsNullOrWhiteSpace($SQLitePath)) { $SQLitePath = Join-Path $DataDirectory 'officechat.db' }
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) { throw 'Configured SQLite source officechat.db was not found.' }
if (-not (Test-Path -LiteralPath $DataDirectory -PathType Container)) { throw 'Configured XACIONA data directory was not found.' }

$PG6Directory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Reports'
if ([string]::IsNullOrWhiteSpace($PG6DataReport)) {
    $PG6DataReport = Join-Path $PG6Directory 'PG6-files-polls-verify-20261216-011459-071-479cf9d0.json'
}
if ([string]::IsNullOrWhiteSpace($PG6RuntimeReport)) {
    $PG6RuntimeReport = Join-Path $PG6Directory 'PG6-runtime-20261216-011459-071-479cf9d0.json'
}
foreach ($Path in @($PG6DataReport, $PG6RuntimeReport)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Required PG-6 acceptance report not found: $Path" }
}

# Read-only inspection of the current-user DPAPI credential store. The standard
# Get-XacionaProtectedCredential helper intentionally repairs ACLs; PG-7.1 must
# not do that, so this runner performs equivalent read/decrypt checks without
# changing any directory or file ACL.
$XacionaRoot = Join-Path $env:LOCALAPPDATA 'XACIONA'
$SecretsDirectory = Join-Path $XacionaRoot 'Secrets'
$MigratorCredentialPath = Join-Path $SecretsDirectory 'postgresql-xaciona-migrator.dpapi'
if (-not (Test-Path -LiteralPath $SecretsDirectory -PathType Container)) {
    throw 'The existing XACIONA DPAPI secrets directory is missing.'
}
if (-not (Test-Path -LiteralPath $MigratorCredentialPath -PathType Leaf)) {
    throw 'The protected xaciona_migrator credential is missing; PG-7.1 will not provision or reset it.'
}

$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$AllowedSids = @($CurrentSid, 'S-1-5-18', 'S-1-5-32-544')
$KeyAcl = [ordered]@{}
$KeyAcl['xaciona_root'] = Get-ReadOnlyAclSummary -LiteralPath $XacionaRoot -AllowedSids $AllowedSids
$KeyAcl['secrets_directory'] = Get-ReadOnlyAclSummary -LiteralPath $SecretsDirectory -AllowedSids $AllowedSids
$KeyAcl['migrator_credential'] = Get-ReadOnlyAclSummary -LiteralPath $MigratorCredentialPath -AllowedSids $AllowedSids
$KeyAcl['data_directory'] = Get-ReadOnlyAclSummary -LiteralPath $DataDirectory -AllowedSids $AllowedSids
$KeyAcl['sqlite_database'] = Get-ReadOnlyAclSummary -LiteralPath $SQLitePath -AllowedSids $AllowedSids
$KeyAcl['pg7_staging_directory'] = Get-ReadOnlyAclSummary -LiteralPath $StagingDataDirectory -AllowedSids $AllowedSids
foreach ($Name in @('.xaciona-pg7-staging', '.xaciona-pg7-audit-chain-import-pending')) {
    $KeyAcl["pg7_staging_$Name"] = Get-ReadOnlyAclSummary -LiteralPath (Join-Path $StagingDataDirectory $Name) -AllowedSids $AllowedSids -AllowMissing
}

foreach ($Entry in @(
    @{ Name = 'audit'; File = 'audit.key' },
    @{ Name = 'rate_limit'; File = 'rate_limit.key' },
    @{ Name = 'totp'; File = 'totp.key' }
)) {
    $Path = Join-Path $DataDirectory $Entry.File
    $KeyAcl[$Entry.Name] = Get-ReadOnlyAclSummary -LiteralPath $Path -AllowedSids $AllowedSids -AllowMissing
}

# Fail closed on all protected source/key/credential paths before creating an
# output directory or opening any secret material.
foreach ($Name in @('xaciona_root', 'secrets_directory', 'migrator_credential', 'data_directory', 'sqlite_database', 'pg7_staging_directory', 'pg7_staging_.xaciona-pg7-staging', 'pg7_staging_.xaciona-pg7-audit-chain-import-pending', 'audit', 'rate_limit', 'totp')) {
    $Entry = $KeyAcl[$Name]
    if ($Entry.exists -and ($Entry.reparse_point -or [int]$Entry.unexpected_allow_count -gt 0)) {
        throw "PG-7.1 blocked before reading protected material: $Name path ACL/reparse-point validation failed. No ACL was changed."
    }
}

$ReportDirectory = Join-Path $XacionaRoot 'PG7-Reports'
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    if (-not (Test-Path -LiteralPath $ReportDirectory -PathType Container)) {
        # The new output directory inherits the already-checked XACIONA root ACL.
        New-Item -ItemType Directory -Path $ReportDirectory -ErrorAction Stop | Out-Null
    }
    $KeyAcl['report_directory'] = Get-ReadOnlyAclSummary -LiteralPath $ReportDirectory -AllowedSids $AllowedSids
    $Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $Nonce = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $ReportPath = Join-Path $ReportDirectory "PG71-security-preflight-$Timestamp-$Nonce.json"
} else {
    $ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
    $ReportParent = Split-Path -Parent $ReportPath
    if (-not (Test-Path -LiteralPath $ReportParent -PathType Container)) {
        throw 'A custom PG-7.1 report directory must already exist; the runner will not create an unreviewed output path.'
    }
    $KeyAcl['report_directory'] = Get-ReadOnlyAclSummary -LiteralPath $ReportParent -AllowedSids $AllowedSids
}
if ($KeyAcl['report_directory'].reparse_point -or [int]$KeyAcl['report_directory'].unexpected_allow_count -gt 0) {
    throw 'PG-7.1 blocked before reading protected material: report output directory ACL validation failed. No ACL was changed.'
}

# Decrypt the migrator credential in memory only; never persist or print it.
$MigratorSecureString = $null
$MigratorPassword = $null
$Bstr = [IntPtr]::Zero
try {
    $ProtectedText = [System.IO.File]::ReadAllText($MigratorCredentialPath).Trim()
    if ($ProtectedText -notmatch '^01000000[0-9A-Fa-f]+$') {
        throw 'The protected xaciona_migrator credential is not in the expected CurrentUser DPAPI format.'
    }
    $MigratorSecureString = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $ProtectedText -ErrorAction Stop
    if ($MigratorSecureString.Length -lt 32) { throw 'The protected migrator credential does not meet the configured minimum length.' }
    $Bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($MigratorSecureString)
    $MigratorPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($Bstr)
}
catch {
    if ($MigratorSecureString) { $MigratorSecureString.Dispose() }
    $MigratorSecureString = $null
    throw 'The existing CurrentUser DPAPI migrator credential could not be validated. PG-7.1 will not replace it.'
}
finally {
    if ($Bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Bstr) }
    $ProtectedText = $null
}

$EnvironmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME',
    'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT', 'XACIONACHAT_DATA', 'XACIONA_PG71_KEY_ACL_JSON'
)
$PreviousEnvironment = @{}
foreach ($Name in $EnvironmentNames) { $PreviousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
try {
    $Common = @{
        XACIONA_DB_BACKEND = 'postgresql'
        XACIONA_DB_HOST = '127.0.0.1'
        XACIONA_DB_PORT = '5432'
        XACIONA_DB_NAME = $PostgreSQLDatabase
        XACIONA_DB_USER = 'xaciona_migrator'
        XACIONA_DB_PASSWORD = $MigratorPassword
        XACIONA_DB_POOL_MIN = '0'
        XACIONA_DB_POOL_MAX = '1'
        XACIONA_DB_POOL_TIMEOUT = '10'
        XACIONACHAT_DATA = $DataDirectory
        XACIONA_PG71_KEY_ACL_JSON = ($KeyAcl | ConvertTo-Json -Compress -Depth 4)
    }
    foreach ($Entry in $Common.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }

    $PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
    if (Test-Path -LiteralPath $PgIsReady -PathType Leaf) {
        & $PgIsReady -h 127.0.0.1 -p 5432
        if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }
    }

    Write-Host 'XACIONA PG-7.1 read-only security preflight' -ForegroundColor Cyan
    Write-Host "Project:      $ProjectRoot"
    Write-Host "Database:     $PostgreSQLDatabase"
    Write-Host "SQLite:       read-only source at $SQLitePath"
    Write-Host 'Key files:    inspected in place; contents never reported'
    Write-Host 'Credentials:  CurrentUser DPAPI read/decrypt only; ACLs unchanged'
    Write-Host 'PostgreSQL:   read-only transaction as xaciona_migrator / xaciona_owner'
    Write-Host 'Redis:        not used'
    Write-Host 'Writes:       only sanitized report output; no source, target or key-file writes'

    Push-Location $ProjectRoot
    try {
        & $PythonPath $CliPath `
            --sqlite-path $SQLitePath `
            --data-directory $DataDirectory `
            --staging-data-directory $StagingDataDirectory `
            --pg6-data-report $PG6DataReport `
            --pg6-runtime-report $PG6RuntimeReport `
            --report $ReportPath
        $ExitCode = $LASTEXITCODE
    } finally { Pop-Location }
    if ($ExitCode -ne 0) { throw "PG-7.1 preflight returned exit code $ExitCode. Review the sanitized report: $ReportPath" }
    Write-Host "PG-7.1 report: $ReportPath" -ForegroundColor Green
}
finally {
    foreach ($Name in $EnvironmentNames) { [Environment]::SetEnvironmentVariable($Name, $PreviousEnvironment[$Name], 'Process') }
    $MigratorPassword = $null
    $ProtectedText = $null
    if ($MigratorSecureString) { $MigratorSecureString.Dispose() }
    $MigratorSecureString = $null
}
