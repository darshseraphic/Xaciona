[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PreflightReport,
    [Parameter(Mandatory)][string]$UserMigrationReport,
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$TotpKey,
    [string]$StateMigrationReport,
    [switch]$Apply,
    [switch]$VerifyOnly
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

if ($Apply -and $VerifyOnly) { throw 'Choose either -Apply or -VerifyOnly, not both.' }
if ($VerifyOnly -and [string]::IsNullOrWhiteSpace($StateMigrationReport)) { throw '-VerifyOnly requires -StateMigrationReport pointing to the original PG-4.3–PG-4.6 apply report.' }
if ($StateMigrationReport -and -not (Test-Path -LiteralPath $StateMigrationReport -PathType Leaf)) { throw 'The supplied PG-4.3–PG-4.6 state report was not found.' }
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'This runner requires Windows and the existing CurrentUser DPAPI credential store.'
}

$projectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$migrationHarness = Join-Path $projectRoot 'scripts\database\pg4_migrate_account_state.py'
$runtimeHarness = Join-Path $projectRoot 'scripts\database\pg4_runtime_acceptance.py'
$credentialManifest = Join-Path $projectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($path in @($pythonPath, $migrationHarness, $runtimeHarness, $credentialManifest, $PreflightReport, $UserMigrationReport)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Required file not found: $path" }
}

if ([string]::IsNullOrWhiteSpace($SQLitePath)) {
    $dataDirectory = if ($env:XACIONACHAT_DATA) { $env:XACIONACHAT_DATA } elseif ($env:XACIONA_DATA) { $env:XACIONA_DATA } elseif ($env:OFFICECHAT_DATA) { $env:OFFICECHAT_DATA } else { Join-Path $projectRoot 'data' }
    $SQLitePath = Join-Path $dataDirectory 'officechat.db'
}
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) { throw 'The configured SQLite source database was not found.' }
if ($TotpKey) { $TotpKey = [System.IO.Path]::GetFullPath($TotpKey) }

$service = Get-Service -Name 'postgresql-x64-18' -ErrorAction Stop
if ($service.Status -ne 'Running') { throw 'PostgreSQL service is not running.' }
$pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
if (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) { throw "PostgreSQL readiness utility not found: $pgIsReady" }
& $pgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }

$environmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME',
    'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT', 'XACIONA_MIGRATOR_DB_PASSWORD'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) { $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }

$module = $null
$migratorCredential = $null
$appCredential = $null
$migrationReportPath = $null
$runtimeReportPath = $null
$exitCode = 1
$reportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG43-46-Reports'

try {
    New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
    $module = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $migratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $appCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    if ([string]::IsNullOrWhiteSpace([string]$migratorCredential.PlainText)) { throw 'Protected xaciona_migrator credential is empty.' }
    if ([string]::IsNullOrWhiteSpace([string]$appCredential.PlainText)) { throw 'Protected xaciona_app credential is empty.' }

    $commonValues = @{
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = $PostgreSQLDatabase
        'XACIONA_DB_POOL_MIN' = '0'
        'XACIONA_DB_POOL_MAX' = '1'
        'XACIONA_DB_POOL_TIMEOUT' = '5'
        'XACIONA_MIGRATOR_DB_PASSWORD' = [string]$migratorCredential.PlainText
    }

    # Import and reconcile with the dedicated migrator identity.
    $processValues = $commonValues.Clone()
    $processValues['XACIONA_DB_USER'] = 'xaciona_migrator'
    $processValues['XACIONA_DB_PASSWORD'] = [string]$migratorCredential.PlainText
    foreach ($entry in $processValues.GetEnumerator()) { [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process') }

    $timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $nonce = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $migrationReportPath = Join-Path $reportDirectory ("PG43-46-account-state-$timestamp-$nonce.json")
    $arguments = @(
        $migrationHarness,
        '--sqlite-path', $SQLitePath,
        '--preflight-report', [System.IO.Path]::GetFullPath($PreflightReport),
        '--user-migration-report', [System.IO.Path]::GetFullPath($UserMigrationReport),
        '--report', $migrationReportPath
    )
    if ($TotpKey) { $arguments += @('--totp-key', $TotpKey) }
    if ($StateMigrationReport) { $arguments += @('--state-migration-report', [System.IO.Path]::GetFullPath($StateMigrationReport)) }
    if ($Apply) { $arguments += '--apply' }
    elseif ($VerifyOnly) { $arguments += '--verify-only' }

    if (Get-Command -Name 'Set-XacionaPrivateDirectoryAcl' -ErrorAction SilentlyContinue) {
        Set-XacionaPrivateDirectoryAcl -LiteralPath $reportDirectory
    }

    Push-Location $projectRoot
    try {
        & $pythonPath @arguments
        $exitCode = $LASTEXITCODE
    }
    finally { Pop-Location }

    if ($exitCode -ne 0) { throw "Combined PG-4.3–PG-4.6 migration failed with exit code $exitCode. Inspect the sanitized output; no overall success is asserted." }
    if (-not (Test-Path -LiteralPath $migrationReportPath -PathType Leaf)) { throw 'Combined PG-4.3–PG-4.6 migration report was not created.' }
    $migrationReport = Get-Content -LiteralPath $migrationReportPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ($migrationReport.phase -ne 'PG-4.3-4.6' -or $migrationReport.sqlite_source_modified -ne $false -or $migrationReport.cutover_authorized -ne $false) {
        throw 'Combined migration report failed source-protection or cutover invariants.'
    }
    if ($Apply -or $VerifyOnly) {
        if (
            $migrationReport.subphases.'PG-4.3'.status -ne 'passed' -or
            $migrationReport.subphases.'PG-4.4'.status -ne 'passed' -or
            $migrationReport.subphases.'PG-4.5'.status -ne 'passed'
        ) {
            throw 'Combined migration did not pass PG-4.3, PG-4.4 and PG-4.5. Do not report PG-4 complete.'
        }
        if ($migrationReport.subphases.'PG-4.6'.status -ne 'data_contracts_passed') {
            throw 'PG-4.6 database contract/reconciliation checks did not pass.'
        }
    }
    Write-Host "Combined PG-4.3–PG-4.6 data status: $($migrationReport.status)" -ForegroundColor Green
    Write-Host "Migration report: $migrationReportPath" -ForegroundColor Green

    if ($Apply -or $VerifyOnly) {
        # Run the real application session resolver under xaciona_app. The
        # migrator secret is retained only in this process for temporary probes.
        $processValues = $commonValues.Clone()
        $processValues['XACIONA_DB_USER'] = 'xaciona_app'
        $processValues['XACIONA_DB_PASSWORD'] = [string]$appCredential.PlainText
        foreach ($entry in $processValues.GetEnumerator()) { [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process') }

        $runtimeReportPath = Join-Path $reportDirectory ("PG46-runtime-$timestamp-$nonce.json")
        Push-Location $projectRoot
        try {
            & $pythonPath $runtimeHarness $runtimeReportPath
            $runtimeExitCode = $LASTEXITCODE
        }
        finally { Pop-Location }
        if ($runtimeExitCode -ne 0) {
            throw "PG-4.6 application runtime acceptance failed with exit code $runtimeExitCode. The imported data may already be committed; run -VerifyOnly after resolving the issue. Do not re-run -Apply."
        }
        if (-not (Test-Path -LiteralPath $runtimeReportPath -PathType Leaf)) { throw 'PG-4.6 runtime acceptance report was not created.' }
        $runtimeReport = Get-Content -LiteralPath $runtimeReportPath -Raw | ConvertFrom-Json -ErrorAction Stop
        if ($runtimeReport.phase -ne 'PG-4.6' -or $runtimeReport.status -ne 'passed' -or $runtimeReport.production_cutover_authorized -ne $false -or $runtimeReport.probe.temporary_sessions_remaining -ne 0) {
            throw 'PG-4.6 runtime report did not satisfy the application-role and probe-cleanup contract.'
        }
        Write-Host "PG-4.6 runtime acceptance: $($runtimeReport.status)" -ForegroundColor Green
        Write-Host "Runtime report: $runtimeReportPath" -ForegroundColor Green
        Write-Host "PG-4.3–PG-4.6 OVERALL: PASSED" -ForegroundColor Green
    }
    else {
        Write-Host 'PG-4.3–PG-4.5 DRY-RUN: READY FOR APPLY' -ForegroundColor Cyan
        Write-Host 'PG-4.6 application runtime probe will execute after -Apply or -VerifyOnly.' -ForegroundColor DarkGray
    }
}
finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
    if ($migratorCredential) {
        $migratorCredential.PlainText = $null
        if ($migratorCredential.SecureString) { $migratorCredential.SecureString.Dispose() }
    }
    if ($appCredential) {
        $appCredential.PlainText = $null
        if ($appCredential.SecureString) { $appCredential.SecureString.Dispose() }
    }
    if ($module) { Remove-Module -ModuleInfo $module -Force -ErrorAction SilentlyContinue }
    Write-Host 'Original process environment restored; application and migrator credential references cleared.' -ForegroundColor DarkGray
}
