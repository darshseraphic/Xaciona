[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PreflightReport,
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$TotpKey,
    [switch]$Apply,
    [switch]$VerifyOnly
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

if ($Apply -and $VerifyOnly) { throw 'Choose either -Apply or -VerifyOnly, not both.' }
if ($PostgreSQLDatabase -notmatch '^xaciona_pg42_[a-z0-9_]+$') {
    throw 'PG-4.2 is restricted to an isolated database named xaciona_pg42_<suffix>.'
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'This runner requires Windows and the existing CurrentUser DPAPI credential store.'
}

$projectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$harnessPath = Join-Path $projectRoot 'scripts\database\pg4_migrate_accounts.py'
$credentialManifest = Join-Path $projectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($requiredPath in @($pythonPath, $harnessPath, $credentialManifest, $PreflightReport)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) { throw "Required file not found: $requiredPath" }
}

if ([string]::IsNullOrWhiteSpace($SQLitePath)) {
    $dataDirectory = if ($env:XACIONACHAT_DATA) { $env:XACIONACHAT_DATA } elseif ($env:XACIONA_DATA) { $env:XACIONA_DATA } elseif ($env:OFFICECHAT_DATA) { $env:OFFICECHAT_DATA } else { Join-Path $projectRoot 'data' }
    $SQLitePath = Join-Path $dataDirectory 'officechat.db'
}
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) { throw 'The configured SQLite source database was not found.' }
if ($TotpKey) { $TotpKey = [System.IO.Path]::GetFullPath($TotpKey) }

$service = Get-Service -Name 'postgresql-x64-18' -ErrorAction Stop
if ($service.Status -ne 'Running') { throw 'PostgreSQL service is not running. Start and verify it manually.' }
$pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
if (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) { throw "PostgreSQL readiness utility not found: $pgIsReady" }
& $pgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }

$environmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME',
    'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) { $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
$credentialModule = $null
$migratorCredential = $null
$reportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG42-Reports'
$reportPath = Join-Path $reportDirectory ('PG42-users-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8)) + '.json')

try {
    New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
    $credentialModule = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $migratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    if ([string]::IsNullOrWhiteSpace([string]$migratorCredential.PlainText)) { throw 'Protected migrator credential is empty.' }

    $processValues = @{
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = $PostgreSQLDatabase
        'XACIONA_DB_USER' = 'xaciona_migrator'
        'XACIONA_DB_PASSWORD' = [string]$migratorCredential.PlainText
        'XACIONA_DB_POOL_MIN' = '0'
        'XACIONA_DB_POOL_MAX' = '1'
        'XACIONA_DB_POOL_TIMEOUT' = '5'
    }
    foreach ($entry in $processValues.GetEnumerator()) { [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process') }

    $arguments = @($harnessPath, '--sqlite-path', $SQLitePath, '--preflight-report', [System.IO.Path]::GetFullPath($PreflightReport), '--report', $reportPath)
    if ($TotpKey) { $arguments += @('--totp-key', $TotpKey) }
    if ($Apply) { $arguments += '--apply' }
    elseif ($VerifyOnly) { $arguments += '--verify-only' }

    if (Get-Command -Name 'Set-XacionaPrivateDirectoryAcl' -ErrorAction SilentlyContinue) {
        Set-XacionaPrivateDirectoryAcl -LiteralPath $reportDirectory
    }

    Push-Location $projectRoot
    try {
        & $pythonPath @arguments
        $exitCode = $LASTEXITCODE
    }
    finally { Pop-Location }

    if ($exitCode -ne 0) { throw "PG-4.2 runner returned exit code $exitCode. Review the sanitized console error; no success is asserted." }
    if (-not (Test-Path -LiteralPath $reportPath -PathType Leaf)) { throw 'PG-4.2 did not create the expected report.' }
    $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ($report.phase -ne 'PG-4.2' -or $report.sqlite_source_modified -ne $false -or $report.cutover_authorized -ne $false) {
        throw 'PG-4.2 report failed source-protection/cutover invariants.'
    }
    Write-Host "PG-4.2 mode: $($report.mode)" -ForegroundColor Cyan
    Write-Host "PG-4.2 status: $($report.status)" -ForegroundColor Green
    Write-Host "Report: $reportPath" -ForegroundColor Green
}
finally {
    foreach ($name in $environmentNames) { [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process') }
    if ($migratorCredential) {
        $migratorCredential.PlainText = $null
        if ($migratorCredential.SecureString) { $migratorCredential.SecureString.Dispose() }
    }
    if ($credentialModule) { Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue }
    Write-Host 'Original process environment restored; migrator credential references cleared.' -ForegroundColor DarkGray
}
