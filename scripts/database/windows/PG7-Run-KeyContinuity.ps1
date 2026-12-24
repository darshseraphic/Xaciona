[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$DataDirectory,
    [string]$PG71Report,
    [string]$StateMigrationReport,
    [string]$ReportPath,
    [switch]$Apply,
    [switch]$VerifyOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Apply -and $VerifyOnly) { throw 'Choose either -Apply or -VerifyOnly, not both.' }
if ($VerifyOnly -and [string]::IsNullOrWhiteSpace($StateMigrationReport)) {
    throw '-VerifyOnly requires -StateMigrationReport pointing to the original PG-7.2 Apply report.'
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-7.2 requires Windows and the existing CurrentUser DPAPI credential store.'
}

function Get-ReadOnlyAclSummary {
    param([Parameter(Mandatory)][string]$LiteralPath, [Parameter(Mandatory)][string[]]$AllowedSids)
    if (-not (Test-Path -LiteralPath $LiteralPath)) { throw "Required protected path is missing: $LiteralPath" }
    $Item = Get-Item -LiteralPath $LiteralPath -Force
    if (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "Protected path is a reparse point: $LiteralPath"
    }
    $Acl = Get-Acl -LiteralPath $LiteralPath -ErrorAction Stop
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    $Unexpected = @($Rules | Where-Object {
        $_.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Allow -and
        $_.IdentityReference.Value -notin $AllowedSids
    })
    if ($Unexpected.Count -gt 0) { throw "Protected path has an unexpected Allow principal: $LiteralPath" }
    return @{ acl_protected = [bool]$Acl.AreAccessRulesProtected; unexpected_allow_count = 0; reparse_point = $false }
}

$ProjectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$PythonPath = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$CliPath = Join-Path $ProjectRoot 'scripts\database\pg7_key_bootstrap.py'
foreach ($Required in @($PythonPath, $CliPath)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) { throw "Required PG-7.2 file not found: $Required" }
}

if ([string]::IsNullOrWhiteSpace($DataDirectory)) {
    if (-not [string]::IsNullOrWhiteSpace($env:XACIONACHAT_DATA)) { $DataDirectory = $env:XACIONACHAT_DATA }
    elseif (-not [string]::IsNullOrWhiteSpace($env:XACIONA_DATA)) { $DataDirectory = $env:XACIONA_DATA }
    else { $DataDirectory = Join-Path $ProjectRoot 'data' }
}
$DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory)
if ([string]::IsNullOrWhiteSpace($SQLitePath)) { $SQLitePath = Join-Path $DataDirectory 'officechat.db' }
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)

$PG7Directory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if ([string]::IsNullOrWhiteSpace($PG71Report)) {
    $LatestPG71 = Get-ChildItem -LiteralPath $PG7Directory -Filter 'PG71-security-preflight-*.json' -File |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $LatestPG71) { throw 'No PG-7.1 preflight report was found.' }
    $PG71Report = $LatestPG71.FullName
}
foreach ($Path in @($SQLitePath, $PG71Report)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Required PG-7.2 input not found: $Path" }
}
if (-not (Test-Path -LiteralPath $DataDirectory -PathType Container)) { throw 'XACIONA data directory was not found.' }
if (-not (Test-Path -LiteralPath $PG7Directory -PathType Container)) { throw 'PG-7 report directory is missing; rerun PG-7.1 first.' }

$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$AllowedSids = @($CurrentSid, 'S-1-5-18', 'S-1-5-32-544')
$XacionaRoot = Join-Path $env:LOCALAPPDATA 'XACIONA'
$SecretsDirectory = Join-Path $XacionaRoot 'Secrets'
$MigratorCredentialPath = Join-Path $SecretsDirectory 'postgresql-xaciona-migrator.dpapi'
$ProtectedPaths = @(
    $XacionaRoot, $SecretsDirectory, $MigratorCredentialPath, $PG7Directory,
    $DataDirectory, $SQLitePath,
    (Join-Path $DataDirectory 'audit.key'),
    (Join-Path $DataDirectory 'rate_limit.key'),
    (Join-Path $DataDirectory 'totp.key')
)
foreach ($Path in $ProtectedPaths) { $null = Get-ReadOnlyAclSummary -LiteralPath $Path -AllowedSids $AllowedSids }

$MigratorSecureString = $null
$MigratorPassword = $null
$Bstr = [IntPtr]::Zero
$ProtectedText = $null
$EnvironmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME',
    'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT', 'XACIONACHAT_DATA'
)
$PreviousEnvironment = @{}
foreach ($Name in $EnvironmentNames) { $PreviousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
try {
    $ProtectedText = [System.IO.File]::ReadAllText($MigratorCredentialPath).Trim()
    if ($ProtectedText -notmatch '^01000000[0-9A-Fa-f]+$') { throw 'DPAPI credential format invalid.' }
    $MigratorSecureString = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $ProtectedText -ErrorAction Stop
    if ($MigratorSecureString.Length -lt 32) { throw 'DPAPI credential length invalid.' }
    $Bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($MigratorSecureString)
    $MigratorPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($Bstr)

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
    }
    foreach ($Entry in $Common.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }

    $Mode = if ($Apply) { 'apply' } elseif ($VerifyOnly) { 'verify-only' } else { 'dry-run' }
    $Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $Nonce = [guid]::NewGuid().ToString('N').Substring(0, 8)
    if ([string]::IsNullOrWhiteSpace($ReportPath)) {
        $ReportPath = Join-Path $PG7Directory "PG72-key-continuity-$Mode-$Timestamp-$Nonce.json"
    } else {
        $ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
    }

    $PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
    if (Test-Path -LiteralPath $PgIsReady -PathType Leaf) {
        & $PgIsReady -h 127.0.0.1 -p 5432
        if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }
    }

    Write-Host 'XACIONA PG-7.2 cryptographic key continuity and marker bootstrap' -ForegroundColor Cyan
    Write-Host "Project:      $ProjectRoot"
    Write-Host "Database:     $PostgreSQLDatabase"
    Write-Host "Mode:         $Mode"
    Write-Host "SQLite:       read-only source at $SQLitePath"
    Write-Host 'Keys:         verified in place; never copied, replaced or reported'
    Write-Host 'PostgreSQL:   xaciona_migrator / SET ROLE xaciona_owner'
    Write-Host 'Writes:       only two verified key-integrity marker rows in Apply mode'
    Write-Host 'Audit chain:  initialization deferred until PG-7.5'
    Write-Host 'Redis:        not used'
    Write-Host 'Cutover:      not authorized'

    Push-Location $ProjectRoot
    try {
        $CliArgs = @(
            $CliPath, '--sqlite-path', $SQLitePath,
            '--data-directory', $DataDirectory,
            '--pg71-report', $PG71Report,
            '--report', $ReportPath,
            '--mode', $Mode
        )
        if ($VerifyOnly) { $CliArgs += @('--apply-report', [System.IO.Path]::GetFullPath($StateMigrationReport)) }
        & $PythonPath @CliArgs
        $ExitCode = $LASTEXITCODE
    } finally { Pop-Location }
    if ($ExitCode -ne 0) { throw "PG-7.2 $Mode returned exit code $ExitCode. Review sanitized report: $ReportPath" }
    Write-Host "PG-7.2 report: $ReportPath" -ForegroundColor Green
}
finally {
    foreach ($Name in $EnvironmentNames) { [Environment]::SetEnvironmentVariable($Name, $PreviousEnvironment[$Name], 'Process') }
    $MigratorPassword = $null
    $ProtectedText = $null
    if ($Bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Bstr) }
    if ($MigratorSecureString) { $MigratorSecureString.Dispose() }
}
