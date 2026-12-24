[CmdletBinding()]
param(
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$PostgreSQLHost = '127.0.0.1',
    [ValidateRange(1,65535)][int]$PostgreSQLPort = 5432,
    [ValidateRange(3,100)][int]$Iterations = 10,
    [ValidateRange(1,20)][int]$IterationsPerWorker = 4
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$PythonScript = Join-Path $ProjectRoot 'scripts\database\pg8_query_index_load_acceptance.py'
$CredentialManifest = Join-Path $PSScriptRoot 'Xaciona.PostgreSQLCredentials.psd1'

if ($PostgreSQLDatabase -notmatch '^xaciona_pg[a-z0-9_]*_test$') {
    throw 'PG-8.6/8.7 is restricted to a dedicated xaciona_pg*_test database.'
}
if ($PostgreSQLHost -notin @('127.0.0.1', 'localhost')) {
    throw 'PG-8.6/8.7 acceptance is restricted to local staging PostgreSQL.'
}
foreach ($Required in @($Python, $PythonScript, $CredentialManifest)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) {
        throw "Required PG-8.6/8.7 file is missing: $Required"
    }
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG8-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
$ReportPath = Join-Path $ReportDirectory (
    'PG86-87-query-index-load-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + $RunId + '.json'
)

$Names = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT',
    'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD'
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

    Write-Host ''
    Write-Host 'XACIONA PG-8.6 / PG-8.7 QUERY, INDEX AND LOAD ACCEPTANCE' -ForegroundColor Cyan
    Write-Host ('Project:  ' + $ProjectRoot)
    Write-Host ('Database: ' + $PostgreSQLDatabase)
    Write-Host ('Endpoint: ' + $PostgreSQLHost + ':' + $PostgreSQLPort)
    Write-Host 'Role:     xaciona_app'
    Write-Host 'Workload: representative SELECT-only queries; concurrency 1/4/8/16 plus bounded pool saturation.'
    Write-Host 'Safety:   READ ONLY transactions; no DML, DDL, migrations, temp tables, SQLite access, or service restart.' -ForegroundColor DarkCyan
    Write-Host ''

    & $Python $PythonScript --report-path $ReportPath --iterations $Iterations --iterations-per-worker $IterationsPerWorker
    $ExitCode = $LASTEXITCODE
    if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
        throw 'PG-8.6/8.7 acceptance did not generate its JSON report.'
    }
    $Result = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    if ($ExitCode -ne 0 -or $Result.status -ne 'passed') {
        throw ('PG-8.6/8.7 acceptance did not pass. Inspect report: ' + $ReportPath)
    }

    Write-Host ''
    Write-Host 'PG-8.6 / PG-8.7 QUERY, INDEX AND LOAD ACCEPTANCE PASSED' -ForegroundColor Green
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
