[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$SQLitePath,
    [string]$SourceDataDirectory,
    [string]$StagingDataDirectory,
    [string]$PG71Report,
    [string]$PG72ApplyReport,
    [string]$DryRunReport,
    [string]$StateMigrationReport,
    [string]$ReportPath,
    [switch]$Apply,
    [switch]$VerifyOnly,
    [switch]$QuarantineStaleRateLimitKey
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Apply -and $VerifyOnly) { throw 'Choose only -Apply or -VerifyOnly.' }
if ($VerifyOnly -and $QuarantineStaleRateLimitKey) { throw '-QuarantineStaleRateLimitKey is valid only for dry-run and Apply.' }
if ($Apply -and [string]::IsNullOrWhiteSpace($DryRunReport)) { throw '-Apply requires -DryRunReport from a successful PG-7.2 staging-key dry-run.' }
if ($VerifyOnly -and [string]::IsNullOrWhiteSpace($StateMigrationReport)) { throw '-VerifyOnly requires the original PG-7.2 staging-key Apply report.' }
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'PG-7.2 key provisioning requires Windows and CurrentUser DPAPI credentials.' }

$ProjectRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$Cli = Join-Path $ProjectRoot 'scripts\database\pg7_key_provision.py'
$Helper = Join-Path $ProjectRoot 'app\pg7_startup_guard.py'
$Lifecycle = Join-Path $ProjectRoot 'app\lifecycle.py'
$CredentialManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$ProvisioningManifest = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psd1'
foreach ($Required in @($Python, $Cli, $Helper, $Lifecycle, $CredentialManifest, $ProvisioningManifest)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) { throw "Required PG-7.2 provisioning file missing: $Required" }
}
if (-not ([System.IO.File]::ReadAllText($Lifecycle).Contains('assert_pg7_audit_chain_ready(core)'))) {
    throw 'Install the PG-7 startup guard first with PG7-Install-StartupGuard.ps1.'
}

if ([string]::IsNullOrWhiteSpace($SourceDataDirectory)) { $SourceDataDirectory = Join-Path $ProjectRoot 'data' }
$SourceDataDirectory = [System.IO.Path]::GetFullPath($SourceDataDirectory)
if ([string]::IsNullOrWhiteSpace($SQLitePath)) { $SQLitePath = Join-Path $SourceDataDirectory 'officechat.db' }
$SQLitePath = [System.IO.Path]::GetFullPath($SQLitePath)
if ([string]::IsNullOrWhiteSpace($StagingDataDirectory)) {
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [System.IO.Path]::GetFullPath($StagingDataDirectory)
$XacionaLocalRoot = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'XACIONA'))
if (-not $StagingDataDirectory.StartsWith($XacionaLocalRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Staging data directory must be an isolated child of %LOCALAPPDATA%\XACIONA.'
}
if ($SourceDataDirectory -eq $StagingDataDirectory) { throw 'Source and staging data directories must be different.' }
foreach ($Path in @($SourceDataDirectory, $SQLitePath, $StagingDataDirectory)) {
    if (-not (Test-Path -LiteralPath $Path)) { throw "Required source/staging path missing: $Path" }
}
$SourceDataItem = Get-Item -LiteralPath $SourceDataDirectory -Force
if (($SourceDataItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Original source data directory is a reparse point.' }
foreach ($KeyName in @('audit.key', 'rate_limit.key', 'totp.key')) {
    $SourceKey = Join-Path $SourceDataDirectory $KeyName
    if (-not (Test-Path -LiteralPath $SourceKey -PathType Leaf)) { throw "Original key missing: $KeyName" }
    $SourceItem = Get-Item -LiteralPath $SourceKey -Force
    if (($SourceItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Original key is a reparse point: $KeyName" }
}

$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
# The staging directory may legitimately be owned by BUILTIN\Administrators.
# Its protected DACL must still grant FullControl only to the current user and SYSTEM
# (an explicit Administrators ACE is tolerated only when it is also FullControl).
$TrustedOwnerSids = @($CurrentSid, 'S-1-5-18', 'S-1-5-32-544')
$AllowedSids = @($CurrentSid, 'S-1-5-18', 'S-1-5-32-544')
$RequiredAceSids = @($CurrentSid, 'S-1-5-18')
function Assert-PG7PrivatePath([string]$Path, [bool]$IsDirectory) {
    $Item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { throw "PG-7 staging path is a reparse point: $Path" }
    if ($IsDirectory -and -not $Item.PSIsContainer) { throw "PG-7 staging path is not a directory: $Path" }
    $Acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    if ($IsDirectory -and -not $Acl.AreAccessRulesProtected) { throw "PG-7 staging directory inherits permissions: $Path" }
    $OwnerSid = [System.Security.Principal.NTAccount]::new([string]$Acl.Owner).Translate(
        [System.Security.Principal.SecurityIdentifier]
    ).Value
    if ($OwnerSid -notin $TrustedOwnerSids) { throw "PG-7 staging path has an untrusted owner: $Path" }
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($Rule in $Rules) {
        if ($Rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { throw "Unexpected deny ACE on protected staging path: $Path" }
        if ($Rule.IdentityReference.Value -notin $AllowedSids) { throw "Unexpected staging-path principal: $Path" }
        $Full = [int][System.Security.AccessControl.FileSystemRights]::FullControl
        if (([int]$Rule.FileSystemRights -band $Full) -ne $Full) { throw "Insufficient FullControl entry on staging path: $Path" }
    }
    foreach ($Sid in $RequiredAceSids) {
        if (-not ($Rules | Where-Object { $_.IdentityReference.Value -eq $Sid -and $_.AccessControlType -eq 'Allow' })) {
            throw "Required principal missing from staging path ACL: $Path"
        }
    }
}
function New-PG7PrivateQuarantineDirectory([string]$Path) {
    if (Test-Path -LiteralPath $Path) {
        Assert-PG7PrivatePath $Path $true
        $ExistingChildren = @(Get-ChildItem -LiteralPath $Path -Force)
        foreach ($ChildItem in $ExistingChildren) {
            if ($ChildItem.PSIsContainer -or $ChildItem.Name -notmatch '^rate_limit\.key\.stale-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.quarantined$') {
                throw 'The existing PG-7 quarantine directory contains an unexpected entry.'
            }
            Assert-PG7PrivatePath $ChildItem.FullName $false
        }
        return
    }
    $null = New-Item -ItemType Directory -Path $Path -ErrorAction Stop
    $DirectoryAcl = New-Object System.Security.AccessControl.DirectorySecurity
    $DirectoryAcl.SetAccessRuleProtection($true, $false)
    $CurrentIdentity = New-Object System.Security.Principal.SecurityIdentifier($CurrentSid)
    $SystemIdentity = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')
    $DirectoryAcl.SetOwner($CurrentIdentity)
    $Inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    $Propagation = [System.Security.AccessControl.PropagationFlags]::None
    foreach ($Identity in @($CurrentIdentity, $SystemIdentity)) {
        $Rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $Identity,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            $Inheritance,
            $Propagation,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        $DirectoryAcl.SetAccessRule($Rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $DirectoryAcl -ErrorAction Stop
    Assert-PG7PrivatePath $Path $true
}

Assert-PG7PrivatePath $StagingDataDirectory $true
foreach ($Child in @('files', 'uploads_tmp')) {
    $ChildPath = Join-Path $StagingDataDirectory $Child
    if (-not (Test-Path -LiteralPath $ChildPath -PathType Container)) { throw "PG-6 staging storage directory missing: $Child" }
    Assert-PG7PrivatePath $ChildPath $true
}

# Verify any pre-existing staged key file ACLs before the Python engine reads
# them. A mismatching key is never overwritten by the engine.
foreach ($KeyName in @('audit.key', 'rate_limit.key', 'totp.key')) {
    $ExistingKeyPath = Join-Path $StagingDataDirectory $KeyName
    if (Test-Path -LiteralPath $ExistingKeyPath) {
        if (-not (Test-Path -LiteralPath $ExistingKeyPath -PathType Leaf)) {
            throw "An existing staged-key path is not a regular file: $KeyName"
        }
        Assert-PG7PrivatePath $ExistingKeyPath $false
    }
}

$StagingAclVerified = $true
$StagingProcessQuiescenceVerified = $false
if ($QuarantineStaleRateLimitKey) {
    # Require a successful process inventory. Do not quarantine if any running
    # process command line refers to this staging root.
    try {
        $Processes = @(Get-CimInstance Win32_Process -ErrorAction Stop)
    } catch {
        throw 'Could not verify staging-process quiescence; refusing stale-key quarantine.'
    }
    $ActiveReferences = @($Processes | Where-Object {
        $_.CommandLine -and $_.CommandLine.IndexOf(
            $StagingDataDirectory,
            [StringComparison]::OrdinalIgnoreCase
        ) -ge 0
    })
    if ($ActiveReferences.Count -gt 0) {
        $Summary = ($ActiveReferences | Select-Object -First 5 | ForEach-Object { "$($_.Name):$($_.ProcessId)" }) -join ', '
        throw "A process references the PG-7 staging data directory; refusing stale-key quarantine: $Summary"
    }
    $StagingProcessQuiescenceVerified = $true
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path $ReportDirectory -PathType Container)) { throw 'PG-7 reports directory missing; run PG-7.1 first.' }
$PG71Directory = $ReportDirectory
if ([string]::IsNullOrWhiteSpace($PG71Report)) {
    $Latest = Get-ChildItem $PG71Directory -Filter 'PG71-security-preflight-*.json' -File | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $Latest) { throw 'Accepted PG-7.1 report not found.' }
    $PG71Report = $Latest.FullName
}
if ([string]::IsNullOrWhiteSpace($PG72ApplyReport)) {
    $Latest = Get-ChildItem $PG71Directory -Filter 'PG72-key-continuity-apply-*.json' -File | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $Latest) { throw 'Successful PG-7.2 marker Apply report not found.' }
    $PG72ApplyReport = $Latest.FullName
}
foreach ($Path in @($PG71Report, $PG72ApplyReport)) { if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Required PG-7 report not found: $Path" } }

if ($Apply) {
    $DryPayload = Get-Content -LiteralPath $DryRunReport -Raw | ConvertFrom-Json
    if ($DryPayload.phase -ne 'PG-7.2-key-provisioning' -or $DryPayload.mode -ne 'dry_run' -or $DryPayload.status -ne 'ready_for_apply' -or
        $DryPayload.writes_performed -ne $false -or $DryPayload.sqlite_source_modified -ne $false -or $DryPayload.postgresql_data_modified -ne $false -or
        $DryPayload.production_cutover_authorized -ne $false -or $DryPayload.target.database -ne $PostgreSQLDatabase -or
        [IO.Path]::GetFileName($DryPayload.target.staging_data_directory_name) -ne [IO.Path]::GetFileName($StagingDataDirectory)) {
        throw 'PG-7.2 key-provisioning dry-run report is not an accepted report for this target.'
    }
    if ($DryPayload.key_continuity.conflicting_key_resolution.required -eq $true) {
        if (-not $QuarantineStaleRateLimitKey -or
            $DryPayload.key_continuity.conflicting_key_resolution.rate_limit_key.action -ne 'quarantine_then_copy' -or
            $DryPayload.key_continuity.conflicting_key_resolution.rate_limit_key.preconditions_verified -ne $true) {
            throw 'Dry-run found a stale rate-limit key but explicit quarantine authorization/preconditions are missing.'
        }
    } elseif ($QuarantineStaleRateLimitKey) {
        throw 'Quarantine was authorized but the fresh dry-run contains no quarantine plan; rerun without the switch.'
    }
    $Age = [DateTime]::UtcNow - ([DateTimeOffset]::Parse([string]$DryPayload.generated_at).UtcDateTime)
    if ($Age.TotalHours -gt 24 -or $Age.TotalMinutes -lt -5) { throw 'PG-7.2 staging-key dry-run is older than 24 hours or has a future timestamp.' }
    if ($DryPayload.key_continuity.conflicting_key_resolution.required -eq $true) {
        $QuarantineDirectory = Join-Path $StagingDataDirectory '.pg7-key-quarantine'
        New-PG7PrivateQuarantineDirectory $QuarantineDirectory
    }
}
if ($VerifyOnly) {
    $ApplyPayload = Get-Content -LiteralPath $StateMigrationReport -Raw | ConvertFrom-Json
    if ($ApplyPayload.phase -ne 'PG-7.2-key-provisioning' -or $ApplyPayload.mode -ne 'apply' -or $ApplyPayload.status -ne 'passed' -or
        $ApplyPayload.target.database -ne $PostgreSQLDatabase -or $ApplyPayload.sqlite_source_modified -ne $false -or
        $ApplyPayload.production_cutover_authorized -ne $false) { throw 'PG-7.2 staging-key Apply report is not accepted.' }
}

$CredentialModule = Import-Module -Name $CredentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
$ProvisioningModule = Import-Module -Name $ProvisioningManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
$CredentialPath = Join-Path $env:LOCALAPPDATA 'XACIONA\Secrets\postgresql-xaciona-migrator.dpapi'
$Secure = $null; $Password = $null; $Bstr = [IntPtr]::Zero; $ProtectedText = $null
$EnvNames = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT','XACIONACHAT_DATA')
$Previous = @{}; foreach ($Name in $EnvNames) { $Previous[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Mode = if ($Apply) { 'apply' } elseif ($VerifyOnly) { 'verify-only' } else { 'dry-run' }
$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'; $Nonce = [guid]::NewGuid().ToString('N').Substring(0,8)
if ([string]::IsNullOrWhiteSpace($ReportPath)) { $ReportPath = Join-Path $ReportDirectory "PG72-key-provision-$Mode-$Timestamp-$Nonce.json" }
else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }
try {
    $ProtectedText = [IO.File]::ReadAllText($CredentialPath).Trim()
    $Secure = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $ProtectedText -ErrorAction Stop
    if ($Secure.Length -lt 32) { throw 'Protected migrator credential validation failed.' }
    $Bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    $Password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($Bstr)
    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432';
        XACIONA_DB_NAME=$PostgreSQLDatabase; XACIONA_DB_USER='xaciona_migrator'; XACIONA_DB_PASSWORD=$Password;
        XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='1'; XACIONA_DB_POOL_TIMEOUT='10';
        XACIONACHAT_DATA=$StagingDataDirectory
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }
    $PgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
    if (Test-Path $PgIsReady) { & $PgIsReady -h 127.0.0.1 -p 5432; if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' } }
    Write-Host 'XACIONA PG-7.2 staging key provisioning' -ForegroundColor Cyan
    Write-Host "Database:       $PostgreSQLDatabase"
    Write-Host "Source keys:    $SourceDataDirectory"
    Write-Host "Staging data:   $StagingDataDirectory"
    Write-Host "Mode:           $Mode"
    Write-Host 'Source keys:    read only; exact copies only in Apply mode'
    Write-Host 'Audit startup:  blocked until PG-7.5 chain verification'
    Write-Host 'PostgreSQL:     read-only identity/marker/TOTP checks'
    Write-Host 'Cutover:        not authorized'
    $Args = @($Cli,'--sqlite-path',$SQLitePath,'--source-data-directory',$SourceDataDirectory,'--staging-data-directory',$StagingDataDirectory,'--pg71-report',$PG71Report,'--pg72-apply-report',$PG72ApplyReport,'--target-database',$PostgreSQLDatabase,'--mode',$Mode,'--report',$ReportPath)
    if ($QuarantineStaleRateLimitKey) {
        $Args += '--quarantine-stale-rate-limit-key'
        if (-not $StagingAclVerified -or -not $StagingProcessQuiescenceVerified) { throw 'Stale-key quarantine preconditions were not verified.' }
        $Args += '--staging-acl-verified'
        $Args += '--staging-process-quiescence-verified'
    }
    Push-Location $ProjectRoot
    try { & $Python @Args; $Exit = $LASTEXITCODE } finally { Pop-Location }
    if ($Exit -ne 0) { throw "PG-7.2 key provisioning returned exit code $Exit. Review: $ReportPath" }

    # Treat the JSON report as the CLI's contract. A successful process exit is
    # not sufficient by itself: bind the result to the requested mode and DB.
    if (-not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
        throw "PG-7.2 CLI exited successfully but did not create its report: $ReportPath"
    }
    try {
        $EngineReport = Get-Content -LiteralPath $ReportPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw 'PG-7.2 CLI report is not valid JSON; refusing postflight acceptance.'
    }
    $ExpectedEngineMode = switch ($Mode) {
        'dry-run' { 'dry_run' }
        'apply' { 'apply' }
        'verify-only' { 'verify_only' }
        default { throw 'Unsupported PG-7.2 wrapper mode.' }
    }
    $ExpectedEngineStatus = if ($Mode -eq 'dry-run') { 'ready_for_apply' } else { 'passed' }
    if ($EngineReport.phase -ne 'PG-7.2-key-provisioning' -or
        $EngineReport.mode -ne $ExpectedEngineMode -or
        $EngineReport.status -ne $ExpectedEngineStatus -or
        $EngineReport.target.database -ne $PostgreSQLDatabase) {
        throw 'PG-7.2 CLI report phase, mode, status or target does not match this invocation.'
    }
    if ($EngineReport.sqlite_source_modified -ne $false -or
        $EngineReport.production_cutover_authorized -ne $false -or
        $EngineReport.keys_rotated -ne $false -or
        $EngineReport.audit_chain_initialization -ne 'deferred_until_pg7_5') {
        throw 'PG-7.2 CLI report violates the source/key/cutover/audit-chain safety contract.'
    }
    if ($Mode -eq 'dry-run' -and
        ($EngineReport.writes_performed -ne $false -or
         $EngineReport.staging_files_modified -ne $false -or
         $EngineReport.postgresql_data_modified -ne $false)) {
        throw 'PG-7.2 dry-run report claims a write; refusing dry-run acceptance.'
    }

    # Dry-run is expected to plan copies for absent keys. Only Apply and
    # VerifyOnly require all three staged keys to exist. In dry-run, validate
    # any pre-existing destination key, but never require planned copies yet.
    foreach ($Name in @('audit.key','rate_limit.key','totp.key')) {
        $Path = Join-Path $StagingDataDirectory $Name
        $PathExists = Test-Path -LiteralPath $Path
        if ($Apply -or $VerifyOnly) {
            if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
                throw "Expected staged key is missing after ${Mode}: $Name"
            }
            if ($Apply) { Set-XacionaPrivateFileAcl -LiteralPath $Path }
            Assert-PG7PrivatePath $Path $false
        } elseif ($PathExists) {
            if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
                throw "An existing staged-key path is not a regular file: $Name"
            }
            Assert-PG7PrivatePath $Path $false
        }
    }
    foreach ($MarkerName in @('.xaciona-pg7-staging','.xaciona-pg7-audit-chain-import-pending')) {
        $Path = Join-Path $StagingDataDirectory $MarkerName
        if ($Apply) { Set-XacionaPrivateFileAcl -LiteralPath $Path }
        Assert-PG7PrivatePath $Path $false
    }
    $QuarantineDirectory = Join-Path $StagingDataDirectory '.pg7-key-quarantine'
    if (Test-Path -LiteralPath $QuarantineDirectory -PathType Container) {
        Assert-PG7PrivatePath $QuarantineDirectory $true
        foreach ($QuarantinedEntry in @(Get-ChildItem -LiteralPath $QuarantineDirectory -Force)) {
            if ($QuarantinedEntry.PSIsContainer -or $QuarantinedEntry.Name -notmatch '^rate_limit\.key\.stale-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.quarantined$') {
                throw 'The PG-7 quarantine directory contains an unexpected entry after provisioning.'
            }
            Assert-PG7PrivatePath $QuarantinedEntry.FullName $false
        }
    }
    Write-Host "PG-7.2 staging-key report: $ReportPath" -ForegroundColor Green
}
finally {
    foreach ($Name in $EnvNames) { [Environment]::SetEnvironmentVariable($Name, $Previous[$Name], 'Process') }
    $Password = $null; $ProtectedText = $null
    if ($Bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Bstr) }
    if ($Secure) { $Secure.Dispose() }
}
