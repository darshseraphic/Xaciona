[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$PG51Report,
    [string]$StateMigrationReport,
    [string]$ReportPath,
    [string]$RuntimeReportPath,
    [switch]$Apply,
    [switch]$VerifyOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Apply -and $VerifyOnly) {
    throw 'Choose only one mode: -Apply or -VerifyOnly. Omitting both performs a read-only dry-run.'
}
if ($VerifyOnly -and [string]::IsNullOrWhiteSpace($StateMigrationReport)) {
    throw '-VerifyOnly requires -StateMigrationReport pointing to the original successful PG-5 apply report.'
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'The PG-5 Windows runner requires Windows and the existing CurrentUser DPAPI credential store.'
}

$ProjectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$PythonPath = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$MigrationCli = Join-Path $ProjectRoot 'scripts\database\pg5_migrate_messaging.py'
$RuntimeCli = Join-Path $ProjectRoot 'scripts\database\pg5_runtime_acceptance.py'
$CredentialManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($RequiredPath in @($PythonPath, $MigrationCli, $RuntimeCli, $CredentialManifest)) {
    if (-not (Test-Path -LiteralPath $RequiredPath -PathType Leaf)) {
        throw "Required PG-5 implementation file not found: $RequiredPath"
    }
}

if ([string]::IsNullOrWhiteSpace($SQLitePath)) {
    if (-not [string]::IsNullOrWhiteSpace($env:XACIONACHAT_DATA)) {
        $DataDirectory = $env:XACIONACHAT_DATA
    }
    elseif (-not [string]::IsNullOrWhiteSpace($env:XACIONA_DATA)) {
        $DataDirectory = $env:XACIONA_DATA
    }
    elseif (-not [string]::IsNullOrWhiteSpace($env:OFFICECHAT_DATA)) {
        $DataDirectory = $env:OFFICECHAT_DATA
    }
    else {
        $DataDirectory = Join-Path $ProjectRoot 'data'
    }
    $SQLitePath = Join-Path $DataDirectory 'officechat.db'
}
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) {
    throw 'The configured SQLite source database was not found.'
}

function Get-LatestPG51Report {
    param([Parameter(Mandatory)][string]$Directory, [Parameter(Mandatory)][string]$TargetDatabase)
    if (-not (Test-Path -LiteralPath $Directory -PathType Container)) {
        throw "PG-5.1 report directory is missing: $Directory"
    }
    $Candidates = Get-ChildItem -LiteralPath $Directory -Filter 'PG51-preflight-*.json' -File |
        Sort-Object LastWriteTimeUtc -Descending
    foreach ($Candidate in $Candidates) {
        try {
            $Payload = Get-Content -LiteralPath $Candidate.FullName -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
            if ($Payload.phase -ne 'PG-5.1') { continue }
            if ($Payload.status -notin @('ready_for_apply', 'ready_for_apply_with_warnings')) { continue }
            if ($Payload.mode -ne 'dry_run' -or $Payload.writes_performed -ne $false) { continue }
            if ($Payload.sqlite_source_modified -ne $false -or $Payload.cutover_authorized -ne $false) { continue }
            if ($Payload.source.backend -ne 'sqlite' -or $Payload.source.file_name -ne [System.IO.Path]::GetFileName($SQLitePath)) { continue }
            if ($Payload.target.backend -ne 'postgresql' -or $Payload.target.database -ne $TargetDatabase) { continue }
            $Age = [DateTime]::UtcNow - ([DateTimeOffset]::Parse([string]$Payload.generated_at).UtcDateTime)
            if ($Age.TotalMinutes -lt -5 -or (-not $VerifyOnly -and $Age.TotalHours -gt 24)) { continue }
            return $Candidate.FullName
        }
        catch { continue }
    }
    throw 'No suitable PG-5.1 preflight report was found. Supply -PG51Report explicitly or rerun PG-5.1.'
}

if ([string]::IsNullOrWhiteSpace($PG51Report)) {
    $PG51Report = Get-LatestPG51Report -Directory (Join-Path $env:LOCALAPPDATA 'XACIONA\PG5-Reports') -TargetDatabase $PostgreSQLDatabase
}
$PG51Report = [System.IO.Path]::GetFullPath($PG51Report)
if (-not (Test-Path -LiteralPath $PG51Report -PathType Leaf)) {
    throw "The supplied PG-5.1 report does not exist: $PG51Report"
}
if ($VerifyOnly) {
    $StateMigrationReport = [System.IO.Path]::GetFullPath($StateMigrationReport)
    if (-not (Test-Path -LiteralPath $StateMigrationReport -PathType Leaf)) {
        throw 'The original PG-5 successful apply report was not found.'
    }
}

$PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
if (Test-Path -LiteralPath $PgIsReady -PathType Leaf) {
    & $PgIsReady -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG5-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
if (Get-Command -Name 'Set-XacionaPrivateDirectoryAcl' -ErrorAction SilentlyContinue) {
    Set-XacionaPrivateDirectoryAcl -LiteralPath $ReportDirectory
}
$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$Nonce = [guid]::NewGuid().ToString('N').Substring(0, 8)
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $ModeLabel = if ($Apply) { 'apply' } elseif ($VerifyOnly) { 'verify' } else { 'dry-run' }
    $ReportPath = Join-Path $ReportDirectory "PG5-messaging-$ModeLabel-$Timestamp-$Nonce.json"
}
else {
    $ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
}
if ([string]::IsNullOrWhiteSpace($RuntimeReportPath)) {
    $RuntimeReportPath = Join-Path $ReportDirectory "PG5-runtime-$Timestamp-$Nonce.json"
}
else {
    $RuntimeReportPath = [System.IO.Path]::GetFullPath($RuntimeReportPath)
}
$AcceptanceMarkdownPath = Join-Path $ReportDirectory "PG5-ACCEPTANCE-$Timestamp-$Nonce.md"

$EnvironmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME',
    'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT', 'XACIONA_MIGRATOR_DB_PASSWORD',
    'XACIONA_DISABLE_BACKGROUND_MAINTENANCE'
)
$PreviousEnvironment = @{}
foreach ($Name in $EnvironmentNames) {
    $PreviousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
}
$Module = $null
$MigratorCredential = $null
$AppCredential = $null
$MigrationExitCode = 1
$RuntimeExitCode = 1
$DidApply = [bool]$Apply
$ReportPayload = $null

try {
    $Module = Import-Module -Name $CredentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $MigratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    if ([string]::IsNullOrWhiteSpace([string]$MigratorCredential.PlainText)) {
        throw 'Protected xaciona_migrator credential is empty.'
    }
    if ($Apply -or $VerifyOnly) {
        $AppCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
        if ([string]::IsNullOrWhiteSpace([string]$AppCredential.PlainText)) {
            throw 'Protected xaciona_app credential is empty.'
        }
    }

    $CommonValues = @{
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = $PostgreSQLDatabase
        'XACIONA_DB_POOL_MIN' = '0'
        'XACIONA_DB_POOL_MAX' = '1'
        'XACIONA_DB_POOL_TIMEOUT' = '5'
    }
    foreach ($Entry in $CommonValues.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process')
    }
    [Environment]::SetEnvironmentVariable('XACIONA_DB_USER', 'xaciona_migrator', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD', [string]$MigratorCredential.PlainText, 'Process')

    $MigrationArguments = @(
        $MigrationCli,
        '--sqlite-path', $SQLitePath,
        '--preflight-report', $PG51Report,
        '--report', $ReportPath
    )
    if ($Apply) { $MigrationArguments += '--apply' }
    elseif ($VerifyOnly) {
        $MigrationArguments += @('--verify-only', '--state-migration-report', $StateMigrationReport)
    }

    $ModeLabel = 'dry_run'
    if ($Apply) { $ModeLabel = 'apply' }
    elseif ($VerifyOnly) { $ModeLabel = 'verify_only' }
    Write-Host 'XACIONA PG-5 combined messaging/groups/conversation migration' -ForegroundColor Cyan
    Write-Host "Project:  $ProjectRoot"
    Write-Host "Database: $PostgreSQLDatabase"
    Write-Host "Mode:     $ModeLabel"
    Write-Host 'SQLite: read-only; production traffic remains on SQLite.'
    Write-Host 'PostgreSQL: isolated staging target; DPAPI credentials are process-scoped.'
    Write-Host 'Redis: not used for durable messaging migration.'

    Push-Location $ProjectRoot
    try {
        & $PythonPath @MigrationArguments
        $MigrationExitCode = $LASTEXITCODE
    }
    finally { Pop-Location }

    if ($MigrationExitCode -ne 0) {
        throw "PG-5 migration command returned exit code $MigrationExitCode. No success is asserted; inspect the sanitized report if it was created."
    }
    if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
        throw 'The PG-5 migration report was not created.'
    }
    $ReportPayload = Get-Content -LiteralPath $ReportPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    if ($ReportPayload.phase -ne 'PG-5.2-5.6' -or $ReportPayload.target.database -ne $PostgreSQLDatabase -or
        $ReportPayload.sqlite_source_modified -ne $false -or $ReportPayload.cutover_authorized -ne $false) {
        throw 'The PG-5 migration report failed target/source-protection/cutover invariants.'
    }

    if (-not $Apply -and -not $VerifyOnly) {
        if ($ReportPayload.mode -ne 'dry_run' -or $ReportPayload.status -ne 'ready_for_apply' -or $ReportPayload.writes_performed -ne $false) {
            throw 'PG-5 dry-run did not return ready_for_apply with no writes.'
        }
        Write-Host "PG-5 dry-run: $($ReportPayload.status)" -ForegroundColor Green
        Write-Host "Migration report: $ReportPath" -ForegroundColor Green
        Write-Host 'No PG-5 rows were imported. Review the report before using -Apply.' -ForegroundColor Yellow
        return
    }

    if ($Apply) {
        if ($ReportPayload.mode -ne 'apply' -or $ReportPayload.status -ne 'passed' -or $ReportPayload.writes_performed -ne $true) {
            throw 'PG-5 Apply did not produce a successful committed migration report.'
        }
    }
    else {
        if ($ReportPayload.mode -ne 'verify_only' -or $ReportPayload.status -ne 'passed' -or $ReportPayload.writes_performed -ne $false) {
            throw 'PG-5 VerifyOnly did not independently reconcile the original apply report.'
        }
    }

    # Run the actual application as xaciona_app. The migrator secret is kept
    # only in this process for deterministic cleanup of disposable fixtures.
    [Environment]::SetEnvironmentVariable('XACIONA_DB_USER', 'xaciona_app', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD', [string]$AppCredential.PlainText, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_MIGRATOR_DB_PASSWORD', [string]$MigratorCredential.PlainText, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DISABLE_BACKGROUND_MAINTENANCE', '1', 'Process')

    $RuntimeArguments = @($RuntimeCli, '--report', $RuntimeReportPath)
    Push-Location $ProjectRoot
    try {
        & $PythonPath @RuntimeArguments
        $RuntimeExitCode = $LASTEXITCODE
    }
    finally { Pop-Location }
    if ($RuntimeExitCode -ne 0) {
        if ($Apply) {
            throw "PG-5.6 runtime acceptance failed after the PG-5 data transaction may have committed. Do NOT rerun -Apply. Fix the runtime issue, then rerun this script with -VerifyOnly -StateMigrationReport '$ReportPath'. Data apply report: $ReportPath"
        }
        throw "PG-5.6 runtime acceptance failed during VerifyOnly. The original PG-5 data remains committed; fix the runtime issue and rerun -VerifyOnly with the original apply report."
    }
    if (-not (Test-Path -LiteralPath $RuntimeReportPath -PathType Leaf)) {
        throw 'The PG-5.6 runtime report was not created.'
    }
    $RuntimePayload = Get-Content -LiteralPath $RuntimeReportPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    if ($RuntimePayload.phase -ne 'PG-5.6' -or $RuntimePayload.status -ne 'passed' -or
        $RuntimePayload.production_cutover_authorized -ne $false -or
        $RuntimePayload.fixtures.temporary_sessions_remaining -ne 0 -or
        $RuntimePayload.fixtures.temporary_sessions_removed -ne $RuntimePayload.fixtures.temporary_sessions_created -or
        $RuntimePayload.fixtures.temporary_message_removed -ne $true -or
        $RuntimePayload.fixtures.temporary_dm_removed -ne $true -or
        $RuntimePayload.fixtures.temporary_block_removed -ne $true -or
        $RuntimePayload.fixtures.temporary_conversation_state_rows_remaining -ne 0 -or
        $RuntimePayload.fixtures.existing_conversation_state_restored -ne $true -or
        $RuntimePayload.checks.runtime_fixture_cleanup -ne $true -or
        $RuntimePayload.checks.websocket_cleanup_on_disconnect -ne $true -or
        $RuntimePayload.fixtures.raw_tokens_reported -ne $false -or
        $RuntimePayload.fixtures.message_bodies_reported -ne $false) {
        throw 'PG-5.6 runtime report did not satisfy all acceptance, WebSocket and fixture-cleanup requirements.'
    }
    foreach ($CheckName in $RuntimePayload.checks.PSObject.Properties.Name) {
        if ($RuntimePayload.checks.$CheckName -ne $true) {
            throw "PG-5.6 runtime check '$CheckName' did not pass."
        }
    }

    $Markdown = @"
# XACIONA PG-5 Acceptance

- Generated: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')
- Target: $PostgreSQLDatabase
- Data migration: $($ReportPayload.status) ($($ReportPayload.mode))
- Runtime acceptance: $($RuntimePayload.status)
- SQLite modified: false
- Production cutover authorized: false

## Migrated table counts

| Table | Source rows | Target rows after |
|---|---:|---:|
"@
    foreach ($TableName in ($ReportPayload.tables.PSObject.Properties.Name | Sort-Object)) {
        $TableResult = $ReportPayload.tables.$TableName
        $SourceRows = $null
        $TargetRows = $null
        if ($null -ne $TableResult.PSObject.Properties['source_rows']) {
            $SourceRows = $TableResult.source_rows
        }
        elseif ($null -ne $TableResult.PSObject.Properties['rows']) {
            $SourceRows = $TableResult.rows
        }
        if ($null -ne $TableResult.PSObject.Properties['target_rows_after']) {
            $TargetRows = $TableResult.target_rows_after
        }
        elseif ($null -ne $TableResult.PSObject.Properties['rows']) {
            $TargetRows = $TableResult.rows
        }
        $Markdown += "`n| $TableName | $SourceRows | $TargetRows |"
    }
    $Markdown += "`n`n## Runtime checks`n`n"
    foreach ($CheckName in $RuntimePayload.checks.PSObject.Properties.Name) {
        $Markdown += "- [x] $CheckName`n"
    }
    $Markdown += "`n## Evidence`n`n- Data report: $ReportPath`n- Runtime report: $RuntimeReportPath`n"
    [System.IO.File]::WriteAllText($AcceptanceMarkdownPath, $Markdown, [System.Text.UTF8Encoding]::new($false))

    Write-Host 'PG-5.2–PG-5.5 data migration and reconciliation: PASSED' -ForegroundColor Green
    Write-Host 'PG-5.6 actual HTTP/WebSocket runtime acceptance: PASSED' -ForegroundColor Green
    Write-Host "Data report: $ReportPath" -ForegroundColor Green
    Write-Host "Runtime report: $RuntimeReportPath" -ForegroundColor Green
    Write-Host "Acceptance summary: $AcceptanceMarkdownPath" -ForegroundColor Green
    Write-Host 'PG-5 OVERALL: PASSED' -ForegroundColor Green
    Write-Host 'Production cutover remains unauthorized; SQLite remains the production source.' -ForegroundColor Yellow
}
finally {
    foreach ($Name in $EnvironmentNames) {
        [Environment]::SetEnvironmentVariable($Name, $PreviousEnvironment[$Name], 'Process')
    }
    if ($MigratorCredential) {
        $MigratorCredential.PlainText = $null
        if ($MigratorCredential.SecureString) { $MigratorCredential.SecureString.Dispose() }
    }
    if ($AppCredential) {
        $AppCredential.PlainText = $null
        if ($AppCredential.SecureString) { $AppCredential.SecureString.Dispose() }
    }
    if ($Module) { Remove-Module -ModuleInfo $Module -Force -ErrorAction SilentlyContinue }
    Write-Host 'Original process environment restored; application and migrator credential references cleared.' -ForegroundColor DarkGray
}
