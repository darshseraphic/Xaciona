[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_test$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$StagingDataDirectory,
    [string]$RestartDrillReport,
    [string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.3 requires Windows and the existing CurrentUser DPAPI credential store.'
}
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Cli = Join-Path $Root 'scripts\database\pg9_recovery_verify.py'
$Manifest = Join-Path $PSScriptRoot 'Xaciona.PostgreSQLCredentials.psd1'
$IntegrityCli = Join-Path $Root 'tools\database_migration\pg7_integrity.py'

foreach ($Path in @($Python,$Cli,$Manifest,$IntegrityCli,$MigrationFile)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-9.3 required file missing: $Path" }
}
if (-not (Select-String -LiteralPath $MigrationFile -Pattern 'version\s*=\s*["'']0005["'']' -Quiet)) {
    throw 'Installed XACIONA source does not register migration 0005.'
}
if ([string]::IsNullOrWhiteSpace($StagingDataDirectory)) {
    # Do not inherit XACIONACHAT_DATA/XACIONA_DATA here: those commonly point
    # at the live SQLite production data directory. PG-9.3 must use the paired
    # PostgreSQL staging key/file bundle explicitly.
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [IO.Path]::GetFullPath($StagingDataDirectory)
$StagingRootItem = Get-Item -LiteralPath $StagingDataDirectory -Force
if (($StagingRootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'PG-9.3 staging data directory is a reparse point.' }
foreach ($Name in @('audit.key','rate_limit.key','totp.key')) {
    $Path = Join-Path $StagingDataDirectory $Name
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-9.3 required key missing: $Name" }
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "PG-9.3 key is a reparse point: $Name" }
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$RunId = [guid]::NewGuid().ToString('N').Substring(0,12)
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
if ([string]::IsNullOrWhiteSpace($ReportPath)) { $ReportPath = Join-Path $ReportDirectory "PG93-recovery-$Stamp-$RunId.json" }
else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }
$WorkDir = Join-Path $ReportDirectory "PG93-work-$RunId"
$RestoreDatabase = 'xaciona_pg93_restore_' + $RunId + '_test'

$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$AllowedSids = @($CurrentSid.Value,'S-1-5-18','S-1-5-32-544')
function Set-PG93PrivateDirectory([string]$Path) {
    $Acl = Get-Acl -LiteralPath $Path
    $Acl.SetAccessRuleProtection($true,$false)
    $Acl.SetOwner($CurrentSid)
    $Inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    foreach ($SidText in $AllowedSids) {
        $Sid = New-Object System.Security.Principal.SecurityIdentifier($SidText)
        $Rule = New-Object System.Security.AccessControl.FileSystemAccessRule($Sid,[System.Security.AccessControl.FileSystemRights]::FullControl,$Inheritance,[System.Security.AccessControl.PropagationFlags]::None,[System.Security.AccessControl.AccessControlType]::Allow)
        $Acl.SetAccessRule($Rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $Acl
}
function Assert-NoPG93ReparsePoints([string]$Path) {
    $Items = @(Get-Item -LiteralPath $Path -Force) + @(Get-ChildItem -LiteralPath $Path -Force -Recurse -ErrorAction Stop)
    foreach ($Item in $Items) {
        if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'PG-9.3 refuses to copy a tree containing a reparse point.' }
    }
}
$Bin = 'C:\Program Files\PostgreSQL\18\bin'
$PgDump = Join-Path $Bin 'pg_dump.exe'; $PgRestore = Join-Path $Bin 'pg_restore.exe'
$CreateDb = Join-Path $Bin 'createdb.exe'; $DropDb = Join-Path $Bin 'dropdb.exe'
$Psql = Join-Path $Bin 'psql.exe'; $PgIsReady = Join-Path $Bin 'pg_isready.exe'
foreach ($Path in @($PgDump,$PgRestore,$CreateDb,$DropDb,$Psql,$PgIsReady)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PostgreSQL 18 utility missing: $Path" }
}

$Pg91Reports = @(Get-ChildItem -LiteralPath $ReportDirectory -Filter 'PG91-cross-system-*.json' -File | Sort-Object LastWriteTime -Descending)
if ($Pg91Reports.Count -eq 0) { throw 'A passed PG-9.1 report is required before PG-9.3.' }
$Pg91 = Get-Content -LiteralPath $Pg91Reports[0].FullName -Raw | ConvertFrom-Json
$Pg91ActualDatabase = [string]$Pg91.checks.postgresql_staging.target.database
$Pg91RequestedDatabase = [string]$Pg91.target_database_requested
$Pg91Ledger = $Pg91.checks.postgresql_staging.migration_ledger
if (
    $Pg91.phase -ne 'PG-9.1' -or
    $Pg91.status -ne 'passed' -or
    $Pg91ActualDatabase -ne $PostgreSQLDatabase -or
    (-not [string]::IsNullOrWhiteSpace($Pg91RequestedDatabase) -and $Pg91RequestedDatabase -ne $PostgreSQLDatabase) -or
    $Pg91Ledger.current_version -ne '0005' -or
    $Pg91Ledger.status -ne 'passed' -or
    @($Pg91Ledger.missing_versions).Count -ne 0
) {
    throw 'Latest PG-9.1 report does not confirm a passed staging database at migration 0005.'
}

# PG-9.1's 0005 ledger is historical evidence. PG-9.2 must separately prove
# that its disposable runtime clone passed without modifying source staging.
$Pg92Reports = @(Get-ChildItem -LiteralPath $ReportDirectory -Filter 'PG92-runtime-*.json' -File | Sort-Object LastWriteTime -Descending)
if ($Pg92Reports.Count -eq 0) { throw 'A passed PG-9.2 runtime acceptance report is required before PG-9.3.' }
$Pg92 = Get-Content -LiteralPath $Pg92Reports[0].FullName -Raw | ConvertFrom-Json
if (
    $Pg92.phase -ne 'PG-9.2' -or
    $Pg92.status -ne 'passed' -or
    $Pg92.source_staging_database -ne $PostgreSQLDatabase -or
    $Pg92.source_staging_database_modified -ne $false -or
    $Pg92.sqlite_source_modified -ne $false -or
    $Pg92.production_cutover_authorized -ne $false
) {
    throw 'Latest PG-9.2 report does not confirm passed runtime acceptance against this staging source with no source modifications.'
}
# Do not hard-code the current staging ledger version here. PG-9.3 validates
# the live source and restored ledgers as matching contiguous registry prefixes.

New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null
# Lock down the temporary root before creating or copying any key material.
Set-PG93PrivateDirectory $WorkDir
$RestoredData = Join-Path $WorkDir 'restored-data'
$FilesDir = Join-Path $RestoredData 'files'
New-Item -ItemType Directory -Path $FilesDir -Force | Out-Null
Set-PG93PrivateDirectory $RestoredData
Set-PG93PrivateDirectory $FilesDir

Import-Module $Manifest -Force -DisableNameChecking
$AdminCredential = $null; $MigratorCredential = $null
$OldPassword = [Environment]::GetEnvironmentVariable('PGPASSWORD','Process')
$Names = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONACHAT_DATA')
$Old = @{}; foreach ($Name in $Names) { $Old[$Name] = [Environment]::GetEnvironmentVariable($Name,'Process') }
$Created = $false; $Dropped = $false; $WorkRemoved = $false
$Dump = Join-Path $WorkDir 'xaciona-full.dump'
$Failure = $null
$VerifierExit = 99
$PythonReport = $null
try {
    & $PgIsReady -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections.' }
    $SourceFilesRoot = Join-Path $StagingDataDirectory 'files'
    if (Test-Path -LiteralPath $SourceFilesRoot -PathType Container) {
        Assert-NoPG93ReparsePoints $SourceFilesRoot
        foreach ($Item in Get-ChildItem -LiteralPath $SourceFilesRoot -Force) {
            Copy-Item -LiteralPath $Item.FullName -Destination $FilesDir -Recurse -Force
        }
    }
    foreach ($Name in @('audit.key','rate_limit.key','totp.key')) {
        Copy-Item -LiteralPath (Join-Path $StagingDataDirectory $Name) -Destination (Join-Path $RestoredData $Name) -Force
    }
    Set-PG93PrivateDirectory $RestoredData
    Set-PG93PrivateDirectory $FilesDir

    $AdminCredential = Get-XacionaProtectedCredential -RoleName 'postgres'
    $MigratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    [Environment]::SetEnvironmentVariable('PGPASSWORD',$AdminCredential.PlainText,'Process')
    & $PgDump --host=127.0.0.1 --port=5432 --username=postgres --format=custom --schema=xaciona --file=$Dump $PostgreSQLDatabase
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Dump -PathType Leaf)) { throw 'Full PostgreSQL custom-format backup failed.' }
    $DumpItem = Get-Item -LiteralPath $Dump -Force
    if ($DumpItem.Length -le 0 -or ($DumpItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'PG-9.3 backup artifact is empty or unsafe.' }
    & $PgRestore --list $Dump | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'pg_restore could not read the backup table of contents.' }

    $Existing = & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=postgres --no-align --tuples-only --command "SELECT 1 FROM pg_database WHERE datname='$RestoreDatabase'"
    if ($LASTEXITCODE -ne 0 -or ($Existing | Out-String).Trim() -eq '1') { throw 'Restore database exists or its catalog could not be checked; refusing to overwrite it.' }
    & $CreateDb --host=127.0.0.1 --port=5432 --username=postgres --owner=xaciona_owner --template=template0 $RestoreDatabase
    if ($LASTEXITCODE -ne 0) { throw 'Could not create isolated PG-9.3 restore database.' }
    $Created = $true
    & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=postgres --no-align --tuples-only --command "GRANT CONNECT ON DATABASE `"$RestoreDatabase`" TO xaciona_app, xaciona_migrator, xaciona_owner"
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant CONNECT on isolated restore database.' }
    & $PgRestore --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RestoreDatabase --role=xaciona_owner --exit-on-error --single-transaction --no-owner $Dump
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL backup restore failed.' }

    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432'
        XACIONA_DB_NAME=$RestoreDatabase; XACIONA_DB_USER='xaciona_migrator'; XACIONA_DB_PASSWORD=$MigratorCredential.PlainText
        XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='2'; XACIONA_DB_POOL_TIMEOUT='10'; XACIONACHAT_DATA=$RestoredData
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key,[string]$Entry.Value,'Process') }
    $CliArguments = @('--source-database',$PostgreSQLDatabase,'--restore-database',$RestoreDatabase,
        '--source-data-directory',$StagingDataDirectory,'--restored-data-directory',$RestoredData,
        '--backup-file',$Dump,'--report',$ReportPath)
    if (-not [string]::IsNullOrWhiteSpace($RestartDrillReport)) {
        $CliArguments += @('--restart-drill-report',[IO.Path]::GetFullPath($RestartDrillReport))
    }
    Write-Host 'XACIONA PG-9.3 BACKUP, RESTORE AND RECOVERY ACCEPTANCE' -ForegroundColor Cyan
    Write-Host "Source database: $PostgreSQLDatabase"
    Write-Host "Restore DB:      $RestoreDatabase"
    Write-Host "Data directory:  $StagingDataDirectory"
    Write-Host 'Mode:            full disposable restore; cryptographic and file-store checks; no source writes or service restart.'
    & $Python $Cli @CliArguments
    $VerifierExit = $LASTEXITCODE
    if (Test-Path -LiteralPath $ReportPath -PathType Leaf) { $PythonReport = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json }
}
catch {
    $Failure = $_.Exception.GetType().Name
}
finally {
    if ($Created) {
        try {
            [Environment]::SetEnvironmentVariable('PGPASSWORD',$AdminCredential.PlainText,'Process')
            & $DropDb --host=127.0.0.1 --port=5432 --username=postgres --if-exists --force $RestoreDatabase
            $Dropped = ($LASTEXITCODE -eq 0)
        } catch { $Dropped = $false }
    } else { $Dropped = $true }
    foreach ($Name in $Names) { [Environment]::SetEnvironmentVariable($Name,$Old[$Name],'Process') }
    [Environment]::SetEnvironmentVariable('PGPASSWORD',$OldPassword,'Process')
    if ($AdminCredential -and $AdminCredential.SecureString) { $AdminCredential.SecureString.Dispose() }
    if ($AdminCredential) { $AdminCredential.PlainText = $null }
    if ($MigratorCredential -and $MigratorCredential.SecureString) { $MigratorCredential.SecureString.Dispose() }
    if ($MigratorCredential) { $MigratorCredential.PlainText = $null }
    if ($Dropped) {
        try { Remove-Item -LiteralPath $WorkDir -Recurse -Force -ErrorAction Stop; $WorkRemoved = -not (Test-Path -LiteralPath $WorkDir) } catch { $WorkRemoved = $false }
    }
}

if (Test-Path -LiteralPath $ReportPath -PathType Leaf) {
    $Final = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
} else {
    $Final = [PSCustomObject]@{report_version=1;phase='PG-9.3';mode='backup_restore_and_recovery_verification';generated_at=(Get-Date).ToUniversalTime().ToString('o');status='blocked';error_type=$Failure}
}
$Final | Add-Member -NotePropertyName cleanup -NotePropertyValue ([PSCustomObject]@{restore_database_created=$Created;restore_database_removed=$Dropped;temporary_backup_and_key_bundle_removed=$WorkRemoved}) -Force
if ($Failure -or -not $Dropped -or -not $WorkRemoved -or $VerifierExit -notin @(0,2)) { $Final.status = 'blocked' }
$Final | ConvertTo-Json -Depth 25 | Set-Content -LiteralPath $ReportPath -Encoding UTF8
if (-not $Dropped) { throw "PG-9.3 restore database cleanup failed. Restore DB: $RestoreDatabase. Report: $ReportPath" }
if (-not $WorkRemoved) { throw "PG-9.3 protected work directory retained for investigation: $WorkDir. Report: $ReportPath" }
if ($Final.status -eq 'passed') {
    Write-Host 'PG-9.3 BACKUP/RESTORE AND RECOVERY ACCEPTANCE PASSED' -ForegroundColor Green
} else {
    Write-Warning 'PG-9.3 restore checks completed with review_required or blocked status; a controlled PostgreSQL restart drill and exact PG-6 file-exclusion identity may still be outstanding.'
}
Write-Host "Report: $ReportPath"
if ($Final.status -ne 'passed') { exit 2 }
