[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')][string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$StagingDataDirectory,
    [string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-7.8 backup/restore acceptance requires Windows CurrentUser DPAPI credentials.'
}
$Root = [IO.Path]::GetFullPath((Get-Location).Path)
$Py = Join-Path $Root '.venv\Scripts\python.exe'
$Cli = Join-Path $Root 'scripts\database\pg7_integrity.py'
$Manifest = Join-Path $Root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($Path in @($Py, $Cli, $Manifest)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-7.8 required file missing: $Path" }
}
if (-not $StagingDataDirectory) { $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage' }
$StagingDataDirectory = [IO.Path]::GetFullPath($StagingDataDirectory)

$Bin = 'C:\Program Files\PostgreSQL\18\bin'
$PgDump = Join-Path $Bin 'pg_dump.exe'
$PgRestore = Join-Path $Bin 'pg_restore.exe'
$CreateDb = Join-Path $Bin 'createdb.exe'
$DropDb = Join-Path $Bin 'dropdb.exe'
$PgIsReady = Join-Path $Bin 'pg_isready.exe'
foreach ($Path in @($PgDump, $PgRestore, $CreateDb, $DropDb, $PgIsReady)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PostgreSQL 18 backup tool missing: $Path" }
}
foreach ($Name in @('audit.key', 'rate_limit.key', 'totp.key')) {
    $KeyPath = Join-Path $StagingDataDirectory $Name
    if (-not (Test-Path -LiteralPath $KeyPath -PathType Leaf)) { throw "PG-7.8 staged key missing: $Name" }
    $KeyItem = Get-Item -LiteralPath $KeyPath -Force
    if ($KeyItem.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "PG-7.8 staged key is a reparse point: $Name" }
}

$WorkRoot = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path -LiteralPath $WorkRoot -PathType Container)) { throw 'PG-7 report directory is missing.' }
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 12)
$WorkDir = Join-Path $WorkRoot "PG78-restore-$RunId"
New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null

# Protect the transient dump and key bundle. The only allowed principals are
# the current user, SYSTEM and local Administrators.
$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$AllowedSids = @($CurrentSid.Value, 'S-1-5-18', 'S-1-5-32-544')
function Set-PG78PrivateDirectory([string]$Path) {
    $Acl = Get-Acl -LiteralPath $Path
    $Acl.SetAccessRuleProtection($true, $false)
    $Acl.SetOwner($CurrentSid)
    $Inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    foreach ($SidText in $AllowedSids) {
        $Sid = New-Object System.Security.Principal.SecurityIdentifier($SidText)
        $Rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $Sid,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            $Inheritance,
            [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        $Acl.SetAccessRule($Rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $Acl
}
function Assert-PG78PrivateFile([string]$Path) {
    $Item = Get-Item -LiteralPath $Path -Force
    if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $Item.PSIsContainer) {
        throw 'PG-7.8 transient key bundle contains an unsafe filesystem object.'
    }
    $Acl = Get-Acl -LiteralPath $Path
    $Rules = $Acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($Rule in $Rules) {
        if ($Rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or
            $Rule.IdentityReference.Value -notin $AllowedSids -or
            (($Rule.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::FullControl) -ne [System.Security.AccessControl.FileSystemRights]::FullControl)) {
            throw 'PG-7.8 transient key-file ACL is broader or weaker than the reviewed policy.'
        }
    }
    $Found = @($Rules | ForEach-Object { $_.IdentityReference.Value } | Select-Object -Unique)
    if ($Found.Count -ne 3 -or @($AllowedSids | Where-Object { $_ -notin $Found }).Count -ne 0) {
        throw 'PG-7.8 transient key-file ACL does not contain exactly the approved principals.'
    }
}
Set-PG78PrivateDirectory $WorkDir

$KeyBundle = Join-Path $WorkDir 'keys'
$KeyNames = @('audit.key', 'rate_limit.key', 'totp.key')
$KeyCopiesVerified = $false
$Dump = Join-Path $WorkDir 'xaciona-schema.dump'
$RestoreDatabase = 'xaciona_pg7restore_' + $RunId
$Reports = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not $ReportPath) {
    $ReportPath = Join-Path $Reports "PG78-backup-restore-$(Get-Date -Format 'yyyyMMdd-HHmmss-fff')-$RunId.json"
} else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }

Import-Module $Manifest -Force -DisableNameChecking
$Admin = $null
$Migrator = $null
$OldPassword = [Environment]::GetEnvironmentVariable('PGPASSWORD', 'Process')
$Names = @('XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT', 'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'XACIONA_DB_POOL_MIN', 'XACIONA_DB_POOL_MAX', 'XACIONA_DB_POOL_TIMEOUT', 'XACIONACHAT_DATA')
$Old = @{}
foreach ($Name in $Names) { $Old[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Created = $false
$RestoreRemoved = $false
$DumpBytes = 0L
$DumpHash = $null
$VerifyPassed = $false
$CleanupFailed = $false
$FailureType = $null
$FailureMessage = $null
$WorkDirRemoved = $false

try {
    # Create and verify the transient key bundle inside the guarded try/finally so
    # a partial copy is cleaned up (or retained only if restore DB cleanup fails).
    New-Item -ItemType Directory -Path $KeyBundle -Force | Out-Null
    Set-PG78PrivateDirectory $KeyBundle
    foreach ($Name in $KeyNames) {
        $SourceKey = Join-Path $StagingDataDirectory $Name
        $TargetKey = Join-Path $KeyBundle $Name
        $SourceHash = (Get-FileHash -LiteralPath $SourceKey -Algorithm SHA256).Hash
        Copy-Item -LiteralPath $SourceKey -Destination $TargetKey -ErrorAction Stop
        $TargetHash = (Get-FileHash -LiteralPath $TargetKey -Algorithm SHA256).Hash
        if (-not [string]::Equals($SourceHash, $TargetHash, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'PG-7.8 protected key-bundle copy failed exact-byte verification.'
        }
        Assert-PG78PrivateFile $TargetKey
    }
    $KeyCopiesVerified = $true

    $Admin = Get-XacionaProtectedCredential -RoleName 'postgres'
    $Migrator = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $Admin.PlainText, 'Process')
    & $PgIsReady -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' }

    & $PgDump --host=127.0.0.1 --port=5432 --username=postgres --format=custom --schema=xaciona --file=$Dump $PostgreSQLDatabase
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Dump -PathType Leaf)) { throw 'pg_dump failed to create the protected PG-7.8 backup artifact.' }
    $DumpItem = Get-Item -LiteralPath $Dump -Force
    if ($DumpItem.Length -le 0 -or ($DumpItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'PG-7.8 backup artifact is empty or unsafe.' }
    $DumpBytes = [int64]$DumpItem.Length
    $DumpHash = (Get-FileHash -LiteralPath $Dump -Algorithm SHA256).Hash.ToLowerInvariant()

    & $CreateDb --host=127.0.0.1 --port=5432 --username=postgres --owner=xaciona_owner --template=template0 $RestoreDatabase
    if ($LASTEXITCODE -ne 0) { throw 'Could not create isolated PG-7.8 restore database.' }
    $Created = $true
    & $PgRestore --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RestoreDatabase --role=xaciona_owner --exit-on-error --single-transaction --no-owner $Dump
    if ($LASTEXITCODE -ne 0) { throw 'pg_restore failed to restore the XACIONA schema into the isolated validation database.' }

    $Values = @{
        XACIONA_DB_BACKEND = 'postgresql'; XACIONA_DB_HOST = '127.0.0.1'; XACIONA_DB_PORT = '5432'
        XACIONA_DB_NAME = $RestoreDatabase; XACIONA_DB_USER = 'xaciona_migrator'
        XACIONA_DB_PASSWORD = $Migrator.PlainText; XACIONA_DB_POOL_MIN = '0'
        XACIONA_DB_POOL_MAX = '1'; XACIONA_DB_POOL_TIMEOUT = '15'; XACIONACHAT_DATA = $KeyBundle
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }
    & $Py $Cli --target-database $RestoreDatabase --mode verify-restore --staging-data-directory $KeyBundle --report $ReportPath
    if ($LASTEXITCODE -ne 0) { throw 'PG-7.8 restored-database cryptographic verification failed.' }
    $VerifyPassed = $true
}
catch {
    $FailureType = $_.Exception.GetType().Name
    $FailureMessage = 'PG-7.8 backup/restore acceptance did not complete; inspect the sanitized report and staging cleanup state.'
}
finally {
    if ($Created) {
        try {
            [Environment]::SetEnvironmentVariable('PGPASSWORD', $Admin.PlainText, 'Process')
            & $DropDb --host=127.0.0.1 --port=5432 --username=postgres --if-exists --force $RestoreDatabase
            if ($LASTEXITCODE -eq 0) { $RestoreRemoved = $true } else { $CleanupFailed = $true }
        } catch { $CleanupFailed = $true }
    } else { $RestoreRemoved = $true }

    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name, $Old[$Name], 'Process') }
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $OldPassword, 'Process')
    if ($Admin -and $Admin.SecureString) { $Admin.SecureString.Dispose() }
    if ($Admin) { $Admin.PlainText = $null }
    if ($Migrator -and $Migrator.SecureString) { $Migrator.SecureString.Dispose() }
    if ($Migrator) { $Migrator.PlainText = $null }

    if (-not $CleanupFailed -and $RestoreRemoved) {
        try {
            Remove-Item -LiteralPath $WorkDir -Force -Recurse -ErrorAction Stop
            $WorkDirRemoved = -not (Test-Path -LiteralPath $WorkDir)
            if (-not $WorkDirRemoved) { $CleanupFailed = $true }
        } catch { $CleanupFailed = $true }
    } else {
        # Preserve the protected dump and key bundle if the temporary database
        # cannot be dropped; they may be needed for controlled forensic recovery.
    }

    $Payload = $null
    if (Test-Path -LiteralPath $ReportPath -PathType Leaf) {
        try { $Payload = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json -ErrorAction Stop } catch { $Payload = $null }
    }
    if (-not $Payload) {
        $Payload = [PSCustomObject]@{
            report_version = 1; phase = 'PG-7.8'; mode = 'backup_restore_acceptance'
            generated_at = (Get-Date).ToUniversalTime().ToString('o')
            status = 'blocked'; issues = @(); target = @{ database = $PostgreSQLDatabase }
            sqlite_source_modified = $false; production_cutover_authorized = $false
        }
    }
    $Payload | Add-Member -NotePropertyName backup_artifact -NotePropertyValue ([PSCustomObject]@{
        format = 'pg_dump_custom'; bytes = $DumpBytes; sha256 = $DumpHash
        deleted_after_test = $WorkDirRemoved
    }) -Force
    $Payload | Add-Member -NotePropertyName key_bundle -NotePropertyValue ([PSCustomObject]@{
        file_names = $KeyNames; exact_copies_verified = $KeyCopiesVerified
        deleted_after_test = $WorkDirRemoved
    }) -Force
    $Payload | Add-Member -NotePropertyName restore_database_removed -NotePropertyValue $RestoreRemoved -Force
    $Payload | Add-Member -NotePropertyName temporary_workdir_removed -NotePropertyValue $WorkDirRemoved -Force
    if ($FailureType -or $CleanupFailed -or -not $VerifyPassed) {
        $Payload.status = 'blocked'
        $SafeMessage = $FailureMessage
        if (-not $SafeMessage) { $SafeMessage = 'PG-7.8 restore verification or temporary-resource cleanup failed.' }
        $IssueCode = 'pg78_backup_restore_failed'
        if ($CleanupFailed) { $IssueCode = 'pg78_cleanup_failed' }
        $Issue = [PSCustomObject]@{
            code = $IssueCode
            severity = 'error'
            message = $SafeMessage
            exception_type = $FailureType
        }
        $ExistingIssues = @($Payload.issues)
        $Payload.issues = @($ExistingIssues + $Issue)
    }
    $ReportTemp = "$ReportPath.$([guid]::NewGuid().ToString('N')).tmp"
    $Payload | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $ReportTemp -Encoding UTF8
    Move-Item -LiteralPath $ReportTemp -Destination $ReportPath -Force
}

if ($CleanupFailed) {
    throw "PG-7.8 restore validation passed=$VerifyPassed but the isolated restore database or protected work directory could not be cleaned. Inspect report: $ReportPath"
}
if ($FailureType -or -not $VerifyPassed) { throw "PG-7.8 backup/restore acceptance failed. Review sanitized report: $ReportPath" }
if (-not $WorkDirRemoved -or -not $RestoreRemoved) { throw "PG-7.8 transient database/dump/key-bundle cleanup was not confirmed. Review: $ReportPath" }
Write-Host 'PG-7.8 backup/restore acceptance: PASSED' -ForegroundColor Green
Write-Host "Transient backup bytes: $DumpBytes"
Write-Host "Temporary restore database: removed"
Write-Host 'Protected key bundle: exact copies verified and removed'
Write-Host "Report: $ReportPath"
