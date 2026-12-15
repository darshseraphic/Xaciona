[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$SourceDataDirectory,
    [string]$TargetStorageRoot,
    [string]$PG5DataReport,
    [string]$PG5RuntimeReport,
    [string]$DryRunReport,
    [string]$StateMigrationReport,
    [string]$ReportPath,
    [string]$RuntimeReportPath,
    [switch]$Apply,
    [switch]$VerifyOnly,
    [switch]$MetadataOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-PG6PrivateDirectoryAcl {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$LiteralPath)

    $Directory = Get-Item -LiteralPath $LiteralPath -Force -ErrorAction Stop
    if (-not $Directory.PSIsContainer -or
        (($Directory.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "PG-6 storage path must be a normal directory, not a reparse point: $LiteralPath"
    }

    $Acl = Get-Acl -LiteralPath $LiteralPath -ErrorAction Stop
    if (-not $Acl.AreAccessRulesProtected) {
        throw "PG-6 storage directory DACL is not protected from inheritance: $LiteralPath"
    }

    $ExpectedSids = @(
        [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value,
        'S-1-5-18'
    ) | Select-Object -Unique
    $FullControl = [int][System.Security.AccessControl.FileSystemRights]::FullControl
    $GrantedFullControl = @{}
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($Rule in $Rules) {
        if ($Rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) {
            continue
        }
        $Sid = $Rule.IdentityReference.Value
        if ($Sid -notin $ExpectedSids) {
            throw "PG-6 storage directory grants access to an unexpected principal: $LiteralPath"
        }
        if (([int]$Rule.FileSystemRights -band $FullControl) -ne $FullControl) {
            throw "PG-6 storage directory does not grant required full control to an allowed principal: $LiteralPath"
        }
        $GrantedFullControl[$Sid] = $true
    }
    foreach ($Sid in $ExpectedSids) {
        if (-not $GrantedFullControl.ContainsKey($Sid)) {
            throw "PG-6 storage directory is missing its private full-control principal: $LiteralPath"
        }
    }
}

if ($Apply -and $VerifyOnly) {
    throw 'Choose only one mode: -Apply or -VerifyOnly. Omitting both performs a read-only PG-6.1 dry-run.'
}
if ($Apply -and [string]::IsNullOrWhiteSpace($DryRunReport)) {
    throw '-Apply requires -DryRunReport pointing to a successful PG-6.1 dry-run report reviewed by you.'
}
if ($VerifyOnly -and [string]::IsNullOrWhiteSpace($StateMigrationReport)) {
    throw '-VerifyOnly requires -StateMigrationReport pointing to the original successful PG-6 Apply report.'
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'The PG-6 runner requires Windows and the existing CurrentUser DPAPI credential store.'
}

$ProjectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$PythonPath = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$MigrationCli = Join-Path $ProjectRoot 'scripts\database\pg6_migrate_files_polls.py'
$RuntimeCli = Join-Path $ProjectRoot 'scripts\database\pg6_runtime_acceptance.py'
$CredentialManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$ProvisioningManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psd1'
foreach ($RequiredPath in @($PythonPath, $MigrationCli, $RuntimeCli, $CredentialManifest, $ProvisioningManifest)) {
    if (-not (Test-Path -LiteralPath $RequiredPath -PathType Leaf)) {
        throw "Required PG-6 implementation file not found: $RequiredPath"
    }
}

if ([string]::IsNullOrWhiteSpace($SourceDataDirectory)) {
    if (-not [string]::IsNullOrWhiteSpace($env:XACIONACHAT_DATA)) { $SourceDataDirectory = $env:XACIONACHAT_DATA }
    elseif (-not [string]::IsNullOrWhiteSpace($env:XACIONA_DATA)) { $SourceDataDirectory = $env:XACIONA_DATA }
    elseif (-not [string]::IsNullOrWhiteSpace($env:OFFICECHAT_DATA)) { $SourceDataDirectory = $env:OFFICECHAT_DATA }
    else { $SourceDataDirectory = Join-Path $ProjectRoot 'data' }
}
$SourceDataDirectory = [System.IO.Path]::GetFullPath($SourceDataDirectory)
if ([string]::IsNullOrWhiteSpace($SQLitePath)) {
    $SQLitePath = Join-Path $SourceDataDirectory 'officechat.db'
}
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) {
    throw "The configured SQLite source database was not found: $SQLitePath"
}
$SourceFilesDirectory = Join-Path $SourceDataDirectory 'files'
$SourceTempDirectory = Join-Path $SourceDataDirectory 'uploads_tmp'
foreach ($SourceDirectory in @($SourceFilesDirectory, $SourceTempDirectory)) {
    if (-not (Test-Path -LiteralPath $SourceDirectory -PathType Container)) {
        throw "The source storage directory is missing: $SourceDirectory. PG-6 will not create or guess source paths."
    }
}

if ([string]::IsNullOrWhiteSpace($TargetStorageRoot)) {
    $TargetStorageRoot = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$TargetStorageRoot = [System.IO.Path]::GetFullPath($TargetStorageRoot)
$TargetFilesDirectory = Join-Path $TargetStorageRoot 'files'
$TargetTempDirectory = Join-Path $TargetStorageRoot 'uploads_tmp'

$PG5ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG5-Reports'
if ([string]::IsNullOrWhiteSpace($PG5DataReport)) {
    $PG5DataReport = Join-Path $PG5ReportDirectory 'PG5-messaging-verify-20261215-210922-609-f030e682.json'
}
if ([string]::IsNullOrWhiteSpace($PG5RuntimeReport)) {
    $PG5RuntimeReport = Join-Path $PG5ReportDirectory 'PG5-runtime-20261215-210922-609-f030e682.json'
}
$PG5DataReport = [System.IO.Path]::GetFullPath($PG5DataReport)
$PG5RuntimeReport = [System.IO.Path]::GetFullPath($PG5RuntimeReport)
foreach ($Report in @($PG5DataReport, $PG5RuntimeReport)) {
    if (-not (Test-Path -LiteralPath $Report -PathType Leaf)) { throw "Required successful PG-5 report not found: $Report" }
}

if ($Apply) {
    $DryRunReport = [System.IO.Path]::GetFullPath($DryRunReport)
    if (-not (Test-Path -LiteralPath $DryRunReport -PathType Leaf)) { throw 'The supplied PG-6 dry-run report does not exist.' }
    $DryRunPayload = Get-Content -LiteralPath $DryRunReport -Raw | ConvertFrom-Json
    if ($DryRunPayload.phase -ne 'PG-6.1-6.6' -or $DryRunPayload.mode -ne 'dry_run' -or
        $DryRunPayload.status -notin @('ready_for_apply', 'ready_for_apply_with_scope_exclusions') -or
        [bool]$DryRunPayload.metadata_only -ne [bool]$MetadataOnly -or $DryRunPayload.writes_performed -ne $false -or
        $DryRunPayload.sqlite_source_modified -ne $false -or $DryRunPayload.cutover_authorized -ne $false -or
        $DryRunPayload.target.database -ne $PostgreSQLDatabase -or
        $DryRunPayload.source.file_name -ne [System.IO.Path]::GetFileName($SQLitePath)) {
        throw 'The supplied PG-6 dry-run report does not match this source/target or is not ready_for_apply.'
    }
    $DryRunAge = [DateTime]::UtcNow - ([DateTimeOffset]::Parse([string]$DryRunPayload.generated_at).UtcDateTime)
    if ($DryRunAge.TotalMinutes -lt -5 -or $DryRunAge.TotalHours -gt 24) {
        throw 'The PG-6 dry-run report is older than 24 hours or has a future timestamp. Re-run dry-run.'
    }
}
if ($VerifyOnly) {
    $StateMigrationReport = [System.IO.Path]::GetFullPath($StateMigrationReport)
    if (-not (Test-Path -LiteralPath $StateMigrationReport -PathType Leaf)) {
        throw 'The original PG-6 successful apply report was not found.'
    }
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$ProvisioningModule = Import-Module -Name $ProvisioningManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
$CredentialModule = Import-Module -Name $CredentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
Set-XacionaPrivateDirectoryAcl -LiteralPath $ReportDirectory

if ($Apply) {
    New-Item -ItemType Directory -Path $TargetStorageRoot -Force | Out-Null
    New-Item -ItemType Directory -Path $TargetFilesDirectory -Force | Out-Null
    New-Item -ItemType Directory -Path $TargetTempDirectory -Force | Out-Null
    Set-XacionaPrivateDirectoryAcl -LiteralPath $TargetStorageRoot
    Set-XacionaPrivateDirectoryAcl -LiteralPath $TargetFilesDirectory
    Set-XacionaPrivateDirectoryAcl -LiteralPath $TargetTempDirectory
    foreach ($Destination in @($TargetStorageRoot, $TargetFilesDirectory, $TargetTempDirectory)) {
        Assert-PG6PrivateDirectoryAcl -LiteralPath $Destination
    }
}
elseif ($VerifyOnly) {
    foreach ($Destination in @($TargetStorageRoot, $TargetFilesDirectory, $TargetTempDirectory)) {
        if (-not (Test-Path -LiteralPath $Destination -PathType Container)) {
            throw "PG-6 destination storage is missing during VerifyOnly: $Destination"
        }
        Assert-PG6PrivateDirectoryAcl -LiteralPath $Destination
    }
}

$PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
if (Test-Path -LiteralPath $PgIsReady -PathType Leaf) {
    & $PgIsReady -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }
}

$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$Nonce = [guid]::NewGuid().ToString('N').Substring(0, 8)
$ModeLabel = if ($Apply) { 'apply' } elseif ($VerifyOnly) { 'verify' } else { 'dry-run' }
if ([string]::IsNullOrWhiteSpace($ReportPath)) { $ReportPath = Join-Path $ReportDirectory "PG6-files-polls-$ModeLabel-$Timestamp-$Nonce.json" }
else { $ReportPath = [System.IO.Path]::GetFullPath($ReportPath) }
if ([string]::IsNullOrWhiteSpace($RuntimeReportPath)) { $RuntimeReportPath = Join-Path $ReportDirectory "PG6-runtime-$Timestamp-$Nonce.json" }
else { $RuntimeReportPath = [System.IO.Path]::GetFullPath($RuntimeReportPath) }
$AcceptanceMarkdownPath = Join-Path $ReportDirectory "PG6-ACCEPTANCE-$Timestamp-$Nonce.md"

$EnvironmentNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME',
    'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT', 'XACIONA_MIGRATOR_DB_PASSWORD',
    'XACIONA_DISABLE_BACKGROUND_MAINTENANCE', 'XACIONACHAT_DATA'
)
$PreviousEnvironment = @{}
foreach ($Name in $EnvironmentNames) { $PreviousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$MigratorCredential = $null
$AppCredential = $null
$MigrationExitCode = 1
$RuntimeExitCode = 1
$ReportPayload = $null

try {
    $MigratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    if ([string]::IsNullOrWhiteSpace([string]$MigratorCredential.PlainText)) { throw 'Protected xaciona_migrator credential is empty.' }
    if ($Apply -or $VerifyOnly) {
        $AppCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
        if ([string]::IsNullOrWhiteSpace([string]$AppCredential.PlainText)) { throw 'Protected xaciona_app credential is empty.' }
    }

    $CommonValues = @{
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = $PostgreSQLDatabase
        'XACIONA_DB_POOL_MIN' = '0'
        'XACIONA_DB_POOL_MAX' = '1'
        'XACIONA_DB_POOL_TIMEOUT' = '5'
        'XACIONACHAT_DATA' = $TargetStorageRoot
    }
    foreach ($Entry in $CommonValues.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process')
    }
    [Environment]::SetEnvironmentVariable('XACIONA_DB_USER', 'xaciona_migrator', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD', [string]$MigratorCredential.PlainText, 'Process')

    $MigrationArguments = @(
        $MigrationCli,
        '--sqlite-path', $SQLitePath,
        '--source-files-dir', $SourceFilesDirectory,
        '--source-temp-dir', $SourceTempDirectory,
        '--target-files-dir', $TargetFilesDirectory,
        '--target-temp-dir', $TargetTempDirectory,
        '--pg5-data-report', $PG5DataReport,
        '--pg5-runtime-report', $PG5RuntimeReport,
        '--report', $ReportPath
    )
    if ($MetadataOnly) { $MigrationArguments += '--metadata-only' }
    if ($Apply) { $MigrationArguments += '--apply' }
    elseif ($VerifyOnly) { $MigrationArguments += @('--verify-only', '--state-migration-report', $StateMigrationReport) }

    Write-Host 'XACIONA PG-6 files/uploads/approvals/polls migration' -ForegroundColor Cyan
    Write-Host "Project:      $ProjectRoot"
    Write-Host "Database:     $PostgreSQLDatabase"
    Write-Host "Mode:         $ModeLabel"
    Write-Host "Metadata-only file payload mode: $([bool]$MetadataOnly)"
    Write-Host "SQLite:       read-only source at $SQLitePath"
    Write-Host "Blob source:  $SourceDataDirectory"
    Write-Host "Blob target:  $TargetStorageRoot"
    Write-Host 'Redis:        not used for durable migration.'
    Write-Host 'Cutover:      not authorized; production remains on SQLite.'

    Push-Location $ProjectRoot
    try {
        & $PythonPath @MigrationArguments
        $MigrationExitCode = $LASTEXITCODE
    }
    finally { Pop-Location }
    if ($MigrationExitCode -ne 0) {
        throw "PG-6.1-6.6 returned exit code $MigrationExitCode. Inspect the sanitized report: $ReportPath"
    }
    if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) { throw 'The PG-6 data migration report was not created.' }
    $ReportPayload = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    if ($ReportPayload.phase -ne 'PG-6.1-6.6' -or $ReportPayload.target.database -ne $PostgreSQLDatabase -or
        $ReportPayload.sqlite_source_modified -ne $false -or $ReportPayload.cutover_authorized -ne $false -or
        $ReportPayload.production_cutover_authorized -ne $false -or $ReportPayload.redis.used -ne $false) {
        throw 'The PG-6 report failed phase, target, SQLite-preservation, Redis, or no-cutover invariants.'
    }

    if (-not $Apply -and -not $VerifyOnly) {
        $ExpectedDryRunStatus = if ($MetadataOnly) { 'ready_for_apply_with_scope_exclusions' } else { 'ready_for_apply' }
        if ($ReportPayload.mode -ne 'dry_run' -or $ReportPayload.status -ne $ExpectedDryRunStatus -or
            [bool]$ReportPayload.metadata_only -ne [bool]$MetadataOnly -or
            $ReportPayload.writes_performed -ne $false -or $ReportPayload.data_transaction_committed -ne $false -or
            $ReportPayload.external_storage_writes_attempted -ne $false) {
            throw 'PG-6.1 dry-run did not return ready_for_apply with zero data/storage writes.'
        }
        Write-Host "PG-6.1 preflight: READY FOR APPLY" -ForegroundColor Green
        Write-Host "Dry-run report: $ReportPath" -ForegroundColor Green
        Write-Host 'No target metadata rows or blob objects were written.' -ForegroundColor Yellow
        Write-Host 'Review source inventory, orphan counts, capacity reserve, PG-5 references, and any explicit file-payload scope exclusion before Apply.' -ForegroundColor Yellow
        return
    }

    $ExpectedCompletedStatus = if ($MetadataOnly) { 'passed_with_scope_exclusions' } else { 'passed' }
    if ($Apply) {
        if ($ReportPayload.mode -ne 'apply' -or $ReportPayload.status -ne $ExpectedCompletedStatus -or
            [bool]$ReportPayload.metadata_only -ne [bool]$MetadataOnly -or
            $ReportPayload.writes_performed -ne $true -or $ReportPayload.data_transaction_committed -ne $true) {
            throw 'PG-6 Apply did not produce a successful committed migration report.'
        }
    }
    else {
        if ($ReportPayload.mode -ne 'verify_only' -or $ReportPayload.status -ne $ExpectedCompletedStatus -or
            [bool]$ReportPayload.metadata_only -ne [bool]$MetadataOnly -or
            $ReportPayload.writes_performed -ne $false -or $ReportPayload.data_transaction_committed -ne $false) {
            throw 'PG-6 VerifyOnly did not independently reconcile the original apply report.'
        }
    }

    [Environment]::SetEnvironmentVariable('XACIONA_DB_USER', 'xaciona_app', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD', [string]$AppCredential.PlainText, 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_MIGRATOR_DB_PASSWORD', [string]$MigratorCredential.PlainText, 'Process')
    # PG-6.7 approval preflight invokes the persistent rate limiter while its
    # outer request transaction is open. That nested operation needs a second
    # app-role connection; keep the migration CLI pool at one, but give the
    # isolated HTTP runtime harness a bounded two-connection pool.
    [Environment]::SetEnvironmentVariable('XACIONA_DB_POOL_MIN', '0', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_POOL_MAX', '2', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DB_POOL_TIMEOUT', '5', 'Process')
    [Environment]::SetEnvironmentVariable('XACIONA_DISABLE_BACKGROUND_MAINTENANCE', '1', 'Process')

    Push-Location $ProjectRoot
    try {
        & $PythonPath $RuntimeCli --report $RuntimeReportPath
        $RuntimeExitCode = $LASTEXITCODE
    }
    finally { Pop-Location }
    if ($RuntimeExitCode -ne 0) {
        if ($Apply) {
            throw "PG-6.7 runtime acceptance failed after data/blob migration may have committed. Do NOT rerun -Apply. Fix the issue, then rerun -VerifyOnly -StateMigrationReport '$ReportPath'. Data apply report: $ReportPath"
        }
        throw "PG-6.7 runtime acceptance failed during VerifyOnly. Data remains committed; fix the issue and rerun -VerifyOnly with the original apply report."
    }
    if (-not (Test-Path -LiteralPath $RuntimeReportPath -PathType Leaf)) { throw 'The PG-6.7 runtime report was not created.' }
    $RuntimePayload = Get-Content -LiteralPath $RuntimeReportPath -Raw | ConvertFrom-Json
    if ($RuntimePayload.phase -ne 'PG-6.7' -or $RuntimePayload.status -ne 'passed' -or
        $RuntimePayload.production_cutover_authorized -ne $false -or
        $RuntimePayload.fixtures.temporary_sessions_remaining -ne 0 -or
        $RuntimePayload.fixtures.temporary_upload_blob_removed -ne $true -or
        $RuntimePayload.fixtures.temporary_file_blob_removed -ne $true) {
        throw 'PG-6.7 runtime acceptance report failed workflow or disposable-fixture cleanup invariants.'
    }

    $AcceptanceLines = @(
        '# XACIONA PG-6 Acceptance', '',
        "Generated: $([DateTime]::UtcNow.ToString('o'))", '',
        "Database: $PostgreSQLDatabase", "Mode: $ModeLabel", '',
        $(if ($MetadataOnly) { 'PG-6.1, PG-6.2, PG-6.4, PG-6.5, PG-6.6: PASSED; PG-6.3 legacy file-payload transfer: WAIVED BY OPERATOR' } else { 'PG-6.1 through PG-6.6: PASSED' }),
        'PG-6.7 real HTTP runtime acceptance: PASSED',
        $(if ($MetadataOnly) { 'Legacy file blob payloads intentionally not transferred; associated metadata and message references preserved.' } else { 'All file and upload blob payloads integrity-verified.' }),
        'SQLite source modified: false', 'Production cutover authorized: false',
        'Redis used for durable migration: false', '',
        "Data report: $ReportPath", "Runtime report: $RuntimeReportPath", ''
    )
    Set-Content -LiteralPath $AcceptanceMarkdownPath -Value $AcceptanceLines -Encoding UTF8
    if ($MetadataOnly) {
        Write-Host 'PG-6 OVERALL: PASSED WITH EXPLICIT LEGACY BLOB SCOPE EXCLUSION' -ForegroundColor Yellow
    } else {
        Write-Host 'PG-6 OVERALL: PASSED' -ForegroundColor Green
    }
    Write-Host "Data report:    $ReportPath" -ForegroundColor Green
    Write-Host "Runtime report: $RuntimeReportPath" -ForegroundColor Green
    Write-Host "Acceptance:     $AcceptanceMarkdownPath" -ForegroundColor Green
    Write-Host 'SQLite remains the production source. Production cutover remains unauthorized.' -ForegroundColor Yellow
}
finally {
    foreach ($Name in $EnvironmentNames) {
        [Environment]::SetEnvironmentVariable($Name, $PreviousEnvironment[$Name], 'Process')
    }
    $MigratorCredential = $null
    $AppCredential = $null
    $PreviousEnvironment.Clear()
}
