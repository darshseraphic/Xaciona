[CmdletBinding()]
param(
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$PostgreSQLHost = '127.0.0.1',
    [ValidateRange(1,65535)][int]$PostgreSQLPort = 5432,
    [ValidateRange(5,200)][int]$Iterations = 20,
    [ValidateRange(1,16)][int]$Workers = 4,
    [ValidateRange(1,25)][int]$ConcurrentIterations = 5
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$PythonScript = Join-Path $ProjectRoot 'scripts\database\pg8_performance_baseline.py'
$CredentialManifest = Join-Path $PSScriptRoot 'Xaciona.PostgreSQLCredentials.psd1'

if ($PostgreSQLDatabase -notmatch '^xaciona_pg[a-z0-9_]*_test$') {
    throw 'PG-8.1 is restricted to a dedicated xaciona_pg*_test database.'
}
if ($PostgreSQLHost -notin @('127.0.0.1', 'localhost')) {
    throw 'PG-8.1 baseline is restricted to local staging PostgreSQL.'
}
foreach ($Required in @($Python, $PythonScript, $CredentialManifest)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) {
        throw "Required PG-8.1 file is missing: $Required"
    }
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG8-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
$ReportPath = Join-Path $ReportDirectory (
    'PG81-performance-baseline-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + $RunId + '.json'
)

$Names = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT',
    'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD',
    'XACIONA_PG8_PROJECT_ROOT'
)
$Previous = @{}
foreach ($Name in $Names) {
    $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
}
$Credential = $null

try {
    Import-Module $CredentialManifest -Force -DisableNameChecking
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    if ([string]::IsNullOrWhiteSpace($Credential.PlainText)) {
        throw 'Protected xaciona_app credential decrypted to an empty value.'
    }

    [Environment]::SetEnvironmentVariable('XACIONA_DB_BACKEND', 'postgresql', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_HOST', $PostgreSQLHost, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PORT', [string]$PostgreSQLPort, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_NAME', $PostgreSQLDatabase, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_USER', 'xaciona_app', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD', [string]$Credential.PlainText, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_PG8_PROJECT_ROOT', $ProjectRoot, 'Process')

    Write-Host ''
    Write-Host 'XACIONA PG-8.1 READ-ONLY PERFORMANCE BASELINE' -ForegroundColor Cyan
    Write-Host ('Project:  ' + $ProjectRoot)
    Write-Host ('Database: ' + $PostgreSQLDatabase)
    Write-Host ('Endpoint: ' + $PostgreSQLHost + ':' + $PostgreSQLPort)
    Write-Host 'Role:     xaciona_app'
    Write-Host ('Pool:     current project configuration; no tuning overrides')
    Write-Host ('Samples:  ' + $Iterations + '; concurrent workers: ' + $Workers + '; per-worker iterations: ' + $ConcurrentIterations)
    Write-Host 'Safety:   read-only transactions; no DML, DDL, migrations, temp tables, or SQLite access.' -ForegroundColor DarkCyan
    Write-Host ''

    & $Python $PythonScript `
        --iterations $Iterations `
        --workers $Workers `
        --concurrent-iterations $ConcurrentIterations `
        --report-path $ReportPath
    $ExitCode = $LASTEXITCODE

    if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
        throw 'PG-8.1 baseline did not generate its JSON report.'
    }
    $Result = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    if ($ExitCode -ne 0 -or $Result.status -ne 'passed') {
        throw ('PG-8.1 baseline did not pass. Inspect report: ' + $ReportPath)
    }

    Write-Host ''
    Write-Host 'PG-8.1 READ-ONLY BASELINE PASSED' -ForegroundColor Green
    Write-Host ('Report: ' + $ReportPath) -ForegroundColor Green
}
finally {
    foreach ($Name in $Names) {
        [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], 'Process')
    }
    if ($Credential -and $Credential.SecureString) {
        $Credential.SecureString.Dispose()
    }
    if ($Credential) {
        $Credential.PlainText = $null
    }
}
