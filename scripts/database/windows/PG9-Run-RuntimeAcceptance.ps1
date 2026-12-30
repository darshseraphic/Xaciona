[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_test$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$ReportPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.2 requires Windows and the existing CurrentUser DPAPI credential store.'
}
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$Manifest = Join-Path $PSScriptRoot 'Xaciona.PostgreSQLCredentials.psd1'
$MigrationFile = Join-Path $Root 'app\database\backends\postgresql_migrations.py'
$AdminSql = Join-Path $Root 'app\database\backends\postgresql_pg9_admin_migration_sql.py'
$DeleteSql = Join-Path $Root 'app\database\backends\postgresql_pg92_delete_migration_sql.py'
$MemberSecuritySql = Join-Path $Root 'app\database\backends\postgresql_pg92_member_security_sql.py'
$MemberDeleteSql = Join-Path $Root 'app\database\backends\postgresql_pg92_member_delete_cleanup_sql.py'
$MigrationPreparationScript = Join-Path $Root 'scripts\database\pg92_prepare_runtime_clone.py'
foreach ($Path in @($Python, $Manifest, $MigrationFile, $AdminSql, $DeleteSql, $MemberSecuritySql, $MemberDeleteSql, $MigrationPreparationScript)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PG-9.2 required file missing: $Path" }
}
if (-not (Select-String -LiteralPath $MigrationFile -Pattern 'version\s*=\s*["'']0005["'']' -Quiet) -or
    -not (Select-String -LiteralPath $MigrationFile -Pattern 'version\s*=\s*["'']0006["'']' -Quiet)) {
    throw 'The installed application source does not register PostgreSQL migrations 0005 and 0006.'
}
if (-not (Select-String -LiteralPath $AdminSql -Pattern 'PG9_ADMIN_ACCOUNT_OPERATIONS_SQL' -Quiet)) {
    throw 'The scoped PG-9.1 administrator operation definitions are missing.'
}
if (-not (Select-String -LiteralPath $MigrationFile -Pattern 'version\s*=\s*["'']0007["'']' -Quiet)) {
    throw 'The installed application source does not register PostgreSQL migration 0007.'
}
if (-not (Select-String -LiteralPath $DeleteSql -Pattern 'PG92_SCOPED_ACCOUNT_DELETION_SQL' -Quiet)) {
    throw 'The PG-9.2 scoped account-deletion migration SQL definition is missing.'
}
if (-not (Select-String -LiteralPath $MemberSecuritySql -Pattern 'PG92_MEMBER_SECURITY_SQL' -Quiet)) {
    throw 'The PG-9.2 member-security migration SQL definition is missing.'
}
if (-not (Select-String -LiteralPath $MigrationFile -Pattern 'version\s*=\s*["'']0008["'']' -Quiet) -or
    -not (Select-String -LiteralPath $MemberDeleteSql -Pattern 'PG92_MEMBER_DELETE_CLEANUP_SQL' -Quiet)) {
    throw 'The PG-9.2 scoped member-account cleanup migration 0008 is missing.'
}

$ReportDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
New-Item -ItemType Directory -Path $ReportDirectory -Force | Out-Null
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 12)
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $ReportPath = Join-Path $ReportDirectory "PG92-runtime-$Stamp-$RunId.json"
} else { $ReportPath = [IO.Path]::GetFullPath($ReportPath) }
$WorkDir = Join-Path $ReportDirectory "PG92-work-$RunId"
New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null
$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$AllowedSids = @($CurrentSid.Value,'S-1-5-18','S-1-5-32-544')
$Acl = Get-Acl -LiteralPath $WorkDir
$Acl.SetAccessRuleProtection($true,$false)
$Acl.SetOwner($CurrentSid)
$Inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
foreach ($SidText in $AllowedSids) {
    $Sid = New-Object System.Security.Principal.SecurityIdentifier($SidText)
    $Rule = New-Object System.Security.AccessControl.FileSystemAccessRule($Sid,[System.Security.AccessControl.FileSystemRights]::FullControl,$Inheritance,[System.Security.AccessControl.PropagationFlags]::None,[System.Security.AccessControl.AccessControlType]::Allow)
    $Acl.SetAccessRule($Rule)
}
Set-Acl -LiteralPath $WorkDir -AclObject $Acl
$TempRoot = Join-Path $WorkDir 'temp'
New-Item -ItemType Directory -Path $TempRoot -Force | Out-Null
$AppDataRoot = Join-Path $WorkDir 'app-data'
New-Item -ItemType Directory -Path $AppDataRoot -Force | Out-Null

$Bin = 'C:\Program Files\PostgreSQL\18\bin'
$PgDump = Join-Path $Bin 'pg_dump.exe'
$PgRestore = Join-Path $Bin 'pg_restore.exe'
$CreateDb = Join-Path $Bin 'createdb.exe'
$DropDb = Join-Path $Bin 'dropdb.exe'
$PgIsReady = Join-Path $Bin 'pg_isready.exe'
$Psql = Join-Path $Bin 'psql.exe'
foreach ($Path in @($PgDump, $PgRestore, $CreateDb, $DropDb, $PgIsReady, $Psql)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "PostgreSQL 18 utility missing: $Path" }
}

$Pg91Reports = @(Get-ChildItem -LiteralPath $ReportDirectory -Filter 'PG91-cross-system-*.json' -File | Sort-Object LastWriteTime -Descending)
if ($Pg91Reports.Count -eq 0) { throw 'A passed PG-9.1 cross-system report is required before PG-9.2.' }
$Pg91 = Get-Content -LiteralPath $Pg91Reports[0].FullName -Raw | ConvertFrom-Json
$Pg91ActualDatabase = [string]$Pg91.checks.postgresql_staging.target.database
$Pg91RequestedDatabase = [string]$Pg91.target_database_requested
if (
    $Pg91.phase -ne 'PG-9.1' -or
    $Pg91.status -ne 'passed' -or
    $Pg91ActualDatabase -ne $PostgreSQLDatabase -or
    (-not [string]::IsNullOrWhiteSpace($Pg91RequestedDatabase) -and $Pg91RequestedDatabase -ne $PostgreSQLDatabase)
) {
    throw 'The latest PG-9.1 report is not passed for the requested source staging database.'
}
$PgLedger = $Pg91.checks.postgresql_staging.migration_ledger
if ($PgLedger.current_version -ne '0005' -or @($PgLedger.missing_versions).Count -ne 0 -or $PgLedger.status -ne 'passed') {
    throw 'PG-9.1 evidence does not confirm migration 0005 is current with no pending migrations.'
}
if ($Pg91.checks.postgresql_staging.administrator_account_permissions.status -ne 'passed') {
    throw 'PG-9.1 evidence does not confirm scoped administrator permissions.'
}

Import-Module $Manifest -Force -DisableNameChecking
$PostgresCredential = $null
$AppCredential = $null
$MigratorCredential = $null
$Created = $false
$Dropped = $false
$TestExit = 99
$Passed = 0
$Failures = 0
$Errors = 0
$Skipped = 0
$Log = Join-Path $WorkDir 'pytest.log'
$JUnit = Join-Path $WorkDir 'pytest.xml'
$GapReport = Join-Path $WorkDir 'known-runtime-gaps.json'
$MigrationPreparationReport = Join-Path $WorkDir 'migration-preparation.json'
$MigrationPreparationStdout = Join-Path $WorkDir 'migration-preparation.stdout.log'
$MigrationPreparationStderr = Join-Path $WorkDir 'migration-preparation.stderr.log'
$SchemaDump = Join-Path $WorkDir 'xaciona-schema-only.dump'
$LedgerDump = Join-Path $WorkDir 'migration-ledger.dump'
$RuntimeDatabase = 'xaciona_pg92_runtime_' + $RunId.Substring(0, 12) + '_test'
$OldPassword = [Environment]::GetEnvironmentVariable('PGPASSWORD', 'Process')
$EnvNames = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','XACIONA_DB_POOL_MIN','XACIONA_DB_POOL_MAX','XACIONA_DB_POOL_TIMEOUT','XACIONACHAT_DATA','XACIONA_SETUP_TOKEN','XACIONA_SETUP_ALLOW_REMOTE','XACIONA_DISABLE_BACKGROUND_MAINTENANCE','XACIONA_PG92_MIGRATOR_PASSWORD','XACIONA_PG92_GAP_REPORT','PYTHONPATH','TEMP','TMP')
$OldEnv = @{}
foreach ($Name in $EnvNames) { $OldEnv[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process') }
$Report = $null
$MigrationPreparation = $null
try {
    & $PgIsReady -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }
    $PostgresCredential = Get-XacionaProtectedCredential -RoleName 'postgres'
    $AppCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    $MigratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $PostgresCredential.PlainText, 'Process')

    # Fail closed if the generated disposable name somehow already exists.
    $Existing = & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=postgres --no-align --tuples-only --command "SELECT 1 FROM pg_database WHERE datname='$RuntimeDatabase'"
    if ($LASTEXITCODE -ne 0) { throw 'Could not query PostgreSQL database catalog.' }
    if (($Existing | Out-String).Trim() -eq '1') { throw 'Generated PG-9.2 disposable database unexpectedly already exists; refusing to replace it.' }

    & $PgDump --host=127.0.0.1 --port=5432 --username=postgres --format=custom --schema-only --schema=xaciona --file=$SchemaDump $PostgreSQLDatabase
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $SchemaDump -PathType Leaf)) { throw 'Could not create the PG-9.2 schema-only staging snapshot.' }
    & $PgDump --host=127.0.0.1 --port=5432 --username=postgres --format=custom --data-only --table=xaciona.xaciona_schema_migrations --file=$LedgerDump $PostgreSQLDatabase
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $LedgerDump -PathType Leaf)) { throw 'Could not export the immutable PostgreSQL migration ledger.' }

    & $CreateDb --host=127.0.0.1 --port=5432 --username=postgres --owner=xaciona_owner --template=template0 $RuntimeDatabase
    if ($LASTEXITCODE -ne 0) { throw 'Could not create isolated PG-9.2 runtime database.' }
    $Created = $true
    & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=postgres --no-align --tuples-only --command "GRANT CONNECT ON DATABASE `"$RuntimeDatabase`" TO xaciona_app, xaciona_migrator, xaciona_owner"
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant CONNECT on the disposable runtime database.' }
    & $PgRestore --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RuntimeDatabase --role=xaciona_owner --exit-on-error --single-transaction --no-owner --schema-only $SchemaDump
    if ($LASTEXITCODE -ne 0) { throw 'Could not restore schema into the PG-9.2 disposable runtime database.' }
    & $PgRestore --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RuntimeDatabase --role=xaciona_owner --exit-on-error --single-transaction --no-owner --data-only $LedgerDump
    if ($LASTEXITCODE -ne 0) { throw 'Could not restore the migration ledger into the PG-9.2 disposable runtime database.' }

    # The live staging database is expected to be at 0006. Its schema and
    # ledger are copied read-only; only pending migrations 0007 and 0008 are
    # applied to this generated clone by the narrowly scoped migrator helper.
    $BaselineLedger = & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RuntimeDatabase --no-align --tuples-only --command "SELECT version FROM xaciona.xaciona_schema_migrations ORDER BY version"
    if ($LASTEXITCODE -ne 0 -or ($BaselineLedger -join ',') -ne '0001,0002,0003,0004,0005,0006') {
        throw ('Disposable runtime clone must begin at the exact live staging baseline 0001-0006; observed: ' + ($BaselineLedger -join ','))
    }
    $InitialRows = & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RuntimeDatabase --no-align --tuples-only --command "SELECT (SELECT count(*) FROM xaciona.users),(SELECT count(*) FROM xaciona.groups),(SELECT count(*) FROM xaciona.messages),(SELECT count(*) FROM xaciona.security_audit_events)"
    if ($LASTEXITCODE -ne 0 -or ($InitialRows -join '').Trim() -ne '0|0|0|0') { throw 'The PG-9.2 clone is not empty of application rows; refusing to run destructive integration fixtures.' }

    $PythonPath = "$Root;$Root\src"
    $MigrationEnv = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432'
        XACIONA_DB_NAME=$RuntimeDatabase; XACIONA_DB_USER='xaciona_migrator'; XACIONA_DB_PASSWORD=$MigratorCredential.PlainText
        XACIONACHAT_DATA=$AppDataRoot; PYTHONPATH=$PythonPath
    }
    foreach ($Entry in $MigrationEnv.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }

    $MigrationArgumentLine = '"' + $MigrationPreparationScript + '" --report "' + $MigrationPreparationReport + '"'
    $MigrationProcess = Start-Process `
        -FilePath $Python `
        -ArgumentList $MigrationArgumentLine `
        -WorkingDirectory $Root `
        -NoNewWindow `
        -Wait `
        -PassThru `
        -RedirectStandardOutput $MigrationPreparationStdout `
        -RedirectStandardError $MigrationPreparationStderr
    if ([int]$MigrationProcess.ExitCode -ne 0) {
        $MigrationDiagnostic = ''
        if (Test-Path -LiteralPath $MigrationPreparationStdout -PathType Leaf) { $MigrationDiagnostic += [IO.File]::ReadAllText($MigrationPreparationStdout) }
        if (Test-Path -LiteralPath $MigrationPreparationStderr -PathType Leaf) { $MigrationDiagnostic += "`r`n" + [IO.File]::ReadAllText($MigrationPreparationStderr) }
        throw ('PG-9.2 disposable-clone migration preparation failed. ' + $MigrationDiagnostic.Trim())
    }
    if (-not (Test-Path -LiteralPath $MigrationPreparationReport -PathType Leaf)) { throw 'PG-9.2 migration preparation did not create its required report.' }
    $MigrationPreparation = Get-Content -LiteralPath $MigrationPreparationReport -Raw | ConvertFrom-Json
    $MigrationAppliedVersions = @($MigrationPreparation.migrations_applied | ForEach-Object { [string]$_.version })
    if ($MigrationPreparation.phase -ne 'PG-9.2' -or $MigrationPreparation.status -ne 'passed' -or
        $MigrationPreparation.baseline.current_version -ne '0006' -or
        ($MigrationPreparation.baseline.pending_versions -join ',') -ne '0007,0008' -or
        $MigrationPreparation.result.current_version -ne '0008' -or
        @($MigrationPreparation.result.pending_versions).Count -ne 0 -or
        ($MigrationAppliedVersions -join ',') -ne '0007,0008') {
        throw 'PG-9.2 migration preparation report does not prove the expected 0006-to-0008 transition.'
    }

    $LedgerDetails = & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RuntimeDatabase --no-align --tuples-only --command "SELECT version || ':' || name FROM xaciona.xaciona_schema_migrations ORDER BY version"
    $ExpectedLedgerDetails = '0001:postgresql_pg33_application_schema_baseline,0002:pg6_file_poll_workload_indexes,0003:pg7_security_audit_runtime_hardening,0004:pg7_authentication_runtime_privileges,0005:pg91_scoped_administrator_account_operations,0006:pg92_scoped_account_deletion_cleanup,0007:pg92_scoped_member_security_operations,0008:pg92_scoped_member_account_cleanup'
    if ($LASTEXITCODE -ne 0 -or ($LedgerDetails -join ',') -ne $ExpectedLedgerDetails) { throw 'Disposable runtime database does not contain the exact reviewed migration 0001-0008 sequence.' }
    $LedgerCheck = & $Psql --host=127.0.0.1 --port=5432 --username=postgres --dbname=$RuntimeDatabase --no-align --tuples-only --command "SELECT version FROM xaciona.xaciona_schema_migrations ORDER BY version"
    if ($LASTEXITCODE -ne 0 -or ($LedgerCheck -join ',') -ne '0001,0002,0003,0004,0005,0006,0007,0008') { throw 'Disposable runtime database does not contain the complete PG-9.2 migration ledger 0001-0008.' }

    $Values = @{
        XACIONA_DB_BACKEND='postgresql'; XACIONA_DB_HOST='127.0.0.1'; XACIONA_DB_PORT='5432'
        XACIONA_DB_NAME=$RuntimeDatabase; XACIONA_DB_USER='xaciona_app'; XACIONA_DB_PASSWORD=$AppCredential.PlainText
        XACIONA_DB_POOL_MIN='0'; XACIONA_DB_POOL_MAX='6'; XACIONA_DB_POOL_TIMEOUT='10'
        XACIONA_SETUP_TOKEN='pg92-disposable-test-bootstrap-token-32-bytes-minimum'
        XACIONA_SETUP_ALLOW_REMOTE='true'; XACIONA_DISABLE_BACKGROUND_MAINTENANCE='true'
        XACIONA_PG92_MIGRATOR_PASSWORD=$MigratorCredential.PlainText; XACIONA_PG92_GAP_REPORT=$GapReport
        TEMP=$TempRoot; TMP=$TempRoot; XACIONACHAT_DATA=$AppDataRoot; PYTHONPATH=$PythonPath
    }
    foreach ($Entry in $Values.GetEnumerator()) { [Environment]::SetEnvironmentVariable($Entry.Key, [string]$Entry.Value, 'Process') }

    Write-Host 'XACIONA PG-9.2 APPLICATION RUNTIME ACCEPTANCE' -ForegroundColor Cyan
    Write-Host "Source staging: $PostgreSQLDatabase"
    Write-Host "Disposable DB:  $RuntimeDatabase"
    Write-Host 'Role:           xaciona_app'
    Write-Host 'Mode:           read-only 0001-0006 staging clone, apply 0007-0008 as xaciona_migrator, then runtime tests as xaciona_app.'
    # The legacy shared admin fixture intentionally uses the SQLite browser
    # bootstrap path. PG-9.2 supplies its own migrator-seeded TOTP administrator
    # fixture and runs focused application tests only against this disposable DB.
    $TestFiles = @('tests\database\test_pg92_prepare_runtime_clone.py','tests\database\test_pg92_postgresql_runtime.py')
    $StdoutLog = Join-Path $WorkDir 'pytest.stdout.log'
    $StderrLog = Join-Path $WorkDir 'pytest.stderr.log'
    $QuotedTestFiles = @($TestFiles | ForEach-Object { '"' + $_ + '"' }) -join ' '
    $ArgumentLine = '-m pytest -q --junitxml="' + $JUnit + '" ' + $QuotedTestFiles

    $TestProcess = Start-Process `
        -FilePath $Python `
        -ArgumentList $ArgumentLine `
        -WorkingDirectory $Root `
        -NoNewWindow `
        -Wait `
        -PassThru `
        -RedirectStandardOutput $StdoutLog `
        -RedirectStandardError $StderrLog

    $TestExit = [int]$TestProcess.ExitCode

    $StdoutText = ''
    $StderrText = ''

    if (Test-Path -LiteralPath $StdoutLog -PathType Leaf) {
        $StdoutText = [IO.File]::ReadAllText($StdoutLog)
    }

    if (Test-Path -LiteralPath $StderrLog -PathType Leaf) {
        $StderrText = [IO.File]::ReadAllText($StderrLog)
    }

    $CombinedLog = $StdoutText

    if (-not [string]::IsNullOrWhiteSpace($StderrText)) {
        $CombinedLog += "`r`n--- STDERR (informational unless process exit code is nonzero) ---`r`n" + $StderrText
    }

    [IO.File]::WriteAllText(
        $Log,
        $CombinedLog,
        [Text.UTF8Encoding]::new($false)
    )

    if (-not [string]::IsNullOrWhiteSpace($StdoutText)) {
        Write-Host $StdoutText.TrimEnd()
    }

    if (-not [string]::IsNullOrWhiteSpace($StderrText)) {
        Write-Host $StderrText.TrimEnd() -ForegroundColor DarkYellow
    }
    if (Test-Path -LiteralPath $JUnit -PathType Leaf) {
        [xml]$Xml = Get-Content -LiteralPath $JUnit -Raw
        $Suites = @($Xml.SelectNodes('//testsuite'))
        if ($Suites.Count -gt 0) {
            $Total = [int](($Suites | Measure-Object -Property tests -Sum).Sum)
            $Failures = [int](($Suites | Measure-Object -Property failures -Sum).Sum)
            $Errors = [int](($Suites | Measure-Object -Property errors -Sum).Sum)
            $Skipped = [int](($Suites | Measure-Object -Property skipped -Sum).Sum)
            $Passed = [Math]::Max(0, $Total - $Failures - $Errors - $Skipped)
        }
    }
    $KnownGaps = @()
    if (Test-Path -LiteralPath $GapReport -PathType Leaf) {
        $GapData = Get-Content -LiteralPath $GapReport -Raw | ConvertFrom-Json
        $KnownGaps = @($GapData.known_runtime_gaps)
    }
    $Report = [ordered]@{
        report_version=1; phase='PG-9.2'; mode='disposable_postgresql_application_runtime'
        generated_at=(Get-Date).ToUniversalTime().ToString('o')
        status='pending_cleanup'
        source_staging_database=$PostgreSQLDatabase
        target=@{database=$RuntimeDatabase; host='127.0.0.1'; port=5432; role='xaciona_app'; classification='disposable_local_test_clone'}
        evidence=@{pg91_report=$Pg91Reports[0].Name; schema_dump_sha256=(Get-FileHash -LiteralPath $SchemaDump -Algorithm SHA256).Hash.ToLowerInvariant(); migration_ledger_dump_sha256=(Get-FileHash -LiteralPath $LedgerDump -Algorithm SHA256).Hash.ToLowerInvariant(); pg92_migration_preparation=$MigrationPreparation; migration_versions=@($LedgerCheck)}
        regression_tests=@{passed=$Passed; failures=$Failures; errors=$Errors; skipped=$Skipped; exit_code=$TestExit; scope=$TestFiles}
        known_runtime_gaps=$KnownGaps
        cleanup=@{disposable_database_created=$Created; disposable_database_removed=$false; temporary_files_removed=$false}
        safety=@{source_staging_database_modified=$false; sqlite_source_modified=$false; disposable_database_only_writes=$true; production_cutover_authorized=$false}
    }
}
catch {
    $SafeErrorType = $_.Exception.GetType().Name
    $SafeErrorMessage = [string]$_.Exception.Message

    foreach ($CredentialObject in @($PostgresCredential, $AppCredential, $MigratorCredential)) {
        if ($null -ne $CredentialObject -and $CredentialObject.PSObject.Properties['PlainText']) {
            $SecretText = [string]$CredentialObject.PlainText
            if (-not [string]::IsNullOrEmpty($SecretText)) {
                $SafeErrorMessage = $SafeErrorMessage.Replace($SecretText, '[REDACTED]')
            }
        }
    }

    $SafeErrorMessage = $SafeErrorMessage.Replace(
        'pg92-disposable-test-bootstrap-token-32-bytes-minimum',
        '[REDACTED]'
    )

    if ([string]::IsNullOrWhiteSpace($SafeErrorMessage)) {
        $SafeErrorMessage = 'PG-9.2 failed with an exception that had no message.'
    }
    $Report = [ordered]@{report_version=1; phase='PG-9.2'; mode='disposable_postgresql_application_runtime'; generated_at=(Get-Date).ToUniversalTime().ToString('o'); status='blocked'; error_type=$SafeErrorType; message=$SafeErrorMessage; known_runtime_gaps=@(); target=@{database=$RuntimeDatabase; classification='disposable_local_test_clone'}; cleanup=@{disposable_database_created=$Created; disposable_database_removed=$Dropped; temporary_files_removed=$false}; safety=@{source_staging_database_modified=$false; sqlite_source_modified=$false; production_cutover_authorized=$false}}
}
finally {
    if ($Created) {
        try {
            [Environment]::SetEnvironmentVariable('PGPASSWORD', $PostgresCredential.PlainText, 'Process')
            & $DropDb --host=127.0.0.1 --port=5432 --username=postgres --if-exists --force $RuntimeDatabase
            $Dropped = ($LASTEXITCODE -eq 0)
        } catch { $Dropped = $false }
    } else { $Dropped = $true }
    foreach ($Name in $EnvNames) { [Environment]::SetEnvironmentVariable($Name, $OldEnv[$Name], 'Process') }
    [Environment]::SetEnvironmentVariable('PGPASSWORD', $OldPassword, 'Process')
    if ($PostgresCredential -and $PostgresCredential.SecureString) { $PostgresCredential.SecureString.Dispose() }
    if ($PostgresCredential) { $PostgresCredential.PlainText = $null }
    if ($AppCredential -and $AppCredential.SecureString) { $AppCredential.SecureString.Dispose() }
    if ($AppCredential) { $AppCredential.PlainText = $null }
    if ($MigratorCredential -and $MigratorCredential.SecureString) { $MigratorCredential.SecureString.Dispose() }
    if ($MigratorCredential) { $MigratorCredential.PlainText = $null }
    if ($Dropped) {
        try { Remove-Item -LiteralPath $WorkDir -Recurse -Force -ErrorAction Stop } catch {}
    }
}
$WorkRemoved = -not (Test-Path -LiteralPath $WorkDir)
if ($Report) {
    $Report.cleanup.disposable_database_removed = $Dropped
    $Report.cleanup.temporary_files_removed = $WorkRemoved
    if ($TestExit -eq 0 -and $Failures -eq 0 -and $Errors -eq 0 -and $Dropped -and $WorkRemoved) {
        if (@($Report.known_runtime_gaps).Count -eq 0) { $Report.status = 'passed' }
        else { $Report.status = 'review_required' }
    } else {
        $Report.status = 'blocked'
    }
    $Report | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $ReportPath -Encoding UTF8
}
if (-not $Dropped) { throw "PG-9.2 disposable database cleanup failed; inspect the database $RuntimeDatabase and report $ReportPath" }
if (-not $WorkRemoved) { throw "PG-9.2 protected work directory retained for investigation: $WorkDir. Report: $ReportPath" }
if (-not $Report -or $Report.status -eq 'blocked') { throw "PG-9.2 runtime acceptance was blocked. Report: $ReportPath" }
if ($Report.status -eq 'passed') {
    Write-Host 'PG-9.2 APPLICATION RUNTIME ACCEPTANCE PASSED' -ForegroundColor Green
} else {
    Write-Warning 'PG-9.2 runtime tests completed; known restricted-user-column operations require a forward-only security remediation.'
}
Write-Host "Tests passed: $Passed"
Write-Host "Known runtime gaps: $(@($Report.known_runtime_gaps).Count)"
Write-Host "Disposable database removed: $Dropped"
Write-Host "Report: $ReportPath"
if ($Report.status -eq 'review_required') { exit 2 }
