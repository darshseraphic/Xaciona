[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$SourceDataDirectory,
    [string]$StagingDataDirectory,
    [string]$PG71Report,
    [string]$PG72MarkerApplyReport,
    [string]$PG72KeyApplyReport,
    [string]$PG72KeyVerifyReport,
    [string]$DryRunReport,
    [string]$StateMigrationReport,
    [string]$ReportPath,
    [switch]$Apply,
    [switch]$VerifyOnly
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Apply -and $VerifyOnly) { throw 'Choose only -Apply or -VerifyOnly.' }
if ($Apply -and [string]::IsNullOrWhiteSpace($DryRunReport)) { throw '-Apply requires -DryRunReport from a successful PG-7.3 dry-run.' }
if ($VerifyOnly -and [string]::IsNullOrWhiteSpace($StateMigrationReport)) { throw '-VerifyOnly requires -StateMigrationReport from the original PG-7.3 Apply.' }
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'PG-7.3 requires Windows and CurrentUser DPAPI credentials.' }

$ProjectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$Cli = Join-Path $ProjectRoot 'scripts\database\pg7_rate_limit.py'
$CredentialManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$ProvisioningManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psd1'
foreach ($Required in @($Python, $Cli, $CredentialManifest, $ProvisioningManifest)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) { throw "Required PG-7.3 file missing: $Required" }
}

if ([string]::IsNullOrWhiteSpace($SourceDataDirectory)) { $SourceDataDirectory = Join-Path $ProjectRoot 'data' }
$SourceDataDirectory = [System.IO.Path]::GetFullPath($SourceDataDirectory)
if ([string]::IsNullOrWhiteSpace($SQLitePath)) { $SQLitePath = Join-Path $SourceDataDirectory 'officechat.db' }
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if ([string]::IsNullOrWhiteSpace($StagingDataDirectory)) {
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [System.IO.Path]::GetFullPath($StagingDataDirectory)
$LocalRoot = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'XACIONA'))
if (-not $StagingDataDirectory.StartsWith($LocalRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The PostgreSQL staging data directory must be a child of %LOCALAPPDATA%\XACIONA.'
}
foreach ($Path in @($SourceDataDirectory, $SQLitePath, $StagingDataDirectory)) {
    if (-not (Test-Path -LiteralPath $Path)) { throw "Required PG-7.3 path missing: $Path" }
}
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) { throw 'SQLite source must be a regular file.' }

# Validate every existing path component. The Python engine also rejects a
# reparse point at the final file; this host-side check covers parent folders.
function Assert-PG73NoReparsePathChain([string]$Path) {
    $FullPath = [System.IO.Path]::GetFullPath($Path)
    $Cursor = [System.IO.Path]::GetPathRoot($FullPath)
    $Remainder = $FullPath.Substring($Cursor.Length)
    $Parts = $Remainder.Split([char[]]@('\','/'), [StringSplitOptions]::RemoveEmptyEntries)
    foreach ($Part in $Parts) {
        $Cursor = Join-Path $Cursor $Part
        if (Test-Path -LiteralPath $Cursor) {
            $Node = Get-Item -LiteralPath $Cursor -Force -ErrorAction Stop
            if (($Node.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "PG-7.3 path contains a reparse point: $Cursor"
            }
        }
    }
}
foreach ($Path in @($SourceDataDirectory, $SQLitePath, $StagingDataDirectory)) {
    Assert-PG73NoReparsePathChain $Path
}

# Validate every staging key and the PG-7.5 pending guard before invoking Python.
$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$AllowedSids = @($CurrentSid, 'S-1-5-18')
function Assert-PG73PrivatePath([string]$Path, [bool]$IsDirectory) {
    $Item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { throw "PG-7.3 staging path is a reparse point: $Path" }
    if ($IsDirectory -and -not $Item.PSIsContainer) { throw "PG-7.3 staging path is not a directory: $Path" }
    if (-not $IsDirectory -and $Item.PSIsContainer) { throw "PG-7.3 protected file path is a directory: $Path" }
    $Acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    if ($IsDirectory -and -not $Acl.AreAccessRulesProtected) { throw "PG-7.3 staging directory inherits permissions: $Path" }
    $OwnerSid = [System.Security.Principal.NTAccount]::new([string]$Acl.Owner).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($OwnerSid -notin @($CurrentSid, 'S-1-5-18', 'S-1-5-32-544')) { throw "PG-7.3 staging path has an untrusted owner: $Path" }
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($Rule in $Rules) {
        if ($Rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { throw "Unexpected deny ACE on PG-7.3 staging path: $Path" }
        if ($Rule.IdentityReference.Value -notin $AllowedSids) { throw "Unexpected principal on PG-7.3 staging path: $Path" }
        $Full = [int][System.Security.AccessControl.FileSystemRights]::FullControl
        if (([int]$Rule.FileSystemRights -band $Full) -ne $Full) { throw "Insufficient FullControl permission on PG-7.3 staging path: $Path" }
    }
    foreach ($Sid in $AllowedSids) {
        if (-not ($Rules | Where-Object { $_.IdentityReference.Value -eq $Sid -and $_.AccessControlType -eq 'Allow' })) {
            throw "Required principal missing from PG-7.3 staging ACL: $Path"
        }
    }
}
Assert-PG73PrivatePath $StagingDataDirectory $true
foreach ($Name in @('files', 'uploads_tmp')) { Assert-PG73PrivatePath (Join-Path $StagingDataDirectory $Name) $true }
foreach ($Name in @('audit.key', 'rate_limit.key', 'totp.key', '.xaciona-pg7-staging', '.xaciona-pg7-audit-chain-import-pending')) {
    Assert-PG73PrivatePath (Join-Path $StagingDataDirectory $Name) $false
}
if (Test-Path -LiteralPath (Join-Path $StagingDataDirectory '.xaciona-pg7-audit-chain-ready')) {
    throw 'PG-7.5 ready marker exists unexpectedly; PG-7.3 must run before audit-chain completion.'
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path $ReportDirectory -PathType Container)) { throw 'PG-7 reports directory missing; run PG-7.1 first.' }
function Resolve-LatestReport([string]$Provided, [string]$Pattern, [string]$Label) {
    if (-not [string]::IsNullOrWhiteSpace($Provided)) {
        if (-not (Test-Path -LiteralPath $Provided -PathType Leaf)) { throw "$Label report not found: $Provided" }
        return [System.IO.Path]::GetFullPath($Provided)
    }
    $Latest = Get-ChildItem -LiteralPath $ReportDirectory -Filter $Pattern -File |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $Latest) { throw "$Label report not found in $ReportDirectory." }
    return $Latest.FullName
}
$PG71Report = Resolve-LatestReport $PG71Report 'PG71-security-preflight-*.json' 'PG-7.1'
$PG72MarkerApplyReport = Resolve-LatestReport $PG72MarkerApplyReport 'PG72-key-continuity-apply-*.json' 'PG-7.2 marker Apply'
$PG72KeyApplyReport = Resolve-LatestReport $PG72KeyApplyReport 'PG72-key-provision-apply-*.json' 'PG-7.2 key Apply'
$PG72KeyVerifyReport = Resolve-LatestReport $PG72KeyVerifyReport 'PG72-key-provision-verify-only-*.json' 'PG-7.2 key VerifyOnly'

if ($Apply) {
    if (-not (Test-Path -LiteralPath $DryRunReport -PathType Leaf)) { throw 'PG-7.3 dry-run report not found.' }
    $DryPayload = Get-Content -LiteralPath $DryRunReport -Raw | ConvertFrom-Json
    if ($DryPayload.phase -ne 'PG-7.3' -or $DryPayload.mode -ne 'dry_run' -or $DryPayload.status -ne 'ready_for_apply' -or
        $DryPayload.target.database -ne $PostgreSQLDatabase -or $DryPayload.writes_performed -ne $false -or
        $DryPayload.sqlite_source_modified -ne $false -or $DryPayload.production_cutover_authorized -ne $false) {
        throw 'The PG-7.3 dry-run report is not accepted for this target.'
    }
}
if ($VerifyOnly) {
    $ApplyPayload = Get-Content -LiteralPath $StateMigrationReport -Raw | ConvertFrom-Json
    if ($ApplyPayload.phase -ne 'PG-7.3' -or $ApplyPayload.mode -ne 'apply' -or $ApplyPayload.status -ne 'passed' -or
        $ApplyPayload.target.database -ne $PostgreSQLDatabase -or $ApplyPayload.data_transaction_committed -ne $true -or
        $ApplyPayload.sqlite_source_modified -ne $false -or $ApplyPayload.production_cutover_authorized -ne $false) {
        throw 'The original PG-7.3 Apply report is not accepted for VerifyOnly.'
    }
}

$CredentialModule = Import-Module -Name $CredentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
$Credential = $null
$Password = $null
$EnvNames = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT','XACIONACHAT_DATA')
$Previous = @{}
foreach ($Name in $EnvNames) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Mode = if ($Apply) { 'apply' } elseif ($VerifyOnly) { 'verify_only' } else { 'dry_run' }
$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$Nonce = [guid]::NewGuid().ToString('N').Substring(0,8)
if ([string]::IsNullOrWhiteSpace($ReportPath)) { $ReportPath = Join-Path $ReportDirectory "PG73-rate-limit-$Mode-$Timestamp-$Nonce.json" }
else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }

try {
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $Password = $Credential.PlainText
    if ([string]::IsNullOrWhiteSpace($Password)) { throw 'Protected migrator credential could not be decrypted.' }
    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432';
        XACIONA_DB_NAME=$PostgreSQLDatabase; XACIONA_DB_USER='xaciona_migrator'; XACIONA_DB_PASSWORD=$Password;
        XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='1'; XACIONA_DB_POOL_TIMEOUT='15';
        XACIONACHAT_DATA=$StagingDataDirectory
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }

    $PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
    if (Test-Path $PgIsReady) {
        & $PgIsReady -h 127.0.0.1 -p 5432
        if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' }
    }
    Write-Host 'XACIONA PG-7.3 rate-limit state and security telemetry migration' -ForegroundColor Cyan
    Write-Host "Project:        $ProjectRoot"
    Write-Host "Database:       $PostgreSQLDatabase"
    Write-Host "Mode:           $Mode"
    Write-Host "SQLite:         read-only source at $SQLitePath"
    Write-Host "Staging keys:   verified in place; no key writes"
    Write-Host 'Audit chain:    untouched; PostgreSQL startup remains blocked until PG-7.5'
    Write-Host 'Redis:          not used for durable migration'
    Write-Host 'Runtime grants: PG-7.6 deferred; no privileges changed'
    Write-Host 'Cutover:        not authorized'

    $Args = @(
        $Cli, '--sqlite-path', $SQLitePath,
        '--source-data-directory', $SourceDataDirectory,
        '--staging-data-directory', $StagingDataDirectory,
        '--target-database', $PostgreSQLDatabase,
        '--pg71-report', $PG71Report,
        '--pg72-marker-apply-report', $PG72MarkerApplyReport,
        '--pg72-key-apply-report', $PG72KeyApplyReport,
        '--pg72-key-verify-report', $PG72KeyVerifyReport,
        '--mode', $Mode,
        '--report', $ReportPath
    )
    if ($Apply) { $Args += @('--dry-run-report', [IO.Path]::GetFullPath($DryRunReport)) }
    if ($VerifyOnly) { $Args += @('--state-migration-report', [IO.Path]::GetFullPath($StateMigrationReport)) }
    Push-Location $ProjectRoot
    try { & $Python @Args; $ExitCode = $LASTEXITCODE } finally { Pop-Location }
    if ($ExitCode -ne 0) { throw "PG-7.3 $Mode returned exit code $ExitCode. Review the sanitized report: $ReportPath" }
    Write-Host "PG-7.3 status: $((Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json).status)" -ForegroundColor Green
    Write-Host "PG-7.3 report: $ReportPath" -ForegroundColor Green
}
finally {
    foreach ($Name in $EnvNames) { [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], 'Process') }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
    if ($Credential) { $Credential.PlainText = $null }
    $Password = $null
}
