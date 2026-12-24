[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [ValidateRange(1, 65535)]
    [int]$PostgreSQLPort = 5432,
    [string]$PostgreSQLHost = '127.0.0.1',
    [string]$PostgreSQLBinDirectory = 'C:\Program Files\PostgreSQL\18\bin',
    [switch]$SkipOfflineRegression,
    [switch]$SkipDatabaseLoginCheck
)

# PG-7 host diagnostics. This script is intentionally non-migrating:
# it runs offline tests, checks host prerequisites, and performs SELECT-only
# PostgreSQL login checks. It never runs Apply, changes schema, edits SQLite,
# copies keys, or releases the PG-7 startup guard.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$ReportDirectory = if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    $null
} else {
    Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
}
$StagingDirectory = if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    $null
} else {
    Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}

$Results = New-Object System.Collections.Generic.List[object]
$script:FailureCount = 0
$script:PendingCount = 0

function Add-CheckResult {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][ValidateSet('PASS', 'FAIL', 'PENDING', 'SKIPPED')][string]$Status,
        [Parameter(Mandatory)][string]$Detail
    )
    $script:Results.Add([pscustomobject]@{
        Check = $Name
        Status = $Status
        Detail = $Detail
    }) | Out-Null
    if ($Status -eq 'FAIL') { $script:FailureCount++ }
    if ($Status -eq 'PENDING') { $script:PendingCount++ }
    $colour = switch ($Status) {
        'PASS' { 'Green' }
        'FAIL' { 'Red' }
        'PENDING' { 'Yellow' }
        default { 'DarkGray' }
    }
    Write-Host ('[{0,-7}] {1}: {2}' -f $Status, $Name, $Detail) -ForegroundColor $colour
}

function Find-PostgreSQLTool {
    param([Parameter(Mandatory)][string]$Name)
    $Candidate = Join-Path $PostgreSQLBinDirectory ($Name + '.exe')
    if (Test-Path -LiteralPath $Candidate -PathType Leaf) { return $Candidate }
    $Command = Get-Command ($Name + '.exe') -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($Command) { return $Command.Source }
    return $null
}

function Get-LatestJsonReport {
    param([Parameter(Mandatory)][string]$Pattern)
    if ([string]::IsNullOrWhiteSpace($ReportDirectory) -or
        -not (Test-Path -LiteralPath $ReportDirectory -PathType Container)) {
        return $null
    }
    return Get-ChildItem -LiteralPath $ReportDirectory -Filter $Pattern -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
}


function Get-JsonPropertyValue {
    param(
        [AllowNull()][object]$Object,
        [Parameter(Mandatory)][string]$PropertyName
    )
    if ($null -eq $Object) { return $null }
    $Property = $Object.PSObject.Properties[$PropertyName]
    if ($null -eq $Property) { return $null }
    return $Property.Value
}

function Test-ReportStatus {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Pattern,
        [Parameter(Mandatory)][string[]]$AcceptedStatuses,
        [string]$ExpectedPhase,
        [string]$ExpectedMode,
        [switch]$RequireAuditChainVerified,
        [switch]$RequireStartupReleased,
        [switch]$RequireSchema0003
    )
    $File = Get-LatestJsonReport -Pattern $Pattern
    if (-not $File) {
        Add-CheckResult -Name $Name -Status 'PENDING' -Detail ('No matching report found: ' + $Pattern)
        return
    }
    try {
        $Payload = Get-Content -LiteralPath $File.FullName -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        Add-CheckResult -Name $Name -Status 'FAIL' -Detail ('Report is not valid JSON: ' + $File.Name)
        return
    }

    $Issues = New-Object System.Collections.Generic.List[string]
    $ActualPhase = [string](Get-JsonPropertyValue -Object $Payload -PropertyName 'phase')
    $ActualMode = [string](Get-JsonPropertyValue -Object $Payload -PropertyName 'mode')
    $ActualStatus = [string](Get-JsonPropertyValue -Object $Payload -PropertyName 'status')
    if ($ExpectedPhase -and $ActualPhase -ne $ExpectedPhase) {
        $Issues.Add('phase mismatch') | Out-Null
    }
    if ($ExpectedMode -and $ActualMode -ne $ExpectedMode) {
        $Issues.Add('mode mismatch') | Out-Null
    }
    $TargetDatabase = $null
    if ($Payload.PSObject.Properties['target'] -and $null -ne $Payload.target -and
        $Payload.target.PSObject.Properties['database']) {
        $TargetDatabase = [string]$Payload.target.database
    }
    if ($TargetDatabase -and $TargetDatabase -ne $PostgreSQLDatabase) {
        $Issues.Add('database target mismatch') | Out-Null
    }
    if ($ActualStatus -notin $AcceptedStatuses) {
        $Issues.Add(('status=' + $ActualStatus)) | Out-Null
    }
    if ($RequireAuditChainVerified) {
        $AuditChainStatus = $null
        if ($Payload.PSObject.Properties['audit_chain'] -and $null -ne $Payload.audit_chain -and
            $Payload.audit_chain.PSObject.Properties['status']) {
            $AuditChainStatus = [string]$Payload.audit_chain.status
        }
        if ($AuditChainStatus -ne 'verified') { $Issues.Add('audit chain is not verified') | Out-Null }
    }
    if ($RequireStartupReleased) {
        $StartupReleased = $false
        if ($Payload.PSObject.Properties['startup_guard'] -and $null -ne $Payload.startup_guard -and
            $Payload.startup_guard.PSObject.Properties['released']) {
            $StartupReleased = ($Payload.startup_guard.released -eq $true)
        }
        if (-not $StartupReleased) { $Issues.Add('signed startup release is not recorded') | Out-Null }
    }
    if ($RequireSchema0003) {
        $SchemaVersion = $null
        if ($Payload.PSObject.Properties['schema_migrations'] -and $null -ne $Payload.schema_migrations -and
            $Payload.schema_migrations.PSObject.Properties['current_version']) {
            $SchemaVersion = [string]$Payload.schema_migrations.current_version
        }
        if ($SchemaVersion -ne '0003') { $Issues.Add('schema migration 0003 is not recorded') | Out-Null }
    }

    if ($Issues.Count -eq 0) {
        Add-CheckResult -Name $Name -Status 'PASS' -Detail ($File.Name + ' (' + $ActualStatus + ')')
    } else {
        Add-CheckResult -Name $Name -Status 'FAIL' -Detail ($File.Name + ': ' + ($Issues -join ', '))
    }
}

function Test-PostgreSQLLogin {
    param(
        [Parameter(Mandatory)][string]$RoleName,
        [Parameter(Mandatory)][string]$PsqlPath
    )
    $Credential = $null
    $PreviousPassword = [Environment]::GetEnvironmentVariable('PGPASSWORD', 'Process')
    $PreviousTimeout = [Environment]::GetEnvironmentVariable('PGCONNECT_TIMEOUT', 'Process')
    try {
        $Credential = Get-XacionaProtectedCredential -RoleName $RoleName
        if ([string]::IsNullOrWhiteSpace($Credential.PlainText)) {
            throw 'Protected credential decrypted to an empty value.'
        }
        [Environment]::SetEnvironmentVariable('PGPASSWORD', [string]$Credential.PlainText, 'Process')
        [Environment]::SetEnvironmentVariable('PGCONNECT_TIMEOUT', '5', 'Process')

        # A single SELECT is used to authenticate the role and identify the
        # connected database. No DDL/DML is issued by this check.
        $Sql = "SELECT current_database() || '|' || current_user || '|' || current_setting('server_version');"
        $Output = @(& $PsqlPath -X -q -A -t -w -v ON_ERROR_STOP=1 `
            -h $PostgreSQLHost -p ([string]$PostgreSQLPort) -U $RoleName `
            -d $PostgreSQLDatabase -c $Sql 2>&1)
        $ExitCode = $LASTEXITCODE
        if ($ExitCode -ne 0) {
            $SafeDetail = ($Output | ForEach-Object { [string]$_ } | Where-Object { $_.Trim() } | Select-Object -Last 1)
            if ([string]::IsNullOrWhiteSpace($SafeDetail)) { $SafeDetail = 'psql returned exit code ' + $ExitCode }
            throw ('PostgreSQL rejected the role connection: ' + $SafeDetail)
        }
        $Line = ($Output | ForEach-Object { [string]$_ } | Where-Object { $_.Trim() } | Select-Object -Last 1)
        $Parts = ([string]$Line).Split('|')
        if ($Parts.Count -ne 3) { throw 'psql connected but returned an unexpected identity result.' }
        if ($Parts[0] -ne $PostgreSQLDatabase -or $Parts[1] -ne $RoleName) {
            throw ('Connected identity mismatch: database=' + $Parts[0] + ', role=' + $Parts[1])
        }
        if ($Parts[2] -notmatch '^18\.') {
            throw ('Expected PostgreSQL 18; server reported ' + $Parts[2])
        }
        Add-CheckResult -Name ($RoleName + ' login') -Status 'PASS' -Detail ('Authenticated to ' + $Parts[0] + ' as ' + $Parts[1] + ' on PostgreSQL ' + $Parts[2] + ' (SELECT only)')
    }
    catch {
        Add-CheckResult -Name ($RoleName + ' login') -Status 'FAIL' -Detail $_.Exception.Message
    }
    finally {
        [Environment]::SetEnvironmentVariable('PGPASSWORD', $PreviousPassword, 'Process')
        [Environment]::SetEnvironmentVariable('PGCONNECT_TIMEOUT', $PreviousTimeout, 'Process')
        if ($Credential -and $Credential.SecureString) { $Credential.SecureString.Dispose() }
        if ($Credential) { $Credential.PlainText = $null }
    }
}

Write-Host ''
Write-Host 'XACIONA PG-7 HOST CHECKS' -ForegroundColor Cyan
Write-Host ('Project:  ' + $ProjectRoot)
Write-Host ('Database: ' + $PostgreSQLDatabase)
Write-Host ('Server:   ' + $PostgreSQLHost + ':' + $PostgreSQLPort)
Write-Host 'Safety:   Offline tests + read-only host checks; no migration or database writes.' -ForegroundColor DarkCyan
Write-Host ''

if (-not (Test-Path -LiteralPath $ProjectRoot -PathType Container)) {
    Add-CheckResult -Name 'Project root' -Status 'FAIL' -Detail 'Could not resolve the XACIONA project root.'
} else {
    Add-CheckResult -Name 'Project root' -Status 'PASS' -Detail $ProjectRoot
}

$RequiredFiles = @(
    'scripts\database\windows\PG7-Run-AllRegressionTests.ps1',
    'scripts\database\windows\PG7-Run-RateLimitMigration.ps1',
    'scripts\database\windows\PG7-Run-RecoveryMigration.ps1',
    'scripts\database\windows\PG7-Run-AuditMigration.ps1',
    'scripts\database\windows\PG7-Run-Hardening.ps1',
    'scripts\database\windows\PG7-Run-RuntimeAcceptance.ps1',
    'scripts\database\windows\PG7-Run-IntegrityAcceptance.ps1',
    'scripts\database\windows\PG7-Run-BackupRestoreAcceptance.ps1',
    'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1',
    'scripts\database\pg7_rate_limit.py',
    'scripts\database\pg7_recovery.py',
    'scripts\database\pg7_audit.py',
    'scripts\database\pg7_hardening.py',
    'scripts\database\pg7_runtime_acceptance.py',
    'scripts\database\pg7_integrity.py',
    'tools\database_migration\pg7_rate_limit.py',
    'tools\database_migration\pg7_recovery.py',
    'tools\database_migration\pg7_audit.py',
    'tools\database_migration\pg7_hardening.py',
    'tools\database_migration\pg7_runtime_acceptance.py',
    'tools\database_migration\pg7_integrity.py'
)
$MissingFiles = @()
foreach ($RelativePath in $RequiredFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot $RelativePath) -PathType Leaf)) {
        $MissingFiles += $RelativePath
    }
}
if ($MissingFiles.Count -eq 0) {
    Add-CheckResult -Name 'PG-7 project files' -Status 'PASS' -Detail ($RequiredFiles.Count.ToString() + ' required entrypoints/modules present')
} else {
    Add-CheckResult -Name 'PG-7 project files' -Status 'FAIL' -Detail ('Missing: ' + ($MissingFiles -join ', '))
}

if ($env:OS -ne 'Windows_NT') {
    Add-CheckResult -Name 'Windows host' -Status 'FAIL' -Detail 'PG-7 host runners require Windows and CurrentUser DPAPI.'
} else {
    Add-CheckResult -Name 'Windows host' -Status 'PASS' -Detail 'Windows host detected.'
}

$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Add-CheckResult -Name 'Project virtual environment' -Status 'FAIL' -Detail 'Missing .venv\Scripts\python.exe. Create the project venv and install requirements before testing.'
} else {
    $PythonVersion = @(& $Python --version 2>&1)
    if ($LASTEXITCODE -eq 0) {
        Add-CheckResult -Name 'Project virtual environment' -Status 'PASS' -Detail ([string]($PythonVersion -join ' '))
    } else {
        Add-CheckResult -Name 'Project virtual environment' -Status 'FAIL' -Detail 'The project virtual-environment Python could not start.'
    }
}

if ($SkipOfflineRegression) {
    Add-CheckResult -Name 'Offline PG-7 regression suite' -Status 'SKIPPED' -Detail 'Skipped by -SkipOfflineRegression.'
} elseif (Test-Path -LiteralPath $Python -PathType Leaf) {
    $RegressionRunner = Join-Path $ProjectRoot 'scripts\database\windows\PG7-Run-AllRegressionTests.ps1'
    try {
        Push-Location $ProjectRoot
        try {
            & $RegressionRunner -IncludeApplicationSecurityRegression
        }
        finally {
            Pop-Location
        }
        Add-CheckResult -Name 'Offline PG-7 regression suite' -Status 'PASS' -Detail 'The repository PG-7/application-security regression runner completed successfully.'
    }
    catch {
        Add-CheckResult -Name 'Offline PG-7 regression suite' -Status 'FAIL' -Detail $_.Exception.Message
    }
} else {
    Add-CheckResult -Name 'Offline PG-7 regression suite' -Status 'PENDING' -Detail 'Cannot run tests until the project virtual environment is available.'
}

$PgIsReady = Find-PostgreSQLTool -Name 'pg_isready'
$Psql = Find-PostgreSQLTool -Name 'psql'
$PgDump = Find-PostgreSQLTool -Name 'pg_dump'
$PgRestore = Find-PostgreSQLTool -Name 'pg_restore'
foreach ($Tool in @(
    [pscustomobject]@{ Name = 'pg_isready'; Path = $PgIsReady },
    [pscustomobject]@{ Name = 'psql'; Path = $Psql },
    [pscustomobject]@{ Name = 'pg_dump'; Path = $PgDump },
    [pscustomobject]@{ Name = 'pg_restore'; Path = $PgRestore }
)) {
    if ($Tool.Path) {
        Add-CheckResult -Name ('PostgreSQL tool ' + $Tool.Name) -Status 'PASS' -Detail $Tool.Path
    } else {
        Add-CheckResult -Name ('PostgreSQL tool ' + $Tool.Name) -Status 'PENDING' -Detail ('Not found in ' + $PostgreSQLBinDirectory + ' or PATH.')
    }
}

if ($PgIsReady) {
    $ReadyOutput = @(& $PgIsReady -h $PostgreSQLHost -p ([string]$PostgreSQLPort) -d $PostgreSQLDatabase -t 3 2>&1)
    $ReadyExit = $LASTEXITCODE
    if ($ReadyExit -eq 0) {
        Add-CheckResult -Name 'PostgreSQL listener' -Status 'PASS' -Detail ('pg_isready reports accepting connections on ' + $PostgreSQLHost + ':' + $PostgreSQLPort)
    } else {
        Add-CheckResult -Name 'PostgreSQL listener' -Status 'FAIL' -Detail (($ReadyOutput -join ' ').Trim() + ' (exit ' + $ReadyExit + ')')
    }
} else {
    Add-CheckResult -Name 'PostgreSQL listener' -Status 'PENDING' -Detail 'Cannot check readiness without pg_isready.exe.'
}

if ($SkipDatabaseLoginCheck) {
    Add-CheckResult -Name 'PostgreSQL role logins' -Status 'SKIPPED' -Detail 'Skipped by -SkipDatabaseLoginCheck.'
} elseif (-not $Psql) {
    Add-CheckResult -Name 'PostgreSQL role logins' -Status 'PENDING' -Detail 'psql.exe is required for read-only role authentication checks.'
} elseif ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    Add-CheckResult -Name 'PostgreSQL role logins' -Status 'PENDING' -Detail 'CurrentUser DPAPI credential storage is unavailable.'
} else {
    $CredentialDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\Secrets'
    $CredentialModule = Join-Path $ProjectRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
    $AppCredentialFile = Join-Path $CredentialDirectory 'postgresql-xaciona-app.dpapi'
    $MigratorCredentialFile = Join-Path $CredentialDirectory 'postgresql-xaciona-migrator.dpapi'
    if (-not (Test-Path -LiteralPath $CredentialModule -PathType Leaf) -or
        -not (Test-Path -LiteralPath $AppCredentialFile -PathType Leaf) -or
        -not (Test-Path -LiteralPath $MigratorCredentialFile -PathType Leaf)) {
        Add-CheckResult -Name 'PostgreSQL role logins' -Status 'PENDING' -Detail 'The credential module or both CurrentUser DPAPI role files are not present; no password reset or credential creation was attempted.'
    } else {
        try {
            Import-Module -Name $CredentialModule -Force -DisableNameChecking -ErrorAction Stop
            Test-PostgreSQLLogin -RoleName 'xaciona_migrator' -PsqlPath $Psql
            Test-PostgreSQLLogin -RoleName 'xaciona_app' -PsqlPath $Psql
        }
        catch {
            Add-CheckResult -Name 'PostgreSQL role logins' -Status 'FAIL' -Detail ('Could not load the protected credential helper: ' + $_.Exception.Message)
        }
    }
}

if ($ReportDirectory -and (Test-Path -LiteralPath $ReportDirectory -PathType Container)) {
    Add-CheckResult -Name 'PG-7 report directory' -Status 'PASS' -Detail $ReportDirectory
} else {
    Add-CheckResult -Name 'PG-7 report directory' -Status 'PENDING' -Detail 'Expected reports directory does not exist yet under %LOCALAPPDATA%\XACIONA\PG7-Reports.'
}

if ($StagingDirectory -and (Test-Path -LiteralPath $StagingDirectory -PathType Container)) {
    Add-CheckResult -Name 'PG-7 staging directory' -Status 'PASS' -Detail $StagingDirectory
    foreach ($KeyName in @('audit.key', 'rate_limit.key', 'totp.key', '.xaciona-pg7-staging', '.xaciona-pg7-audit-chain-import-pending')) {
        $KeyPath = Join-Path $StagingDirectory $KeyName
        if (Test-Path -LiteralPath $KeyPath -PathType Leaf) {
            Add-CheckResult -Name ('Staging file ' + $KeyName) -Status 'PASS' -Detail 'Present (contents not read or displayed).'
        } else {
            Add-CheckResult -Name ('Staging file ' + $KeyName) -Status 'PENDING' -Detail 'Required staging file is not present.'
        }
    }
    $ReadyMarker = Join-Path $StagingDirectory '.xaciona-pg7-audit-chain-ready'
    if (Test-Path -LiteralPath $ReadyMarker -PathType Leaf) {
        Add-CheckResult -Name 'PG-7.5 startup marker' -Status 'PASS' -Detail 'Signed startup marker file exists; its signature is validated by the application startup guard.'
    } else {
        Add-CheckResult -Name 'PG-7.5 startup marker' -Status 'PENDING' -Detail 'Marker is not present; this is expected until PG-7.5 VerifyOnly release succeeds.'
    }
} else {
    Add-CheckResult -Name 'PG-7 staging directory' -Status 'PENDING' -Detail 'Protected staging directory not found; key checks were not run.'
}

# Validate host-generated prerequisite reports and completed phase reports.
Test-ReportStatus -Name 'PG-7.1 security preflight' -Pattern 'PG71-security-preflight-*.json' `
    -AcceptedStatuses @('ready_for_pg7_2', 'ready_for_pg7_2_with_warnings') -ExpectedPhase 'PG-7.1'
Test-ReportStatus -Name 'PG-7.2 marker continuity Apply' -Pattern 'PG72-key-continuity-apply-*.json' `
    -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.2' -ExpectedMode 'apply'
Test-ReportStatus -Name 'PG-7.2 staging key provisioning Apply' -Pattern 'PG72-key-provision-apply-*.json' `
    -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.2-key-provisioning' -ExpectedMode 'apply'
Test-ReportStatus -Name 'PG-7.2 staging key provisioning VerifyOnly' -Pattern 'PG72-key-provision-verify-only-*.json' `
    -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.2-key-provisioning' -ExpectedMode 'verify_only'

Test-ReportStatus -Name 'PG-7.3 Apply' -Pattern 'PG73-rate-limit-apply-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.3' -ExpectedMode 'apply'
Test-ReportStatus -Name 'PG-7.3 VerifyOnly' -Pattern 'PG73-rate-limit-verify_only-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.3' -ExpectedMode 'verify_only'
Test-ReportStatus -Name 'PG-7.4 Apply' -Pattern 'PG74-recovery-apply-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.4' -ExpectedMode 'apply'
Test-ReportStatus -Name 'PG-7.4 VerifyOnly' -Pattern 'PG74-recovery-verify_only-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.4' -ExpectedMode 'verify_only'
Test-ReportStatus -Name 'PG-7.5 Apply' -Pattern 'PG75-audit-apply-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.5' -ExpectedMode 'apply'
Test-ReportStatus -Name 'PG-7.5 VerifyOnly + startup release' -Pattern 'PG75-audit-verify_only-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.5' -ExpectedMode 'verify_only' -RequireAuditChainVerified -RequireStartupReleased
Test-ReportStatus -Name 'PG-7.6 Apply' -Pattern 'PG76-hardening-apply-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.6' -ExpectedMode 'apply'
Test-ReportStatus -Name 'PG-7.6 VerifyOnly / schema 0003' -Pattern 'PG76-hardening-verify_only-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.6' -ExpectedMode 'verify_only' -RequireSchema0003
Test-ReportStatus -Name 'PG-7.7 runtime acceptance' -Pattern 'PG77-runtime-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.7' -ExpectedMode 'runtime_acceptance'
Test-ReportStatus -Name 'PG-7.8 concurrency acceptance' -Pattern 'PG78-concurrency-*.json' -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.8' -ExpectedMode 'concurrency_acceptance'
Test-ReportStatus -Name 'PG-7.8 backup/restore acceptance' -Pattern 'PG78-backup-restore-*.json' `
    -AcceptedStatuses @('passed') -ExpectedPhase 'PG-7.8' -ExpectedMode 'backup_restore_acceptance'

Write-Host ''
Write-Host 'PG-7 HOST CHECK SUMMARY' -ForegroundColor Cyan
$Results | Format-Table -AutoSize -Wrap
Write-Host ('Passed: {0} | Failed: {1} | Pending: {2} | Skipped: {3}' -f `
    @($Results | Where-Object { $_.Status -eq 'PASS' }).Count,
    @($Results | Where-Object { $_.Status -eq 'FAIL' }).Count,
    @($Results | Where-Object { $_.Status -eq 'PENDING' }).Count,
    @($Results | Where-Object { $_.Status -eq 'SKIPPED' }).Count)

Write-Host ''
if ($script:FailureCount -gt 0) {
    Write-Host 'RESULT: FAILED — fix the failed checks above before running any migration phase.' -ForegroundColor Red
    exit 1
}
if ($script:PendingCount -gt 0) {
    Write-Host 'RESULT: NOT YET ACCEPTED — offline checks may pass, but host prerequisites and/or PG-7 staging acceptance reports are still missing.' -ForegroundColor Yellow
    Write-Host 'No database migrations were executed by this diagnostic script.' -ForegroundColor Yellow
    exit 2
}
Write-Host 'RESULT: PG-7 HOST ACCEPTANCE EVIDENCE PRESENT — review the individual reports before proceeding to PG-10.' -ForegroundColor Green
Write-Host 'No production cutover was authorized.' -ForegroundColor Green
exit 0
