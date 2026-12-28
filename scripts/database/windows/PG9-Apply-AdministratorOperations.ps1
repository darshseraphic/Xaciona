[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg[a-z0-9_]*_test$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [switch]$Apply,
    [string]$ReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.1 remediation requires Windows and the CurrentUser DPAPI credential store.'
}
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Cli = Join-Path $Root 'scripts\database\pg9_admin_permissions_migration.py'
$Manifest = Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Python, $Cli, $Manifest)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-9.1 remediation file is missing: $Path" }
}
$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
if (-not (Test-Path -LiteralPath $ReportDirectory -PathType Container)) {
    New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
}
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $Nonce = [guid]::NewGuid().ToString('N').Substring(0, 10)
    $Mode = if ($Apply) { 'apply' } else { 'preflight' }
    $ReportPath = Join-Path $ReportDirectory "PG91-admin-operations-0005-$Mode-$Stamp-$Nonce.json"
} else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }

$PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
if (-not (Test-Path -LiteralPath $PgIsReady -PathType Leaf)) { throw "PostgreSQL 18 pg_isready.exe not found: $PgIsReady" }
& $PgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }

Import-Module $Manifest -Force -DisableNameChecking
$Credential = $null
$Names = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','PYTHONPATH')
$Old = @{}
foreach ($Name in $Names) { $Old[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
try {
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $Values = @{
        XACIONA_DB_BACKEND = 'postgresql'
        XACIONA_DB_HOST = '127.0.0.1'
        XACIONA_DB_PORT = '5432'
        XACIONA_DB_NAME = $PostgreSQLDatabase
        XACIONA_DB_USER = 'xaciona_migrator'
        XACIONA_DB_PASSWORD = $Credential.PlainText
        PYTHONPATH = $Root
    }
    foreach ($Entry in $Values.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process')
    }

    Write-Host 'XACIONA PG-9.1 ADMINISTRATOR OPERATIONS MIGRATION 0005' -ForegroundColor Cyan
    Write-Host "Project:  $Root"
    Write-Host "Database: $PostgreSQLDatabase"
    Write-Host 'Role:     xaciona_migrator (transaction-local xaciona_owner)'
    if ($Apply) {
        Write-Host 'Mode:     APPLY; requires current migration version 0004 and only 0005 pending.' -ForegroundColor Yellow
    } else {
        Write-Host 'Mode:     PREFLIGHT; no migration or privilege changes will be performed.'
    }

    Push-Location $Root
    try {
        $Arguments = @($Cli, '--report', $ReportPath)
        if ($Apply) { $Arguments += '--apply' }
        & $Python @Arguments
        $ExitCode = $LASTEXITCODE
    } finally { Pop-Location }
    if ($ExitCode -ne 0) { throw "PG-9.1 migration runner failed with exit code $ExitCode. Review $ReportPath" }

    $Payload = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    if ($Apply -and ($Payload.status -ne 'passed' -or $Payload.after.current_version -ne '0005')) {
        throw 'Migration 0005 did not reach its expected postcondition.'
    }
    if (-not $Apply -and ($Payload.status -ne 'ready_for_apply' -or $Payload.before.current_version -ne '0004')) {
        throw 'Migration 0005 preflight was not ready; no changes were applied.'
    }
    Write-Host "PG-9.1 remediation status: $($Payload.status)" -ForegroundColor Green
    Write-Host "Report: $ReportPath"
} finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Old[$Name], 'Process') }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
    if ($Credential) { $Credential.PlainText = $null }
}
