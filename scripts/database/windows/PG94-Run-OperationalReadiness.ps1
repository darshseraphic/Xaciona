[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg[a-z0-9_]*_test$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$PostgreSQLHost = '127.0.0.1',
    [ValidateRange(1,65535)][int]$PostgreSQLPort = 5432,
    [ValidateRange(1,128)][int]$ApplicationProcesses = 1,
    [string]$PostgreSQLServiceName = 'XacionaPostgreSQL18'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.4.1 requires Windows and the current-user DPAPI credential store.'
}
if ($PostgreSQLHost -notin @('127.0.0.1', 'localhost', '::1')) {
    throw 'PG-9.4.1 is restricted to loopback PostgreSQL staging.'
}
$SupportedServiceName = (
    $PostgreSQLServiceName -match '^XacionaPostgreSQL[0-9]{2}$' -or
    $PostgreSQLServiceName -match '^postgresql-x64-[0-9]{2}$'
)
if (-not $SupportedServiceName) {
    throw 'Unsupported PostgreSQL Windows service name. Accepted formats are XacionaPostgreSQLNN and postgresql-x64-NN.'
}

$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$PythonScript = Join-Path $ProjectRoot 'scripts\database\pg94_operational_readiness.py'
$CredentialManifest = Join-Path $PSScriptRoot 'Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Python, $PythonScript, $CredentialManifest)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "PG-9.4.1 required file is missing: $Path"
    }
}

$Service = Get-CimInstance -ClassName Win32_Service -Filter "Name='$PostgreSQLServiceName'"
if (-not $Service) { throw "PostgreSQL Windows service '$PostgreSQLServiceName' was not found." }
if ([string]$Service.PathName -notmatch '(?i)(?:^|[\\/])(?:pg_ctl|postgres)\.exe(?:"|\s|$)') {
    throw 'The selected Windows service command line does not identify a PostgreSQL server executable.'
}
if ([string]$Service.State -ne 'Running') {
    throw "PostgreSQL service '$PostgreSQLServiceName' must already be running; this inventory will not start or restart it."
}
$DataMatch = [regex]::Match([string]$Service.PathName, '(?i)(?:-D|--pgdata)\s+(?:"([^"]+)"|([^\s]+))')
if (-not $DataMatch.Success) {
    throw 'Could not safely identify the PostgreSQL service data directory from its service command line.'
}
$PostgreSQLDataDirectory = if ($DataMatch.Groups[1].Success) { $DataMatch.Groups[1].Value } else { $DataMatch.Groups[2].Value }
if (-not (Test-Path -LiteralPath $PostgreSQLDataDirectory -PathType Container)) {
    throw 'The PostgreSQL service data directory does not exist.'
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
$BackupWorkspace = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Backups'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
$ReportPath = Join-Path $ReportDirectory ('PG94-operational-readiness-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $RunId + '.json')

$Pg93Reports = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
$Pg93 = Get-ChildItem -LiteralPath $Pg93Reports -Filter 'PG93-recovery-*.json' -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $Pg93) { throw 'A passed PG-9.3 recovery report is required before PG-9.4 inventory.' }
$Pg93Data = Get-Content -LiteralPath $Pg93.FullName -Raw | ConvertFrom-Json
if ($Pg93Data.phase -ne 'PG-9.3' -or $Pg93Data.status -ne 'passed' -or $Pg93Data.source_database -ne $PostgreSQLDatabase) {
    throw 'The latest PG-9.3 recovery report is not a passed report for the requested staging database.'
}

$Names = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT',
    'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD'
)
$Previous = @{}
foreach ($Name in $Names) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Credential = $null

try {
    Import-Module $CredentialManifest -Force -DisableNameChecking
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    if ([string]::IsNullOrWhiteSpace($Credential.PlainText)) {
        throw 'Protected xaciona_app credential could not be resolved.'
    }
    [Environment]::SetEnvironmentVariable('XACIONA_DB_BACKEND', 'postgresql', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_HOST', $PostgreSQLHost, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PORT', [string]$PostgreSQLPort, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_NAME', $PostgreSQLDatabase, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_USER', 'xaciona_app', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD', [string]$Credential.PlainText, 'Process')

    $StartMode = switch ([string]$Service.StartMode) {
        'Auto' { 'automatic' }
        'Automatic' { 'automatic' }
        'Manual' { 'manual' }
        'Disabled' { 'disabled' }
        default { 'unknown' }
    }
    $AccountClass = switch -Regex ([string]$Service.StartName) {
        '^(LocalSystem|NT AUTHORITY\\SYSTEM)$' { 'local_system'; break }
        '^NT AUTHORITY\\LocalService$' { 'local_service'; break }
        '^NT AUTHORITY\\NetworkService$' { 'network_service'; break }
        default { if ([string]$Service.StartName -match '\\') { 'domain_account' } else { 'local_account' } }
    }

    Write-Host ''
    Write-Host 'XACIONA PG-9.4.1 OPERATIONAL READINESS INVENTORY' -ForegroundColor Cyan
    Write-Host ('Database: ' + $PostgreSQLDatabase)
    Write-Host ('Endpoint: ' + $PostgreSQLHost + ':' + $PostgreSQLPort)
    Write-Host ('PostgreSQL service: ' + $PostgreSQLServiceName + ' (' + $Service.State + ')')
    Write-Host 'Role: xaciona_app'
    Write-Host 'Mode: read-only inventory; no DML, DDL, migrations, credential rotation, service restart, or SQLite access.' -ForegroundColor DarkCyan

    $Arguments = @(
        '--report-path', $ReportPath,
        '--application-processes', [string]$ApplicationProcesses,
        '--pg-data-directory', $PostgreSQLDataDirectory,
        '--backup-workspace', $BackupWorkspace,
        '--pg93-recovery-report', $Pg93.FullName,
        '--credential-store-verified',
        '--service-status', ([string]$Service.State).ToLowerInvariant(),
        '--service-start-mode', $StartMode,
        '--service-account-class', $AccountClass
    )
    & $Python $PythonScript @Arguments
    $ExitCode = $LASTEXITCODE
    if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
        throw 'PG-9.4.1 did not create its operational readiness report.'
    }
    $Result = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    if ($ExitCode -ne 0 -or $Result.status -ne 'inventory_complete') {
        throw ('PG-9.4.1 inventory did not complete. Inspect report: ' + $ReportPath)
    }
    Write-Host ''
    Write-Host 'PG-9.4.1 OPERATIONAL INVENTORY COMPLETE' -ForegroundColor Green
    Write-Host ('Report: ' + $ReportPath) -ForegroundColor Green
    Write-Host 'Note: PG-9.4 overall acceptance remains open; policy thresholds, alert routing, credential rotation ownership and runbooks require review.' -ForegroundColor Yellow
}
finally {
    foreach ($Name in $Names) {
        [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], 'Process')
    }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
    if ($Credential) { $Credential.PlainText = $null }
}
