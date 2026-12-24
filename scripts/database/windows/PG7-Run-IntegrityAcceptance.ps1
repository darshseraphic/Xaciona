[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')][string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$StagingDataDirectory,
    [Parameter(Mandatory)][string]$PG76VerifyReport,
    [Parameter(Mandatory)][string]$PG77RuntimeReport,
    [ValidateRange(2,32)][int]$Workers = 8,
    [ValidateRange(2,100)][int]$EventsPerWorker = 10,
    [string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'PG-7.8 concurrency acceptance requires Windows CurrentUser DPAPI credentials.' }
$Root = [IO.Path]::GetFullPath((Get-Location).Path)
$Py = Join-Path $Root '.venv\Scripts\python.exe'; $Cli = Join-Path $Root 'scripts\database\pg7_integrity.py'
$Manifest = Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Py,$Cli,$Manifest,$PG76VerifyReport,$PG77RuntimeReport)) { if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-7.8 required file/report missing: $Path" } }
if (-not $StagingDataDirectory) { $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage' }
$StagingDataDirectory = [IO.Path]::GetFullPath($StagingDataDirectory)
$Reports = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
$P76 = Get-Content -LiteralPath $PG76VerifyReport -Raw | ConvertFrom-Json; $P77 = Get-Content -LiteralPath $PG77RuntimeReport -Raw | ConvertFrom-Json
if ($P76.phase -ne 'PG-7.6' -or $P76.mode -ne 'verify_only' -or $P76.status -ne 'passed' -or $P76.target.database -ne $PostgreSQLDatabase) { throw 'PG-7.6 VerifyOnly report is not accepted.' }
if ($P77.phase -ne 'PG-7.7' -or $P77.mode -ne 'runtime_acceptance' -or $P77.status -ne 'passed' -or $P77.target.database -ne $PostgreSQLDatabase) { throw 'PG-7.7 runtime report is not accepted.' }
if (-not $ReportPath) { $ReportPath = Join-Path $Reports "PG78-concurrency-$(Get-Date -Format 'yyyyMMdd-HHmmss-fff')-$([guid]::NewGuid().ToString('N').Substring(0,8)).json" }
else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }
Import-Module $Manifest -Force -DisableNameChecking
$Credential = $null
$Names = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT','XACIONACHAT_DATA')
$Old = @{}; foreach ($Name in $Names) { $Old[$Name] = [Environment]::GetEnvironmentVariable($Name,'Process') }
try {
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    $Values = @{ XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432'; XACIONA_DB_NAME=$PostgreSQLDatabase; XACIONA_DB_USER='xaciona_app'; XACIONA_DB_PASSWORD=$Credential.PlainText; XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='16'; XACIONA_DB_POOL_TIMEOUT='30'; XACIONACHAT_DATA=$StagingDataDirectory }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key,[string]$Entry.Value,'Process') }
    & 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' }
    $Arguments = @($Cli,'--target-database',$PostgreSQLDatabase,'--mode','concurrency','--staging-data-directory',$StagingDataDirectory,
        '--pg76-verify-report',[IO.Path]::GetFullPath($PG76VerifyReport),'--pg77-runtime-report',[IO.Path]::GetFullPath($PG77RuntimeReport),
        '--workers',[string]$Workers,'--events-per-worker',[string]$EventsPerWorker,'--report',$ReportPath)
    & $Py @Arguments
    if ($LASTEXITCODE -ne 0) { throw "PG-7.8 concurrency acceptance failed. Review $ReportPath" }
    Write-Host "PG-7.8 concurrency status: $((Get-Content $ReportPath -Raw | ConvertFrom-Json).status)" -ForegroundColor Green
    Write-Host "Report: $ReportPath"
}
finally {
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name,$Old[$Name],'Process') }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }; if ($Credential) { $Credential.PlainText = $null }
}
