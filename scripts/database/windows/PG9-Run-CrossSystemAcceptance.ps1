[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg[a-z0-9_]*_test$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$DataDirectory,
    [string]$EvidenceRoot,
    [string]$ReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.1 requires Windows and the existing CurrentUser DPAPI credential store.'
}

$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Cli = Join-Path $Root 'scripts\database\pg9_cross_system_acceptance.py'
$Manifest = Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Python, $Cli, $Manifest)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-9.1 required file is missing: $Path" }
}

if ([string]::IsNullOrWhiteSpace($DataDirectory)) {
    if (-not [string]::IsNullOrWhiteSpace($env:XACIONACHAT_DATA)) { $DataDirectory = $env:XACIONACHAT_DATA }
    elseif (-not [string]::IsNullOrWhiteSpace($env:XACIONA_DATA)) { $DataDirectory = $env:XACIONA_DATA }
    elseif (-not [string]::IsNullOrWhiteSpace($env:OFFICECHAT_DATA)) { $DataDirectory = $env:OFFICECHAT_DATA }
    else { $DataDirectory = Join-Path $Root 'data' }
}
$DataDirectory = [IO.Path]::GetFullPath($DataDirectory)
if ([string]::IsNullOrWhiteSpace($SQLitePath)) { $SQLitePath = Join-Path $DataDirectory 'officechat.db' }
$SQLitePath = [IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) { throw "SQLite source database not found: $SQLitePath" }

if ([string]::IsNullOrWhiteSpace($EvidenceRoot)) { $EvidenceRoot = Join-Path $env:LOCALAPPDATA 'XACIONA' }
$EvidenceRoot = [IO.Path]::GetFullPath($EvidenceRoot)
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) { throw "PG evidence root not found: $EvidenceRoot" }

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
if (-not (Test-Path -LiteralPath $ReportDirectory -PathType Container)) {
    New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
}
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $Nonce = [guid]::NewGuid().ToString('N').Substring(0, 10)
    $ReportPath = Join-Path $ReportDirectory "PG91-cross-system-$Stamp-$Nonce.json"
}
else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }

$Bin = 'C:\Program Files\PostgreSQL\18\bin'
$PgIsReady = Join-Path $Bin 'pg_isready.exe'
if (-not (Test-Path -LiteralPath $PgIsReady -PathType Leaf)) { throw "PostgreSQL 18 pg_isready.exe not found: $PgIsReady" }
& $PgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }

Import-Module $Manifest -Force -DisableNameChecking
$Credential = $null
$Names = @(
    'XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME',
    'XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONACHAT_DATA'
)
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
        XACIONACHAT_DATA = $DataDirectory
    }
    foreach ($Entry in $Values.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process')
    }

    Write-Host 'XACIONA PG-9.1 CROSS-SYSTEM EVIDENCE AND DATA INTEGRITY' -ForegroundColor Cyan
    Write-Host "Project:   $Root"
    Write-Host "SQLite:    $SQLitePath (read-only)"
    Write-Host "Database:  $PostgreSQLDatabase"
    Write-Host 'Role:      xaciona_migrator (transaction-local xaciona_owner)'
    Write-Host 'Mode:      read-only; no DML, DDL, migrations, privilege changes, or key access.'

    & $Python $Cli --sqlite-path $SQLitePath --evidence-root $EvidenceRoot `
        --target-database $PostgreSQLDatabase --report $ReportPath
    $ExitCode = $LASTEXITCODE
    if ($ExitCode -eq 0) {
        Write-Host 'PG-9.1 CROSS-SYSTEM ACCEPTANCE PASSED' -ForegroundColor Green
    }
    elseif ($ExitCode -eq 2) {
        Write-Warning 'PG-9.1 completed its read-only checks but found a review-required item or blocker.'
    }
    else {
        throw "PG-9.1 runner failed with exit code $ExitCode. Inspect the diagnostic output."
    }
    Write-Host "Report: $ReportPath"
    exit $ExitCode
}
finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Old[$Name], 'Process') }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
    if ($Credential) { $Credential.PlainText = $null }
}
