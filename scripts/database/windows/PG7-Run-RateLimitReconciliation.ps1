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
    [string]$PriorVerifyReport,
    [string]$DryRunReport,
    [string]$ReportPath,
    [switch]$Apply
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($Apply -and [string]::IsNullOrWhiteSpace($DryRunReport)) {
    throw '-Apply requires -DryRunReport from a successful PG-7.3 reconciliation dry-run.'
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-7.3 reconciliation requires Windows and the existing CurrentUser DPAPI credential store.'
}

$ProjectRoot = [IO.Path]::GetFullPath((Get-Location).Path)
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$Cli = Join-Path $ProjectRoot 'scripts\database\pg7_rate_limit_reconcile.py'
$CredentialManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($Required in @($Python, $Cli, $CredentialManifest)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) { throw "Required reconciliation file missing: $Required" }
}

if ([string]::IsNullOrWhiteSpace($SourceDataDirectory)) { $SourceDataDirectory = Join-Path $ProjectRoot 'data' }
$SourceDataDirectory = [IO.Path]::GetFullPath($SourceDataDirectory)
if ([string]::IsNullOrWhiteSpace($SQLitePath)) { $SQLitePath = Join-Path $SourceDataDirectory 'officechat.db' }
$SQLitePath = [IO.Path]::GetFullPath($SQLitePath)
if ([string]::IsNullOrWhiteSpace($StagingDataDirectory)) {
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [IO.Path]::GetFullPath($StagingDataDirectory)
$LocalRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'XACIONA'))
if (-not $StagingDataDirectory.StartsWith($LocalRoot.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The PostgreSQL staging data directory must be under %LOCALAPPDATA%\XACIONA.'
}
foreach ($Path in @($SourceDataDirectory, $SQLitePath, $StagingDataDirectory)) {
    if (-not (Test-Path -LiteralPath $Path)) { throw "Required PG-7.3 path missing: $Path" }
}
if (-not (Test-Path -LiteralPath $SQLitePath -PathType Leaf)) { throw 'SQLite source officechat.db is missing.' }

function Assert-NoReparsePathChain([string]$Path) {
    $FullPath = [IO.Path]::GetFullPath($Path)
    $Cursor = [IO.Path]::GetPathRoot($FullPath)
    $Remainder = $FullPath.Substring($Cursor.Length)
    $Parts = $Remainder.Split([char[]]@('\','/'), [StringSplitOptions]::RemoveEmptyEntries)
    foreach ($Part in $Parts) {
        $Cursor = Join-Path $Cursor $Part
        if (Test-Path -LiteralPath $Cursor) {
            $Node = Get-Item -LiteralPath $Cursor -Force -ErrorAction Stop
            if (($Node.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "PG-7.3 reconciliation path contains a reparse point: $Cursor"
            }
        }
    }
}
foreach ($Path in @($SourceDataDirectory, $SQLitePath, $StagingDataDirectory)) {
    Assert-NoReparsePathChain $Path
}

$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$AllowedSids = @($CurrentSid, 'S-1-5-18')
function Assert-PrivateStagingPath([string]$Path, [bool]$IsDirectory) {
    $Item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Staging path is a reparse point: $Path" }
    if ($IsDirectory -and -not $Item.PSIsContainer) { throw "Staging path is not a directory: $Path" }
    if (-not $IsDirectory -and $Item.PSIsContainer) { throw "Protected staging file path is a directory: $Path" }
    $Acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    if ($IsDirectory -and -not $Acl.AreAccessRulesProtected) { throw "Staging directory inherits permissions: $Path" }
    $OwnerSid = [System.Security.Principal.NTAccount]::new([string]$Acl.Owner).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($OwnerSid -notin @($CurrentSid, 'S-1-5-18', 'S-1-5-32-544')) { throw "Staging path has an untrusted owner: $Path" }
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($Rule in $Rules) {
        if ($Rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { throw "Unexpected deny ACE on staging path: $Path" }
        if ($Rule.IdentityReference.Value -notin $AllowedSids) { throw "Unexpected principal on staging path: $Path" }
        $Full = [int][System.Security.AccessControl.FileSystemRights]::FullControl
        if (([int]$Rule.FileSystemRights -band $Full) -ne $Full) { throw "Insufficient FullControl ACL on staging path: $Path" }
    }
    foreach ($Sid in $AllowedSids) {
        if (-not ($Rules | Where-Object { $_.IdentityReference.Value -eq $Sid -and $_.AccessControlType -eq 'Allow' })) {
            throw "Required principal missing from staging ACL: $Path"
        }
    }
}
Assert-PrivateStagingPath $StagingDataDirectory $true
foreach ($Name in @('files', 'uploads_tmp')) { Assert-PrivateStagingPath (Join-Path $StagingDataDirectory $Name) $true }
foreach ($Name in @('audit.key', 'rate_limit.key', 'totp.key', '.xaciona-pg7-staging', '.xaciona-pg7-audit-chain-import-pending')) {
    Assert-PrivateStagingPath (Join-Path $StagingDataDirectory $Name) $false
}
if (Test-Path -LiteralPath (Join-Path $StagingDataDirectory '.xaciona-pg7-audit-chain-ready')) {
    throw 'PG-7.5 ready marker exists unexpectedly; PG-7.3 reconciliation must run before audit-chain completion.'
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path -LiteralPath $ReportDirectory -PathType Container)) { throw 'PG-7 reports directory is missing.' }
function Resolve-PG7Report([string]$Provided, [string]$Pattern, [string]$Label) {
    if (-not [string]::IsNullOrWhiteSpace($Provided)) {
        if (-not (Test-Path -LiteralPath $Provided -PathType Leaf)) { throw "$Label report not found: $Provided" }
        return [IO.Path]::GetFullPath($Provided)
    }
    $Found = Get-ChildItem -LiteralPath $ReportDirectory -Filter $Pattern -File |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $Found) { throw "$Label report not found in $ReportDirectory." }
    return $Found.FullName
}
$PG71Report = Resolve-PG7Report $PG71Report 'PG71-security-preflight-*.json' 'Refreshed PG-7.1'
$PG72MarkerApplyReport = Resolve-PG7Report $PG72MarkerApplyReport 'PG72-key-continuity-apply-*.json' 'PG-7.2 marker Apply'
$PG72KeyApplyReport = Resolve-PG7Report $PG72KeyApplyReport 'PG72-key-provision-apply-*.json' 'PG-7.2 key Apply'
$PG72KeyVerifyReport = Resolve-PG7Report $PG72KeyVerifyReport 'PG72-key-provision-verify-only-*.json' 'PG-7.2 key VerifyOnly'
$PriorVerifyReport = Resolve-PG7Report $PriorVerifyReport 'PG73-rate-limit-verify_only-*.json' 'Previously accepted PG-7.3 VerifyOnly'

if ($Apply) {
    if (-not (Test-Path -LiteralPath $DryRunReport -PathType Leaf)) { throw 'Reconciliation dry-run report not found.' }
    $Dry = Get-Content -LiteralPath $DryRunReport -Raw | ConvertFrom-Json
    if ($Dry.phase -ne 'PG-7.3' -or $Dry.mode -ne 'reconcile_dry_run' -or $Dry.status -ne 'ready_for_apply' -or
        $Dry.target.database -ne $PostgreSQLDatabase -or $Dry.writes_performed -ne $false -or
        $Dry.sqlite_source_modified -ne $false -or $Dry.postgresql_data_modified -ne $false -or
        $Dry.production_cutover_authorized -ne $false) {
        throw 'The PG-7.3 reconciliation dry-run report is not accepted for this target.'
    }
}

$Credential = $null
$Password = $null
$EnvironmentNames = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT','XACIONACHAT_DATA')
$PreviousEnvironment = @{}
foreach ($Name in $EnvironmentNames) { $PreviousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Mode = if ($Apply) { 'apply' } else { 'dry_run' }
$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$Nonce = [guid]::NewGuid().ToString('N').Substring(0,8)
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $ReportPath = Join-Path $ReportDirectory "PG73-rate-limit-reconcile-$Mode-$Timestamp-$Nonce.json"
} else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }

try {
    Import-Module -Name $CredentialManifest -Force -DisableNameChecking -ErrorAction Stop
    $Credential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $Password = $Credential.PlainText
    if ([string]::IsNullOrWhiteSpace($Password)) { throw 'Protected migrator credential could not be decrypted.' }
    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432'
        XACIONA_DB_NAME=$PostgreSQLDatabase; XACIONA_DB_USER='xaciona_migrator'; XACIONA_DB_PASSWORD=$Password
        XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='1'; XACIONA_DB_POOL_TIMEOUT='15'
        XACIONACHAT_DATA=$StagingDataDirectory
    }
    foreach ($Entry in $Values.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process')
    }

    $PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
    if (Test-Path -LiteralPath $PgIsReady -PathType Leaf) {
        & $PgIsReady -h 127.0.0.1 -p 5432
        if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' }
    }

    $Arguments = @(
        $Cli, '--sqlite-path', $SQLitePath,
        '--source-data-directory', $SourceDataDirectory,
        '--staging-data-directory', $StagingDataDirectory,
        '--target-database', $PostgreSQLDatabase,
        '--pg71-report', $PG71Report,
        '--pg72-marker-apply-report', $PG72MarkerApplyReport,
        '--pg72-key-apply-report', $PG72KeyApplyReport,
        '--pg72-key-verify-report', $PG72KeyVerifyReport,
        '--prior-verify-report', $PriorVerifyReport,
        '--mode', $Mode, '--report', $ReportPath
    )
    if ($Apply) { $Arguments += @('--dry-run-report', [IO.Path]::GetFullPath($DryRunReport)) }

    Write-Host 'XACIONA PG-7.3 expired rate-limit target reconciliation' -ForegroundColor Cyan
    Write-Host "Database: $PostgreSQLDatabase"
    Write-Host "Mode:     $Mode"
    Write-Host 'Scope:    remove only target-only buckets proved expired by current SQLite cleanup marker'
    Write-Host 'Other:    no inserts, no telemetry edits, no key changes, no audit changes, no cutover'
    Push-Location $ProjectRoot
    try { & $Python @Arguments; $ExitCode = $LASTEXITCODE } finally { Pop-Location }
    if ($ExitCode -ne 0) { throw "PG-7.3 reconciliation $Mode failed. Review $ReportPath" }
    $Result = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    Write-Host "PG-7.3 reconciliation status: $($Result.status)" -ForegroundColor Green
    Write-Host "Report: $ReportPath" -ForegroundColor Green
} finally {
    foreach ($Name in $EnvironmentNames) {
        [Environment]::SetEnvironmentVariable($Name, $PreviousEnvironment[$Name], 'Process')
    }
    if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
    if ($Credential) { $Credential.PlainText = $null }
    $Password = $null
}
