<#
.SYNOPSIS
Runs the complete remaining PG-7.5 through PG-7.8 staging acceptance workflow.

.DESCRIPTION
This is a fail-closed orchestrator. It does not repeat PG-7.5 Apply (the audit
history is already imported); it reruns PG-7.5 VerifyOnly with -ReleaseStartup,
then performs PG-7.6 dry-run/apply/verify, PG-7.7 runtime acceptance, PG-7.8
concurrency acceptance, and PG-7.8 isolated backup/restore acceptance.

The script is intentionally limited to xaciona_pg42_* staging databases. It
never changes the SQLite source or authorizes production cutover. PG-7.7 and
PG-7.8 create synthetic test evidence; append-only audit evidence is retained.
#>
[CmdletBinding()]
param(
    [ValidatePattern('^xaciona_pg42_[a-z0-9_]+$')]
    [string]$PostgreSQLDatabase = 'xaciona_pg42_test',
    [string]$StagingDataDirectory,
    [ValidateRange(2, 32)]
    [int]$Workers = 8,
    [ValidateRange(2, 100)]
    [int]$EventsPerWorker = 10,
    [switch]$SkipOfflineRegression,
    [switch]$Execute
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not $Execute) {
    throw "This workflow performs PG-7.6 staging schema changes and PG-7.7/7.8 synthetic acceptance writes. Re-run with -Execute for the explicitly named staging database."
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'The full PG-7.5 to PG-7.8 workflow requires Windows and CurrentUser DPAPI credentials.'
}

$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
Set-Location -LiteralPath $Root
$Reports = Join-Path $env:LOCALAPPDATA 'XACIONA\PG7-Reports'
if (-not (Test-Path -LiteralPath $Reports -PathType Container)) {
    New-Item -ItemType Directory -Path $Reports -Force | Out-Null
}
if (-not $StagingDataDirectory) {
    $StagingDataDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG6-Staging-Storage'
}
$StagingDataDirectory = [IO.Path]::GetFullPath($StagingDataDirectory)
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
$RunStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$SummaryPath = Join-Path $Reports "PG7-final-acceptance-$RunStamp-$RunId.json"

$RunnerDir = Join-Path $Root 'scripts\database\windows'
$AuditRunner = Join-Path $RunnerDir 'PG7-Run-AuditMigration.ps1'
$HardeningRunner = Join-Path $RunnerDir 'PG7-Run-Hardening.ps1'
$RuntimeRunner = Join-Path $RunnerDir 'PG7-Run-RuntimeAcceptance.ps1'
$IntegrityRunner = Join-Path $RunnerDir 'PG7-Run-IntegrityAcceptance.ps1'
$BackupRunner = Join-Path $RunnerDir 'PG7-Run-BackupRestoreAcceptance.ps1'

foreach ($Path in @($AuditRunner, $HardeningRunner, $RuntimeRunner, $IntegrityRunner, $BackupRunner)) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Required PG-7 acceptance runner missing: $Path"
    }
}
if (-not (Test-Path -LiteralPath $StagingDataDirectory -PathType Container)) {
    throw "Protected PG-7 staging directory missing: $StagingDataDirectory"
}

$Bin = 'C:\Program Files\PostgreSQL\18\bin'
$PgIsReady = Join-Path $Bin 'pg_isready.exe'
if (-not (Test-Path -LiteralPath $PgIsReady -PathType Leaf)) {
    throw "PostgreSQL 18 pg_isready.exe missing: $PgIsReady"
}
& $PgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL is not accepting connections on 127.0.0.1:5432.' }

$StageResults = New-Object System.Collections.Generic.List[object]
$Artifacts = [ordered]@{}
$CurrentStage = 'startup'
$CurrentReport = $null

function Add-StageResult {
    param([string]$Name, [string]$Status, [string]$ReportPath, [string]$Detail)
    [void]$StageResults.Add([pscustomobject]@{
        stage = $Name
        status = $Status
        report = $ReportPath
        detail = $Detail
    })
    if ($ReportPath) { $Artifacts[$Name] = $ReportPath }
    $Color = if ($Status -eq 'passed' -or $Status -eq 'reused') { 'Green' } elseif ($Status -eq 'skipped') { 'Yellow' } else { 'Red' }
    Write-Host ("[{0}] {1} - {2}" -f $Status.ToUpperInvariant(), $Name, $Detail) -ForegroundColor $Color
}

function Get-LatestReportPath {
    param([string]$Pattern, [string]$Label)
    $Found = Get-ChildItem -LiteralPath $Reports -Filter $Pattern -File |
        Sort-Object LastWriteTimeUtc -Descending |
        Select-Object -First 1
    if (-not $Found) { throw "Required $Label report not found (pattern: $Pattern)." }
    return $Found.FullName
}

function Read-Report {
    param([string]$Path, [string]$Label)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "$Label report is missing: $Path" }
    try {
        return (Get-Content -LiteralPath $Path -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop)
    }
    catch {
        throw "$Label report is not valid JSON: $Path"
    }
}

function ConvertTo-NamedRunnerParameters {
    param([AllowEmptyCollection()][object[]]$Tokens)

    # Convert flat -Name value token arrays to a hashtable. Windows PowerShell
    # array splatting is positional; these child runners expose named params.
    $Parameters = @{}
    $Index = 0
    while ($Index -lt $Tokens.Count) {
        $Token = [string]$Tokens[$Index]
        if ([string]::IsNullOrWhiteSpace($Token) -or -not $Token.StartsWith('-')) {
            throw "Invalid runner argument token at index $Index. Expected a named parameter."
        }
        $Name = $Token.TrimStart('-')
        if ([string]::IsNullOrWhiteSpace($Name) -or $Parameters.ContainsKey($Name)) {
            throw "Invalid or duplicate runner parameter supplied: $Token"
        }
        $NextIndex = $Index + 1
        if ($NextIndex -ge $Tokens.Count -or ([string]$Tokens[$NextIndex]).StartsWith('-')) {
            $Parameters[$Name] = $true
            $Index++
        }
        else {
            $Parameters[$Name] = $Tokens[$NextIndex]
            $Index += 2
        }
    }
    return $Parameters
}

function Invoke-StageRunner {
    param([string]$Name, [string]$Path, [object[]]$RunnerArguments)
    Write-Host "`n========== $Name ==========" -ForegroundColor Cyan
    try {
        $NamedParameters = ConvertTo-NamedRunnerParameters -Tokens $RunnerArguments
        & $Path @NamedParameters
    }
    catch {
        throw "$Name runner failed: $($_.Exception.Message)"
    }
}

function Save-Summary {
    param([string]$Status, [string]$FailureStage, [string]$FailureType)
    $Payload = [ordered]@{
        report_version = 1
        phase = 'PG-7.5_to_PG-7.8'
        mode = 'full_staging_acceptance'
        generated_at = (Get-Date).ToUniversalTime().ToString('o')
        status = $Status
        target = @{ database = $PostgreSQLDatabase; host = '127.0.0.1'; port = 5432 }
        stages = @($StageResults.ToArray())
        reports = $Artifacts
        failure_stage = $FailureStage
        failure_type = $FailureType
        sqlite_source_modified = $false
        production_cutover_authorized = $false
        notes = @(
            'PG-7.5 historical audit Apply is reused; VerifyOnly is rerun with signed startup release.',
            'PG-7.6 migration 0004 adds only the reviewed authentication/session runtime grants; migration 0003 remains immutable.',
            'PG-7.7 and PG-7.8 create synthetic acceptance activity; append-only audit evidence is retained.',
            'PG-7.8 backup/restore uses an isolated temporary database and must confirm cleanup.'
        )
    }
    $Temp = "$SummaryPath.$([guid]::NewGuid().ToString('N')).tmp"
    $Payload | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $Temp -Encoding UTF8
    Move-Item -LiteralPath $Temp -Destination $SummaryPath -Force
}

try {
    # Resolve and validate already-accepted source and migration reports.
    $CurrentStage = 'prerequisite report validation'
    $PG71 = Get-LatestReportPath 'PG71-security-preflight-*.json' 'PG-7.1 preflight'
    $PG72Marker = Get-LatestReportPath 'PG72-key-continuity-apply-*.json' 'PG-7.2 marker Apply'
    $PG72KeyApply = Get-LatestReportPath 'PG72-key-provision-apply-*.json' 'PG-7.2 key Apply'
    $PG72KeyVerify = Get-LatestReportPath 'PG72-key-provision-verify-only-*.json' 'PG-7.2 key VerifyOnly'
    $PG73Apply = Get-LatestReportPath 'PG73-rate-limit-apply-*.json' 'PG-7.3 Apply'
    $PG73Verify = Get-LatestReportPath 'PG73-rate-limit-verify_only-*.json' 'PG-7.3 VerifyOnly'
    $PG74Apply = Get-LatestReportPath 'PG74-recovery-apply-*.json' 'PG-7.4 Apply'
    $PG74Verify = Get-LatestReportPath 'PG74-recovery-verify_only-*.json' 'PG-7.4 VerifyOnly'
    $PG75Apply = Get-LatestReportPath 'PG75-audit-apply-*.json' 'PG-7.5 Apply'
    $PG75PriorVerify = Get-LatestReportPath 'PG75-audit-verify_only-*.json' 'PG-7.5 VerifyOnly'

    $P71 = Read-Report $PG71 'PG-7.1'
    $P72M = Read-Report $PG72Marker 'PG-7.2 marker Apply'
    $P72A = Read-Report $PG72KeyApply 'PG-7.2 key Apply'
    $P72V = Read-Report $PG72KeyVerify 'PG-7.2 key VerifyOnly'
    $P73A = Read-Report $PG73Apply 'PG-7.3 Apply'
    $P73V = Read-Report $PG73Verify 'PG-7.3 VerifyOnly'
    $P74A = Read-Report $PG74Apply 'PG-7.4 Apply'
    $P74V = Read-Report $PG74Verify 'PG-7.4 VerifyOnly'
    $P75A = Read-Report $PG75Apply 'PG-7.5 Apply'
    $P75V = Read-Report $PG75PriorVerify 'PG-7.5 VerifyOnly'

    if ($P71.phase -ne 'PG-7.1' -or $P71.status -notin @('ready_for_pg7_2','ready_for_pg7_2_with_warnings')) { throw 'Latest PG-7.1 preflight is not accepted.' }
    if ($P72M.phase -ne 'PG-7.2' -or $P72M.mode -ne 'apply' -or $P72M.status -ne 'passed') { throw 'PG-7.2 marker Apply is not accepted.' }
    if ($P72A.phase -ne 'PG-7.2-key-provisioning' -or $P72A.mode -ne 'apply' -or $P72A.status -ne 'passed') { throw 'PG-7.2 key Apply is not accepted.' }
    if ($P72V.phase -ne 'PG-7.2-key-provisioning' -or $P72V.mode -ne 'verify_only' -or $P72V.status -ne 'passed') { throw 'PG-7.2 key VerifyOnly is not accepted.' }
    if ($P73A.phase -ne 'PG-7.3' -or $P73A.mode -ne 'apply' -or $P73A.status -ne 'passed' -or $P73A.data_transaction_committed -ne $true) { throw 'PG-7.3 Apply is not accepted.' }
    if ($P73V.phase -ne 'PG-7.3' -or $P73V.mode -ne 'verify_only' -or $P73V.status -ne 'passed' -or $P73V.reconciliation.rate_limit_buckets.matches -ne $true) { throw 'PG-7.3 final VerifyOnly is not accepted.' }
    if ($P74A.phase -ne 'PG-7.4' -or $P74A.mode -ne 'apply' -or $P74A.status -ne 'passed' -or $P74A.data_transaction_committed -ne $true) { throw 'PG-7.4 Apply is not accepted.' }
    if ($P74V.phase -ne 'PG-7.4' -or $P74V.mode -ne 'verify_only' -or $P74V.status -ne 'passed' -or $P74V.active_verification_grants -ne 0) { throw 'PG-7.4 final VerifyOnly is not accepted.' }
    if ($P75A.phase -ne 'PG-7.5' -or $P75A.mode -ne 'apply' -or $P75A.status -ne 'passed' -or $P75A.data_transaction_committed -ne $true) { throw 'PG-7.5 Apply is not accepted.' }
    if ($P75V.phase -ne 'PG-7.5' -or $P75V.mode -ne 'verify_only' -or $P75V.status -ne 'passed' -or $P75V.audit_chain.status -ne 'verified' -or $P75V.reconciliation.all_audit_tables_match -ne $true) { throw 'Previous PG-7.5 VerifyOnly is not accepted.' }
    Add-StageResult 'PG-7.1 to PG-7.5 prerequisite reports' 'passed' $PG75PriorVerify 'All prior Apply and VerifyOnly reports accepted for the requested staging database.'

    # Run the offline PG-7 regression directly with the project virtualenv.
    # This intentionally avoids depending on optional switches in
    # PG7-Run-AllRegressionTests.ps1, whose parameter surface may differ across
    # installed project revisions. The test selection matches the standalone
    # diagnostic runner that was confirmed passing on Windows PowerShell 5.1.
    if (-not $SkipOfflineRegression) {
        $CurrentStage = 'offline PG-7 regression'
        $OfflineReport = Join-Path $Reports "PG7-offline-regression-$RunStamp-$RunId.json"
        $OfflineLog = Join-Path $Reports "PG7-offline-regression-$RunStamp-$RunId.log"
        $CurrentReport = $OfflineReport
        $OfflineLogLines = New-Object 'System.Collections.Generic.List[string]'
        $CompileRoots = @(
            'app',
            'tools\database_migration',
            'scripts\database',
            'tests\database_migration',
            'tests\app'
        )
        $TestPathsRelative = @(
            'tests\database_migration',
            'tests\database\test_postgresql_migrations.py',
            'tests\app\test_pg7_startup_guard.py',
            'tests\test_05_rate_limits.py',
            'tests\test_06_admin_2fa.py',
            'tests\test_14_security_audit.py',
            'tests\test_postgresql_schema.py'
        )
        $Python = Join-Path $Root '.venv\Scripts\python.exe'
        try {
            if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
                throw "Project virtual-environment Python was not found: $Python"
            }

            foreach ($Relative in $CompileRoots) {
                $CompilePath = Join-Path $Root $Relative
                if (Test-Path -LiteralPath $CompilePath) {
                    $Header = "Compiling: $Relative"
                    [void]$OfflineLogLines.Add($Header)
                    Write-Host $Header
                    $CompileOutput = @(& $Python -m compileall -q $CompilePath 2>&1)
                    $CompileExit = $LASTEXITCODE
                    foreach ($Line in $CompileOutput) {
                        $Text = [string]$Line
                        [void]$OfflineLogLines.Add($Text)
                        Write-Host $Text
                    }
                    if ($CompileExit -ne 0) {
                        throw "Python compilation failed under '$Relative' with exit code $CompileExit."
                    }
                }
            }

            $ResolvedTestPaths = @()
            foreach ($Relative in $TestPathsRelative) {
                $TestPath = Join-Path $Root $Relative
                if (-not (Test-Path -LiteralPath $TestPath)) {
                    throw "Required regression test path is missing: $Relative"
                }
                $ResolvedTestPaths += $TestPath
            }

            $PytestArgs = @('-m', 'pytest', '-q') + $ResolvedTestPaths + @('--disable-warnings', '-ra', '--tb=short')
            [void]$OfflineLogLines.Add('Running PG-7 database migration, PostgreSQL migration, startup guard and application security tests.')
            Write-Host "`n========== PYTEST (PG-7 + APPLICATION SECURITY) ==========" -ForegroundColor Cyan
            $PytestOutput = @(& $Python @PytestArgs 2>&1)
            $PytestExit = $LASTEXITCODE
            foreach ($Line in $PytestOutput) {
                $Text = [string]$Line
                [void]$OfflineLogLines.Add($Text)
                Write-Host $Text
            }
            if ($PytestExit -ne 0) {
                throw "PG-7 offline pytest failed with exit code $PytestExit. See log: $OfflineLog"
            }

            $OfflineLogLines | Set-Content -LiteralPath $OfflineLog -Encoding UTF8
            $TestSummary = @($PytestOutput | ForEach-Object { [string]$_ } | Where-Object { $_ -match '\d+ passed' } | Select-Object -Last 1)
            $OfflinePayload = [ordered]@{
                report_version = 1
                phase = 'PG-7-offline-regression'
                mode = 'compile_and_pytest'
                status = 'passed'
                generated_at = (Get-Date).ToUniversalTime().ToString('o')
                python = $Python
                test_runner = 'inline orchestrator execution; no child-script switch binding'
                compile_roots = $CompileRoots
                test_paths = $TestPathsRelative
                test_summary = if ($TestSummary.Count -gt 0) { $TestSummary[0] } else { 'pytest exited successfully; summary line unavailable' }
                pytest_exit_code = $PytestExit
                log_path = $OfflineLog
                writes_performed = $false
                sqlite_source_modified = $false
                postgres_connection_attempted = $false
            }
            $OfflinePayload | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $OfflineReport -Encoding UTF8
            Add-StageResult 'Offline PG-7/application-security regression' 'passed' $OfflineReport 'Python compilation and the same selected pytest suite as the passing Windows diagnostic completed successfully.'
        }
        catch {
            $ErrorText = $_.Exception.Message
            [void]$OfflineLogLines.Add("BLOCKED: $ErrorText")
            $OfflineLogLines | Set-Content -LiteralPath $OfflineLog -Encoding UTF8
            $OfflinePayload = [ordered]@{
                report_version = 1
                phase = 'PG-7-offline-regression'
                mode = 'compile_and_pytest'
                status = 'blocked'
                generated_at = (Get-Date).ToUniversalTime().ToString('o')
                python = $Python
                compile_roots = $CompileRoots
                test_paths = $TestPathsRelative
                error_type = $_.Exception.GetType().Name
                error_message = $ErrorText
                log_path = $OfflineLog
                writes_performed = $false
                sqlite_source_modified = $false
                postgres_connection_attempted = $false
            }
            $OfflinePayload | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $OfflineReport -Encoding UTF8
            throw
        }
    }
    else {
        Add-StageResult 'Offline PG-7/application-security regression' 'skipped' $null 'Explicitly skipped by operator.'
    }

    # PG-7.5 VerifyOnly + signed startup release. The preceding bare parameter
    # error is avoided by invoking the actual PowerShell runner and switches.
    # Reuse an already signed release report when its marker is present: the
    # signed payload is bound to its accepted VerifyOnly report and must not be
    # regenerated with a different timestamp.
    $CurrentStage = 'PG-7.5 VerifyOnly with signed startup release'
    $P75ReadyMarker = Join-Path $StagingDataDirectory '.xaciona-pg7-audit-chain-ready'
    $P75ReleaseReport = $null
    if (Test-Path -LiteralPath $P75ReadyMarker -PathType Leaf) {
        $SignedReleaseCandidate = $null
        $P75VerifyFiles = Get-ChildItem -LiteralPath $Reports -Filter 'PG75-audit-verify_only*.json' -File |
            Sort-Object LastWriteTimeUtc -Descending
        foreach ($Candidate in $P75VerifyFiles) {
            try {
                $CandidateReport = Read-Report $Candidate.FullName 'PG-7.5 VerifyOnly candidate'
                if ($CandidateReport.phase -eq 'PG-7.5' -and $CandidateReport.mode -eq 'verify_only' -and
                    $CandidateReport.status -eq 'passed' -and $CandidateReport.target.database -eq $PostgreSQLDatabase -and
                    $CandidateReport.audit_chain.status -eq 'verified' -and
                    $CandidateReport.reconciliation.all_audit_tables_match -eq $true -and
                    $CandidateReport.startup_guard.released -eq $true -and
                    $CandidateReport.startup_guard.ready_marker_signed -eq $true) {
                    $SignedReleaseCandidate = $Candidate.FullName
                    break
                }
            }
            catch {
                # Ignore malformed/non-accepted historical reports and continue
                # searching for the report that authenticated the existing marker.
            }
        }
        if ($SignedReleaseCandidate) {
            $P75ReleaseReport = $SignedReleaseCandidate
            Add-StageResult 'PG-7.5 VerifyOnly + signed startup release' 'reused' $P75ReleaseReport 'Existing signed ready marker is backed by a matching accepted VerifyOnly report.'
        }
        else {
            throw 'PG-7.5 ready marker exists but no accepted signed-release VerifyOnly report for this target can be found. Stop for marker/report reconciliation.'
        }
    }
    else {
        $P75ReleaseReport = Join-Path $Reports "PG75-audit-verify_only-startup-release-$RunStamp-$RunId.json"
        $CurrentReport = $P75ReleaseReport
        $AuditArgs = @(
            '-PostgreSQLDatabase', $PostgreSQLDatabase,
            '-StagingDataDirectory', $StagingDataDirectory,
            '-PG71Report', $PG71,
            '-PG72MarkerApplyReport', $PG72Marker,
            '-PG72KeyApplyReport', $PG72KeyApply,
            '-PG72KeyVerifyReport', $PG72KeyVerify,
            '-PG73VerifyReport', $PG73Verify,
            '-PG74VerifyReport', $PG74Verify,
            '-StateMigrationReport', $PG75Apply,
            '-ReportPath', $P75ReleaseReport,
            '-VerifyOnly', '-ReleaseStartup'
        )
        Invoke-StageRunner $CurrentStage $AuditRunner $AuditArgs
        $P75R = Read-Report $P75ReleaseReport 'PG-7.5 signed startup release'
        if ($P75R.phase -ne 'PG-7.5' -or $P75R.mode -ne 'verify_only' -or $P75R.status -ne 'passed' -or
            $P75R.audit_chain.status -ne 'verified' -or $P75R.reconciliation.all_audit_tables_match -ne $true -or
            $P75R.startup_guard.released -ne $true -or $P75R.startup_guard.ready_marker_signed -ne $true -or
            $P75R.sqlite_source_modified -ne $false) {
            throw 'PG-7.5 signed startup release report did not meet acceptance criteria.'
        }
        Add-StageResult 'PG-7.5 VerifyOnly + signed startup release' 'passed' $P75ReleaseReport 'Audit chain verified; authenticated staging startup marker signed and released.'
    }

    # PG-7.6: migration 0003 is already accepted. Migration 0004 is a new
    # forward-only correction for the account/session privileges required by
    # the real HTTP login/TOTP runtime. Never edit or reapply 0003.
    $P76BaseArgs = @(
        '-PostgreSQLDatabase', $PostgreSQLDatabase,
        '-StagingDataDirectory', $StagingDataDirectory,
        '-PG73ApplyReport', $PG73Apply,
        '-PG73VerifyReport', $PG73Verify,
        '-PG74ApplyReport', $PG74Apply,
        '-PG74VerifyReport', $PG74Verify,
        '-PG75ApplyReport', $PG75Apply,
        '-PG75VerifyReport', $P75ReleaseReport
    )
    $ExistingP76Apply = $null
    $P76Candidates = Get-ChildItem -LiteralPath $Reports -Filter 'PG76-hardening-apply-*.json' -File |
        Sort-Object LastWriteTimeUtc -Descending
    foreach ($Candidate in $P76Candidates) {
        try { $CandidateReport = Read-Report $Candidate.FullName 'Existing PG-7.6 Apply candidate' }
        catch { continue }
        if ($CandidateReport.phase -eq 'PG-7.6' -and $CandidateReport.mode -eq 'apply' -and
            $CandidateReport.status -eq 'passed' -and $CandidateReport.target.database -eq $PostgreSQLDatabase -and
            $CandidateReport.data_transaction_committed -eq $true -and
            $CandidateReport.schema_migrations.current_version -eq '0004') {
            $ExistingP76Apply = $Candidate
            break
        }
    }
    $P76ApplyReport = $null
    if ($ExistingP76Apply) {
        $P76ApplyReport = $ExistingP76Apply.FullName
        Add-StageResult 'PG-7.6 Apply migration 0004' 'reused' $P76ApplyReport 'Reusing previously committed authentication/session runtime privilege migration 0004; Apply will not be repeated.'
    }
    else {
        $CurrentStage = 'PG-7.6 DryRun'
        $P76DryReport = Join-Path $Reports "PG76-hardening-dry_run-$RunStamp-$RunId.json"
        $CurrentReport = $P76DryReport
        Invoke-StageRunner $CurrentStage $HardeningRunner ($P76BaseArgs + @('-ReportPath', $P76DryReport))
        $P76D = Read-Report $P76DryReport 'PG-7.6 DryRun'
        $PendingVersions = @($P76D.schema_migrations.pending_versions)
        $ValidPending = (($P76D.schema_migrations.current_version -eq '0003' -and
                          $PendingVersions.Count -eq 1 -and $PendingVersions[0] -eq '0004') -or
                         ($P76D.schema_migrations.current_version -eq '0002' -and
                          $PendingVersions.Count -eq 2 -and $PendingVersions[0] -eq '0003' -and $PendingVersions[1] -eq '0004'))
        if ($P76D.phase -ne 'PG-7.6' -or $P76D.mode -ne 'dry_run' -or $P76D.status -ne 'ready_for_apply' -or
            $P76D.target.database -ne $PostgreSQLDatabase -or -not $ValidPending -or
            $P76D.writes_performed -ne $false -or $P76D.sqlite_source_modified -ne $false) {
            throw 'PG-7.6 DryRun did not authorize the reviewed forward-only migration path to 0004.'
        }
        Add-StageResult 'PG-7.6 DryRun' 'passed' $P76DryReport 'Authentication/session runtime privilege migration 0004 is pending; no writes performed.'

        $CurrentStage = 'PG-7.6 Apply migration 0004'
        $P76ApplyReport = Join-Path $Reports "PG76-hardening-apply-$RunStamp-$RunId.json"
        $CurrentReport = $P76ApplyReport
        Invoke-StageRunner $CurrentStage $HardeningRunner ($P76BaseArgs + @('-DryRunReport', $P76DryReport, '-ReportPath', $P76ApplyReport, '-Apply'))
        $P76A = Read-Report $P76ApplyReport 'PG-7.6 Apply'
        if ($P76A.phase -ne 'PG-7.6' -or $P76A.mode -ne 'apply' -or $P76A.status -ne 'passed' -or
            $P76A.data_transaction_committed -ne $true -or $P76A.schema_migrations.current_version -ne '0004' -or
            $P76A.audit_chain.status -ne 'verified' -or $P76A.security_functions_installed -ne $true) {
            throw 'PG-7.6 Apply migration 0004 acceptance failed. Do not repeat Apply; inspect its report and verify actual schema state.'
        }
        Add-StageResult 'PG-7.6 Apply migration 0004' 'passed' $P76ApplyReport 'Forward-only authentication/session permission migration 0004 committed; original migration 0003 unchanged.'
    }

    $CurrentStage = 'PG-7.6 VerifyOnly'
    $P76VerifyReport = Join-Path $Reports "PG76-hardening-verify_only-$RunStamp-$RunId.json"
    $CurrentReport = $P76VerifyReport
    Invoke-StageRunner $CurrentStage $HardeningRunner ($P76BaseArgs + @('-StateMigrationReport', $P76ApplyReport, '-ReportPath', $P76VerifyReport, '-VerifyOnly'))
    $P76V = Read-Report $P76VerifyReport 'PG-7.6 VerifyOnly'
    if ($P76V.phase -ne 'PG-7.6' -or $P76V.mode -ne 'verify_only' -or $P76V.status -ne 'passed' -or
        $P76V.target.database -ne $PostgreSQLDatabase -or $P76V.schema_migrations.current_version -ne '0004' -or
        $P76V.audit_chain.status -ne 'verified' -or $P76V.writes_performed -ne $false) {
        throw 'PG-7.6 VerifyOnly acceptance failed.'
    }
    Add-StageResult 'PG-7.6 VerifyOnly' 'passed' $P76VerifyReport 'Schema 0004, least-privilege authentication/session grants, controlled security functions and audit-chain integrity independently verified.'

    # PG-7.7 real FastAPI/PostgreSQL workflow acceptance through xaciona_app.
    $CurrentStage = 'PG-7.7 runtime acceptance'
    $P77Report = Join-Path $Reports "PG77-runtime-$RunStamp-$RunId.json"
    $CurrentReport = $P77Report
    $P77Args = @(
        '-PostgreSQLDatabase', $PostgreSQLDatabase,
        '-StagingDataDirectory', $StagingDataDirectory,
        '-PG75VerifyReport', $P75ReleaseReport,
        '-PG76VerifyReport', $P76VerifyReport,
        '-ReportPath', $P77Report
    )
    Invoke-StageRunner $CurrentStage $RuntimeRunner $P77Args
    $P77 = Read-Report $P77Report 'PG-7.7 runtime acceptance'
    $FailedRuntimeChecks = @($P77.checks.PSObject.Properties | Where-Object { $_.Value -ne $true } | ForEach-Object { $_.Name })
    if ($P77.phase -ne 'PG-7.7' -or $P77.mode -ne 'runtime_acceptance' -or $P77.status -ne 'passed' -or
        $P77.target.database -ne $PostgreSQLDatabase -or $FailedRuntimeChecks.Count -ne 0 -or
        $P77.fixtures.cleanup_failed -ne $false -or $P77.sqlite_source_modified -ne $false -or
        $P77.production_cutover_authorized -ne $false) {
        throw ('PG-7.7 runtime acceptance failed. Failed checks: ' + ($FailedRuntimeChecks -join ', '))
    }
    Add-StageResult 'PG-7.7 real application runtime acceptance' 'passed' $P77Report 'HTTP login, TOTP, recovery, rate limiting, telemetry, audit APIs and fixture cleanup passed.'

    # PG-7.8 8-worker/10-event concurrency acceptance.
    $CurrentStage = 'PG-7.8 concurrency acceptance'
    $P78ConcurrencyReport = Join-Path $Reports "PG78-concurrency-$RunStamp-$RunId.json"
    $CurrentReport = $P78ConcurrencyReport
    $P78ConcurrencyArgs = @(
        '-PostgreSQLDatabase', $PostgreSQLDatabase,
        '-StagingDataDirectory', $StagingDataDirectory,
        '-PG76VerifyReport', $P76VerifyReport,
        '-PG77RuntimeReport', $P77Report,
        '-Workers', [string]$Workers,
        '-EventsPerWorker', [string]$EventsPerWorker,
        '-ReportPath', $P78ConcurrencyReport
    )
    Invoke-StageRunner $CurrentStage $IntegrityRunner $P78ConcurrencyArgs
    $P78C = Read-Report $P78ConcurrencyReport 'PG-7.8 concurrency acceptance'
    $FailedConcurrencyChecks = @($P78C.checks.PSObject.Properties | Where-Object { $_.Value -ne $true } | ForEach-Object { $_.Name })
    $ExpectedEvents = $Workers * $EventsPerWorker
    if ($P78C.phase -ne 'PG-7.8' -or $P78C.mode -ne 'concurrency_acceptance' -or $P78C.status -ne 'passed' -or
        $P78C.target.database -ne $PostgreSQLDatabase -or $P78C.audit_events_requested -ne $ExpectedEvents -or
        $P78C.audit_events_retained -ne $ExpectedEvents -or $P78C.audit_event_ids_unique -ne $ExpectedEvents -or
        $P78C.audit_worker_failures -ne 0 -or $P78C.synthetic_rate_limit_rows_remaining -ne 0 -or
        $FailedConcurrencyChecks.Count -ne 0 -or $P78C.sqlite_source_modified -ne $false) {
        throw ('PG-7.8 concurrency acceptance failed. Failed checks: ' + ($FailedConcurrencyChecks -join ', '))
    }
    Add-StageResult 'PG-7.8 concurrency acceptance' 'passed' $P78ConcurrencyReport "$Workers workers; $ExpectedEvents unique append-only audit events; rate-limit fixture cleaned."

    # PG-7.8 backup/restore acceptance: protected pg_dump, isolated restore,
    # key continuity and audit/TOTP verification, then mandatory cleanup.
    $CurrentStage = 'PG-7.8 backup/restore acceptance'
    $P78BackupReport = Join-Path $Reports "PG78-backup-restore-$RunStamp-$RunId.json"
    $CurrentReport = $P78BackupReport
    $BackupArgs = @(
        '-PostgreSQLDatabase', $PostgreSQLDatabase,
        '-StagingDataDirectory', $StagingDataDirectory,
        '-ReportPath', $P78BackupReport
    )
    Invoke-StageRunner $CurrentStage $BackupRunner $BackupArgs
    $P78B = Read-Report $P78BackupReport 'PG-7.8 backup/restore acceptance'
    if ($P78B.phase -ne 'PG-7.8' -or $P78B.mode -ne 'verify_restore' -or $P78B.status -ne 'passed' -or
        $P78B.target.database -notlike 'xaciona_pg7restore_*' -or
        $P78B.backup_artifact.format -ne 'pg_dump_custom' -or [string]::IsNullOrWhiteSpace([string]$P78B.backup_artifact.sha256) -or
        $P78B.key_bundle.exact_copies_verified -ne $true -or $P78B.key_bundle.deleted_after_test -ne $true -or
        $P78B.restore_database_removed -ne $true -or $P78B.temporary_workdir_removed -ne $true) {
        throw 'PG-7.8 backup/restore acceptance or temporary-resource cleanup failed.'
    }
    Add-StageResult 'PG-7.8 backup/restore acceptance' 'passed' $P78BackupReport 'Protected backup restored and cryptographically verified in isolation; temporary database and key bundle removed.'

    Save-Summary 'passed' $null $null
    Write-Host "`n====================================================" -ForegroundColor Green
    Write-Host 'XACIONA PG-7.5 THROUGH PG-7.8 ACCEPTANCE: PASSED' -ForegroundColor Green
    Write-Host 'PG-7.5 signed startup release: PASSED' -ForegroundColor Green
    Write-Host 'PG-7.6 migrations 0003/0004 and VerifyOnly: PASSED' -ForegroundColor Green
    Write-Host 'PG-7.7 real application runtime: PASSED' -ForegroundColor Green
    Write-Host 'PG-7.8 concurrency: PASSED' -ForegroundColor Green
    Write-Host 'PG-7.8 backup/restore and cleanup: PASSED' -ForegroundColor Green
    Write-Host 'Production cutover: NOT AUTHORIZED' -ForegroundColor Yellow
    Write-Host "Summary report: $SummaryPath" -ForegroundColor Green
    Write-Host '====================================================' -ForegroundColor Green
}
catch {
    $FailureType = $_.Exception.GetType().Name
    Add-StageResult $CurrentStage 'blocked' $CurrentReport 'Workflow stopped at this phase. Inspect the phase-specific report; do not blindly rerun an Apply operation.'
    Save-Summary 'blocked' $CurrentStage $FailureType
    Write-Host "`nPG-7 final acceptance stopped at: $CurrentStage" -ForegroundColor Red
    Write-Host "Summary report: $SummaryPath" -ForegroundColor Yellow
    throw "PG-7 final acceptance did not complete. Review the phase report and aggregate summary: $SummaryPath"
}
