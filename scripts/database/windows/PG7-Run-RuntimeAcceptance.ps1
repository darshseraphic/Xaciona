[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')][string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$StagingDataDirectory,
    [Parameter(Mandatory)][string]$PG75VerifyReport,
    [Parameter(Mandatory)][string]$PG76VerifyReport,
    [string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'PG-7.7 requires Windows CurrentUser DPAPI credentials.' }
$Root = [IO.Path]::GetFullPath((Get-Location).Path)
$Py = Join-Path $Root '.venv\Scripts\python.exe'
$Cli = Join-Path $Root 'scripts\database\pg7_runtime_acceptance.py'
$Manifest = Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Py,$Cli,$Manifest)) { if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-7.7 required file missing: $Path" } }
if (-not $StagingDataDirectory) { $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage' }
$StagingDataDirectory = [IO.Path]::GetFullPath($StagingDataDirectory)
foreach ($Name in @('audit.key','rate_limit.key','totp.key','.xaciona-pg7-staging','.xaciona-pg7-audit-chain-import-pending','.xaciona-pg7-audit-chain-ready')) {
    $Path = Join-Path $StagingDataDirectory $Name
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-7.7 staging prerequisite missing: $Name" }
    $Item = Get-Item -LiteralPath $Path -Force
    if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "PG-7.7 staging prerequisite is a reparse point: $Name" }
}
foreach ($Report in @($PG75VerifyReport,$PG76VerifyReport)) { if (-not (Test-Path -LiteralPath $Report -PathType Leaf)) { throw "Required prerequisite report missing: $Report" } }
$P75 = Get-Content -LiteralPath $PG75VerifyReport -Raw | ConvertFrom-Json
$P76 = Get-Content -LiteralPath $PG76VerifyReport -Raw | ConvertFrom-Json
if ($P75.phase -ne 'PG-7.5' -or $P75.mode -ne 'verify_only' -or $P75.status -ne 'passed' -or $P75.target.database -ne $PostgreSQLDatabase -or $P75.startup_guard.released -ne $true) { throw 'PG-7.5 signed startup release VerifyOnly report is not accepted.' }
if ($P76.phase -ne 'PG-7.6' -or $P76.mode -ne 'verify_only' -or $P76.status -ne 'passed' -or $P76.target.database -ne $PostgreSQLDatabase -or $P76.schema_migrations.current_version -ne '0004' -or @($P76.schema_migrations.pending_versions).Count -ne 0 -or $P76.audit_chain.status -ne 'verified' -or $P76.security_functions_installed -ne $true) { throw 'PG-7.6 VerifyOnly must confirm schema migration 0004, no pending migrations, installed security functions, and a verified audit chain.' }
$Reports = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path $Reports -PathType Container)) { throw 'PG-7 reports directory is missing.' }
$Now = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
if (-not $ReportPath) { $ReportPath = Join-Path $Reports "PG77-runtime-$Now-$([guid]::NewGuid().ToString('N').Substring(0,8)).json" }
else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }
Import-Module $Manifest -Force -DisableNameChecking
$AppCred = $null; $MigratorCred = $null
$Names = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT','XACIONACHAT_DATA','XACIONA_PG_MIGRATOR_PASSWORD','XACIONA_ALLOWED_HOSTS','XACIONA_DISABLE_BACKGROUND_MAINTENANCE')
$Old = @{}; foreach ($Name in $Names) { $Old[$Name] = [Environment]::GetEnvironmentVariable($Name,'Process') }
try {
    $AppCred = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    $MigratorCred = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432';
        XACIONA_DB_NAME=$PostgreSQLDatabase; XACIONA_DB_USER='xaciona_app'; XACIONA_DB_PASSWORD=$AppCred.PlainText;
        XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='12'; XACIONA_DB_POOL_TIMEOUT='30';
        XACIONACHAT_DATA=$StagingDataDirectory; XACIONA_PG_MIGRATOR_PASSWORD=$MigratorCred.PlainText;
        XACIONA_ALLOWED_HOSTS='127.0.0.1,localhost'; XACIONA_DISABLE_BACKGROUND_MAINTENANCE='1'
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key,[string]$Entry.Value,'Process') }
    & 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' }
    $Arguments = @($Cli,'--target-database',$PostgreSQLDatabase,'--staging-data-directory',$StagingDataDirectory,
        '--pg75-verify-report',[IO.Path]::GetFullPath($PG75VerifyReport),'--pg76-verify-report',[IO.Path]::GetFullPath($PG76VerifyReport),'--report',$ReportPath)
    & $Py @Arguments
    if ($LASTEXITCODE -ne 0) { throw "PG-7.7 runtime acceptance failed. Review $ReportPath" }
    Write-Host "PG-7.7 status: $((Get-Content $ReportPath -Raw | ConvertFrom-Json).status)" -ForegroundColor Green
    Write-Host "Report: $ReportPath"
}
finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name,$Old[$Name],'Process') }
    if ($AppCred -and $AppCred.SecureString) { $AppCred.SecureString.Dispose() }; if ($AppCred) { $AppCred.PlainText = $null }
    if ($MigratorCred -and $MigratorCred.SecureString) { $MigratorCred.SecureString.Dispose() }; if ($MigratorCred) { $MigratorCred.PlainText = $null }
}
