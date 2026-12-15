[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg[a-z0-9_]*$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg39_test',
    [string]$SQLitePath,
    [switch]$SkipPostgreSQL
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# PG-4.1 is inventory-only. This wrapper never initializes, migrates, repairs,
# truncates, or changes either database. PostgreSQL is checked through the
# restricted xaciona_app identity in a server-enforced read-only transaction.

$projectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$harnessPath = Join-Path $projectRoot 'scripts\database\pg4_preflight.py'
$credentialManifest = Join-Path $projectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$credentialModule = $null
$appCredential = $null
$reportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG41-Preflight'
$reportName = 'PG41-preflight-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8)) + '.json'
$reportPath = Join-Path $reportDirectory $reportName

if ($env:OS -ne 'Windows_NT') {
    throw 'This runner requires Windows PowerShell 5.1 or PowerShell 7 and the existing CurrentUser DPAPI credential store.'
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'LOCALAPPDATA is unavailable.'
}
foreach ($requiredPath in @($pythonPath, $harnessPath, $credentialManifest)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required XACIONA file not found: $requiredPath"
    }
}

$environmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT',
    'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD',
    'XACIONA_DB_POOL_MIN', 'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$pythonExitCode = 1
try {
    Write-Host "`n==============================================" -ForegroundColor Cyan
    Write-Host ' XACIONA PG-4.1 AUTHENTICATION ACCOUNT PREFLIGHT' -ForegroundColor Cyan
    Write-Host ' READ-ONLY INVENTORY — NO DATA MIGRATION' -ForegroundColor Cyan
    Write-Host "==============================================`n" -ForegroundColor Cyan

    Write-Host "Project:          $projectRoot"
    Write-Host "PostgreSQL check: $(if ($SkipPostgreSQL) { 'Skipped by request' } else { $PostgreSQLDatabase })"
    Write-Host 'PostgreSQL role:  xaciona_app (read-only transaction)'
    Write-Host 'SQLite source:    configured XACIONA data directory unless -SQLitePath is supplied'
    Write-Host 'TOTP key:         existing key is checked; never generated or rotated'
    Write-Host 'Secrets:          DPAPI CurrentUser credential; values are not printed'
    Write-Host 'Writes:           disabled for SQLite and PostgreSQL'

    New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
    $credentialModule = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop

    $arguments = @($harnessPath, '--report', $reportPath)
    if (-not [string]::IsNullOrWhiteSpace($SQLitePath)) {
        $arguments += @('--sqlite-path', [System.IO.Path]::GetFullPath($SQLitePath))
    }

    if (-not $SkipPostgreSQL) {
        $service = Get-Service -Name 'postgresql-x64-18' -ErrorAction Stop
        if ($service.Status -ne 'Running') {
            throw 'The configured PostgreSQL Windows service is not running. Start and verify it manually; this preflight will not change service state.'
        }
        $pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
        if (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) {
            throw "PostgreSQL readiness utility not found: $pgIsReady"
        }
        & $pgIsReady -h 127.0.0.1 -p 5432
        if ($LASTEXITCODE -ne 0) {
            throw 'PostgreSQL at 127.0.0.1:5432 is not accepting connections.'
        }

        $appCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
        if ([string]::IsNullOrWhiteSpace([string]$appCredential.PlainText)) {
            throw 'The protected xaciona_app credential is empty.'
        }
        $processValues = @{
            'XACIONA_DB_BACKEND' = 'postgresql'
            'XACIONA_DB_HOST' = '127.0.0.1'
            'XACIONA_DB_PORT' = '5432'
            'XACIONA_DB_NAME' = $PostgreSQLDatabase
            'XACIONA_DB_USER' = 'xaciona_app'
            'XACIONA_DB_PASSWORD' = [string]$appCredential.PlainText
            'XACIONA_DB_POOL_MIN' = '0'
            'XACIONA_DB_POOL_MAX' = '1'
            'XACIONA_DB_POOL_TIMEOUT' = '3'
        }
        foreach ($entry in $processValues.GetEnumerator()) {
            [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process')
        }
        $arguments += '--check-postgresql'
    }

    # Protect the report directory with the same current-user/SYSTEM ACL model
    # already used by XACIONA's DPAPI credential store.
    if (Get-Command -Name 'Set-XacionaPrivateDirectoryAcl' -ErrorAction SilentlyContinue) {
        Set-XacionaPrivateDirectoryAcl -LiteralPath $reportDirectory
    }

    Push-Location $projectRoot
    try {
        & $pythonPath @arguments
        $pythonExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }

    if (-not (Test-Path -LiteralPath $reportPath -PathType Leaf)) {
        throw 'PG-4.1 did not create the expected JSON report.'
    }
    $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ($report.phase -ne 'PG-4.1' -or $report.writes_performed -ne $false -or $report.cutover_authorized -ne $false) {
        throw 'The generated PG-4.1 report does not satisfy the read-only/cutover safety contract.'
    }

    Write-Host "`nReport: $reportPath" -ForegroundColor Green
    Write-Host "Source status: $($report.source_preflight.status)"
    Write-Host "Overall status: $($report.status)"
    if ($pythonExitCode -ne 0) {
        throw "PG-4.1 preflight completed with blockers. Review the sanitized report: $reportPath"
    }
    Write-Host "`nPG-4.1 PREFLIGHT: $($report.status.ToUpperInvariant())" -ForegroundColor Green
}
finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
    if ($appCredential) {
        $appCredential.PlainText = $null
        if ($appCredential.SecureString) { $appCredential.SecureString.Dispose() }
    }
    if ($credentialModule) {
        Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue
    }
    Write-Host "`nOriginal process environment restored; sensitive credential references cleared." -ForegroundColor DarkGray
}
