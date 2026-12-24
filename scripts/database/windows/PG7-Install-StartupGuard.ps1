[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$StagingDataDirectory,
    [string]$PG72ApplyReport
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Root = [System.IO.Path]::GetFullPath((Get-Location).Path)
$HelperSource = Join-Path $Root 'app\pg7_startup_guard.py'
$LifecyclePath = Join-Path $Root 'app\lifecycle.py'
$ProvisioningManifest = Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psd1'
$Python = Join-Path $Root '.venv\Scripts\python.exe'
foreach ($Required in @($HelperSource, $LifecyclePath, $ProvisioningManifest, $Python)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) { throw "Required PG-7 startup-guard file missing: $Required" }
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'LOCALAPPDATA is unavailable.' }
if ([string]::IsNullOrWhiteSpace($StagingDataDirectory)) {
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [System.IO.Path]::GetFullPath($StagingDataDirectory)
$XacionaLocalRoot = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'XACIONA'))
if (-not $StagingDataDirectory.StartsWith($XacionaLocalRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Staging data directory must be an isolated child of %LOCALAPPDATA%\XACIONA.'
}
if (-not (Test-Path -LiteralPath $StagingDataDirectory -PathType Container)) { throw 'PG-6 staging data directory does not exist.' }
foreach ($Child in @('files','uploads_tmp')) {
    if (-not (Test-Path -LiteralPath (Join-Path $StagingDataDirectory $Child) -PathType Container)) { throw "PG-6 staging child directory missing: $Child" }
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path $ReportDirectory -PathType Container)) { throw 'PG-7 reports directory missing; run PG-7.1 first.' }
if ([string]::IsNullOrWhiteSpace($PG72ApplyReport)) {
    $Latest = Get-ChildItem $ReportDirectory -Filter 'PG72-key-continuity-apply-*.json' -File |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $Latest) { throw 'Successful PG-7.2 marker-bootstrap Apply report not found.' }
    $PG72ApplyReport = $Latest.FullName
}
if (-not (Test-Path -LiteralPath $PG72ApplyReport -PathType Leaf)) { throw 'PG-7.2 marker-bootstrap Apply report not found.' }
$ApplyReport = Get-Content -LiteralPath $PG72ApplyReport -Raw | ConvertFrom-Json
if ($ApplyReport.phase -ne 'PG-7.2' -or $ApplyReport.mode -ne 'apply' -or $ApplyReport.status -ne 'passed' -or
    $ApplyReport.target.database -ne $PostgreSQLDatabase -or $ApplyReport.audit_chain_initialized -ne $false -or
    $ApplyReport.key_files_modified -ne $false -or $ApplyReport.production_cutover_authorized -ne $false) {
    throw 'The PG-7.2 marker-bootstrap report is not accepted for staging guard installation.'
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
    $OwnerSid = [System.Security.Principal.NTAccount]::new([string]$Acl.Owner).Translate([System.Security.Principal.SecurityIdentifier]).Value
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
Assert-PG7PrivatePath $StagingDataDirectory $true
foreach ($Child in @('files','uploads_tmp')) { Assert-PG7PrivatePath (Join-Path $StagingDataDirectory $Child) $true }

$Lifecycle = [System.IO.File]::ReadAllText($LifecyclePath)
$CallText = 'assert_pg7_audit_chain_ready(core)'
$Anchor = '        core.logger.info("XACIONA startup: initializing tamper-evident security audit logging")'
if (-not $Lifecycle.Contains($CallText)) {
    $AnchorMatches = [regex]::Matches($Lifecycle, [regex]::Escape($Anchor))
    if ($AnchorMatches.Count -ne 1) { throw 'Could not identify exactly one safe lifecycle insertion point. No lifecycle file was changed.' }
    $Backup = "$LifecyclePath.backup-pg72-startup-guard-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    Copy-Item $LifecyclePath $Backup -Force
    $Block = "        from .pg7_startup_guard import assert_pg7_audit_chain_ready`r`n        assert_pg7_audit_chain_ready(core)`r`n`r`n"
    $Updated = $Lifecycle.Replace($Anchor, $Block + $Anchor)
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($LifecyclePath, $Updated, $Utf8NoBom)
    Write-Host "Lifecycle backup: $Backup"
}

# Once the lifecycle guard is installed, mark this directory as PG-7-managed.
# From this point every PostgreSQL app start using this data directory is
# blocked until PG-7.5 writes a verified audit-chain-ready marker.
$ProvisioningModule = Import-Module -Name $ProvisioningManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
$DescriptorPath = Join-Path $StagingDataDirectory '.xaciona-pg7-staging'
$PendingPath = Join-Path $StagingDataDirectory '.xaciona-pg7-audit-chain-import-pending'
$ReadyPath = Join-Path $StagingDataDirectory '.xaciona-pg7-audit-chain-ready'
if (Test-Path -LiteralPath $ReadyPath) { throw 'PG-7 staging directory already has an audit-ready marker; guard installation is not applicable.' }
$DescriptorText = (@{ format_version=1; managed_by='PG-7.2-key-provisioning'; target_database=$PostgreSQLDatabase; audit_chain_state='pending_pg7_5' } | ConvertTo-Json -Compress) + "`n"
$PendingText = "target_database=$PostgreSQLDatabase`nrequired_phase=PG-7.5`n"
function Ensure-PG7Marker([string]$Path, [string]$ExpectedText) {
    if (Test-Path -LiteralPath $Path) {
        $Item = Get-Item -LiteralPath $Path -Force
        if (($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 -or $Item.PSIsContainer) { throw "Unsafe existing PG-7 marker: $Path" }
        if ([System.IO.File]::ReadAllText($Path) -ne $ExpectedText) { throw "Existing PG-7 marker conflicts with this target: $Path" }
    } else {
        $Bytes = [System.Text.UTF8Encoding]::new($false).GetBytes($ExpectedText)
        $Stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        try { $Stream.Write($Bytes, 0, $Bytes.Length); $Stream.Flush($true) } finally { $Stream.Dispose() }
    }
    Set-XacionaPrivateFileAcl -LiteralPath $Path
    Assert-PG7PrivatePath $Path $false
}
Ensure-PG7Marker $DescriptorPath $DescriptorText
Ensure-PG7Marker $PendingPath $PendingText

& $Python -m py_compile (Join-Path $Root 'app\pg7_startup_guard.py') $LifecyclePath
if ($LASTEXITCODE -ne 0) { throw 'PG-7 startup-guard compilation failed.' }
Write-Host 'PG-7 PostgreSQL audit-startup guard installed.' -ForegroundColor Green
Write-Host "Staging data directory: $StagingDataDirectory"
Write-Host 'The PostgreSQL application will refuse startup until PG-7.5 imports and verifies the original audit chain.' -ForegroundColor Yellow
Write-Host 'SQLite application startup is unaffected.' -ForegroundColor Green
