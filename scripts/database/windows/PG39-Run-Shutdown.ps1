[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ============================================================
# XACIONA PG-3.9.11 — SHUTDOWN ACCEPTANCE
# Windows PowerShell 5.1
# Backend-only. Uses the isolated PG-3.9 DB and xaciona_app role.
# No administrator login, TOTP, recovery-code access, or DB fixtures.
# ============================================================

$projectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$harnessPath = Join-Path $projectRoot 'scripts\database\pg39_runtime_911.py'
$credentialManifest = Join-Path $projectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$testData = [System.IO.Path]::GetFullPath(
    (Join-Path $env:LOCALAPPDATA 'XACIONA\PG39-TestData')
)
$reportDirectory = Join-Path $testData 'reports'
$reportName = 'PG39-runtime-911-shutdown-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8)) + '.json'
$reportPath = Join-Path $reportDirectory $reportName
$pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'

if ($env:OS -ne 'Windows_NT') {
    throw 'This acceptance runner requires Windows PowerShell and CurrentUser DPAPI.'
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'LOCALAPPDATA is unavailable.'
}

$requiredPaths = @(
    (Join-Path $projectRoot 'app\main.py'),
    (Join-Path $projectRoot 'app\lifecycle.py'),
    $pythonPath,
    $harnessPath,
    $credentialManifest
)
foreach ($requiredPath in $requiredPaths) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required XACIONA file not found: $requiredPath"
    }
}
if (-not (Test-Path -LiteralPath $testData -PathType Container)) {
    throw "The isolated PG-3.9 data directory does not exist: $testData"
}
if (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) {
    throw "PostgreSQL readiness utility not found: $pgIsReady"
}

$fullRoot = [System.IO.Path]::GetFullPath($projectRoot).TrimEnd('\') + '\'
$fullTestData = [System.IO.Path]::GetFullPath($testData).TrimEnd('\') + '\'
if ($fullTestData.StartsWith($fullRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'The PG-3.9 test data directory must remain outside the project directory.'
}

$service = Get-Service -Name 'postgresql-x64-18' -ErrorAction Stop
if ($service.Status -ne 'Running') {
    throw 'PostgreSQL service is not running. Start and verify it before acceptance.'
}
& $pgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) {
    throw 'PostgreSQL at 127.0.0.1:5432 is not accepting connections.'
}

$environmentNames = @(
    'XACIONA_PG39_PROJECT_ROOT',
    'XACIONA_PG39_REPORT',
    'XACIONA_DB_BACKEND',
    'XACIONA_DB_HOST',
    'XACIONA_DB_PORT',
    'XACIONA_DB_NAME',
    'XACIONA_DB_USER',
    'XACIONA_DB_PASSWORD',
    'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX',
    'XACIONA_DB_POOL_TIMEOUT',
    'XACIONACHAT_DATA',
    'XACIONA_DISABLE_BACKGROUND_MAINTENANCE',
    'XACIONA_ALLOWED_HOSTS'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$module = $null
$appCredential = $null

try {
    New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null

    Write-Host "`n============================================" -ForegroundColor Cyan
    Write-Host ' XACIONA PG-3.9.11 SHUTDOWN ACCEPTANCE' -ForegroundColor Cyan
    Write-Host '============================================' -ForegroundColor Cyan
    Write-Host "Project:       $projectRoot"
    Write-Host 'Backend:       PostgreSQL'
    Write-Host 'Database:      xaciona_pg39_test'
    Write-Host 'Runtime role:  xaciona_app'
    Write-Host 'Endpoint:      127.0.0.1:5432'
    Write-Host 'Pool:          minimum=2, maximum=4, timeout=3s'
    Write-Host "Test data:     $testData"
    Write-Host 'Maintenance:   enabled briefly to verify cancellation on shutdown'
    Write-Host 'Credential:    Windows DPAPI CurrentUser'
    Write-Host 'Frontend:      untouched; no frontend files are written'

    Write-Host "`n=== LOADING EXISTING PROTECTED RUNTIME CREDENTIAL ===" -ForegroundColor Yellow
    $module = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $appCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    if ([string]::IsNullOrWhiteSpace([string]$appCredential.PlainText)) {
        throw 'The protected xaciona_app credential is empty.'
    }

    $processValues = @{
        'XACIONA_PG39_PROJECT_ROOT' = $projectRoot
        'XACIONA_PG39_REPORT' = $reportPath
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = 'xaciona_pg39_test'
        'XACIONA_DB_USER' = 'xaciona_app'
        'XACIONA_DB_PASSWORD' = [string]$appCredential.PlainText
        'XACIONA_DB_POOL_MIN' = '2'
        'XACIONA_DB_POOL_MAX' = '4'
        'XACIONA_DB_POOL_TIMEOUT' = '3'
        'XACIONACHAT_DATA' = $testData
        'XACIONA_DISABLE_BACKGROUND_MAINTENANCE' = '0'
        'XACIONA_ALLOWED_HOSTS' = 'localhost,127.0.0.1,::1,testserver'
    }
    foreach ($entry in $processValues.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process')
    }

    Write-Host "`n=== RUNNING PG-3.9.11 SHUTDOWN ACCEPTANCE ===" -ForegroundColor Cyan
    Push-Location $projectRoot
    try {
        & $pythonPath $harnessPath
        $pythonExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }

    if ($pythonExitCode -ne 0) {
        throw "PG-3.9.11 shutdown acceptance failed with Python exit code $pythonExitCode. Review $reportPath"
    }
    if (-not (Test-Path -LiteralPath $reportPath -PathType Leaf)) {
        throw 'The shutdown harness did not create its machine-readable report.'
    }

    $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ($report.status -ne 'passed' -or [int]$report.cycles_completed -ne 3) {
        throw "PG-3.9.11 report is not accepted: status=$($report.status); cycles=$($report.cycles_completed)"
    }
    if ([int]$report.transaction_reset_warnings -ne 0) {
        throw 'PG-3.9.11 report contains pool INTRANS reset warnings.'
    }
    if ($report.backend_cache_empty_at_exit -ne $true) {
        throw 'PG-3.9.11 report does not confirm an empty backend cache at process exit.'
    }

    Write-Host "`nAcceptance report: $reportPath" -ForegroundColor Green
    Write-Host 'Machine-readable report: PRESENT' -ForegroundColor Green
    Write-Host "`n=== PG-3.9.11 SHUTDOWN: ALL PASSED ===" -ForegroundColor Green
}
finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
    if ($appCredential) {
        $appCredential.PlainText = $null
        if ($appCredential.SecureString) { $appCredential.SecureString.Dispose() }
    }
    if ($module) {
        Remove-Module -ModuleInfo $module -Force -ErrorAction SilentlyContinue
    }
    Write-Host "`nOriginal process environment restored; sensitive references cleared." -ForegroundColor DarkGray
}
