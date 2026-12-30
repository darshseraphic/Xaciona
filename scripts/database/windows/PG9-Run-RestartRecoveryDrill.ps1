[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [ValidateRange(30,900)]
    [int]$TimeoutSeconds = 180,
    [string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.3 restart drill requires Windows and the existing CurrentUser DPAPI credential store.'
}
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Cli = Join-Path $Root 'scripts\database\pg9_restart_drill.py'
$Manifest = Join-Path $PSScriptRoot 'Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Python,$Cli,$Manifest)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-9.3 restart drill required file missing: $Path" }
}
$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $RunId = [guid]::NewGuid().ToString('N').Substring(0,12)
    $Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $ReportPath = Join-Path $ReportDirectory "PG93-restart-drill-$Stamp-$RunId.json"
} else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }
Import-Module $Manifest -Force -DisableNameChecking
$Credential = $null
$OldNames = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT')
$Old = @{}
foreach ($Name in $OldNames) { $Old[$Name] = [Environment]::GetEnvironmentVariable($Name,'Process') }
try {
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432'
        XACIONA_DB_NAME=$PostgreSQLDatabase; XACIONA_DB_USER='xaciona_app'; XACIONA_DB_PASSWORD=$Credential.PlainText
        XACIONA_DB_POOL_MIN='2'; XACIONA_DB_POOL_MAX='4'; XACIONA_DB_POOL_TIMEOUT='10'
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key,[string]$Entry.Value,'Process') }
    Write-Host 'XACIONA PG-9.3 CONTROLLED RESTART / POOL RECOVERY DRILL' -ForegroundColor Cyan
    Write-Host 'The script will NOT restart PostgreSQL. You must restart only the local staging service when prompted.' -ForegroundColor Yellow
    & $Python $Cli --timeout-seconds $TimeoutSeconds --report $ReportPath
    $ExitCode = $LASTEXITCODE
}
finally {
    foreach ($Name in $OldNames) { [Environment]::SetEnvironmentVariable($Name,$Old[$Name],'Process') }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
    if ($Credential) { $Credential.PlainText = $null }
}
Write-Host "Report: $ReportPath"
exit $ExitCode
