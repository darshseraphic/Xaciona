[CmdletBinding()]
param(
    [switch]$SkipLivePostgreSQL
)

$ErrorActionPreference = 'Stop'

# PG-3.9.12 orchestrator. It does not edit application source or frontend files.
# SQLite tests run with explicit SQLite backend selection; pytest's conftest
# creates a fresh temporary XACIONACHAT_DATA directory for each Python process.

$projectRoot = (Get-Location).Path
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$testData = Join-Path $env:LOCALAPPDATA 'XACIONA\PG39-TestData'
$reportsDir = Join-Path $testData 'reports'
$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$runId = 'PG39-regression-' + $timestamp
$reportPath = Join-Path $reportsDir ($runId + '.json')

if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'app\database\config.py'))) {
    throw 'Run this script from the XACIONA project root.'
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project virtual-environment Python was not found: $python"
}
New-Item -ItemType Directory -Path $reportsDir -Force | Out-Null

$script:stageResults = New-Object System.Collections.Generic.List[object]
$script:runStarted = Get-Date

function Get-FrontendSnapshot {
    $snapshot = @{}
    $frontendRoots = @('app\static', 'static', 'templates', 'app\templates')

    foreach ($relativeRoot in $frontendRoots) {
        $root = Join-Path $projectRoot $relativeRoot
        if (-not (Test-Path -LiteralPath $root -PathType Container)) { continue }

        Get-ChildItem -LiteralPath $root -File -Recurse -Force | ForEach-Object {
            $relativePath = $_.FullName.Substring($projectRoot.Length).TrimStart('\', '/')
            $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash
            $snapshot[$relativePath] = $hash
        }
    }
    return $snapshot
}

function Add-StageResult {
    param(
        [string]$Name,
        [string]$Status,
        [int]$ExitCode,
        [string]$LogPath,
        [string]$Details = ''
    )
    $script:stageResults.Add([pscustomobject]@{
        name = $Name
        status = $Status
        exit_code = $ExitCode
        log = $LogPath
        details = $Details
    })
}

function Invoke-PythonStage {
    param(
        [string]$Name,
        [string[]]$Arguments
    )

    $safeName = ($Name -replace '[^A-Za-z0-9._-]', '_')
    $logPath = Join-Path $reportsDir ($runId + '-' + $safeName + '.log')
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    try {
        & $python @Arguments 2>&1 | Tee-Object -FilePath $logPath
        $code = $LASTEXITCODE
        if ($code -eq 0) {
            Add-StageResult -Name $Name -Status 'passed' -ExitCode 0 -LogPath $logPath
            Write-Host "$Name : PASSED" -ForegroundColor Green
            return $true
        }
        Add-StageResult -Name $Name -Status 'failed' -ExitCode ([int]$code) -LogPath $logPath -Details "Python exited with code $code"
        Write-Host "$Name : FAILED (exit $code)" -ForegroundColor Red
        return $false
    }
    catch {
        Add-StageResult -Name $Name -Status 'failed' -ExitCode 1 -LogPath $logPath -Details $_.Exception.Message
        Write-Host "$Name : FAILED - $($_.Exception.Message)" -ForegroundColor Red
        return $false
    }
}

function Invoke-PowerShellStage {
    param(
        [string]$Name,
        [string]$RelativePath
    )

    $scriptPath = Join-Path $projectRoot $RelativePath
    $safeName = ($Name -replace '[^A-Za-z0-9._-]', '_')
    $logPath = Join-Path $reportsDir ($runId + '-' + $safeName + '.log')

    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
        Add-StageResult -Name $Name -Status 'failed' -ExitCode 2 -LogPath $logPath -Details "Required runtime runner not found: $RelativePath"
        Write-Host "Missing runner: $RelativePath" -ForegroundColor Red
        return $false
    }

    # Run each existing acceptance runner in its own Windows PowerShell process.
    # This keeps native Python stderr (for example, a deprecation warning) from
    # being converted into a terminating ErrorRecord by this orchestrator's
    # $ErrorActionPreference='Stop'. The child process exit code is authoritative.
    $hostPowerShell = Join-Path $PSHOME 'powershell.exe'
    $stdoutPath = Join-Path $reportsDir ($runId + '-' + $safeName + '.stdout.tmp')
    $stderrPath = Join-Path $reportsDir ($runId + '-' + $safeName + '.stderr.tmp')
    Remove-Item -LiteralPath $stdoutPath, $stderrPath -Force -ErrorAction SilentlyContinue

    try {
        $argumentLine = '-NoLogo -NoProfile -ExecutionPolicy Bypass -File "' + $scriptPath + '"'
        $process = Start-Process `
            -FilePath $hostPowerShell `
            -ArgumentList $argumentLine `
            -WorkingDirectory $projectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath `
            -PassThru `
            -Wait

        $stdoutText = ''
        $stderrText = ''
        if (Test-Path -LiteralPath $stdoutPath -PathType Leaf) {
            $stdoutText = [System.IO.File]::ReadAllText($stdoutPath)
        }
        if (Test-Path -LiteralPath $stderrPath -PathType Leaf) {
            $stderrText = [System.IO.File]::ReadAllText($stderrPath)
        }

        $combined = $stdoutText
        if (-not [string]::IsNullOrEmpty($stderrText)) {
            $combined += "`r`n--- STDERR (informational unless process exit code is nonzero) ---`r`n" + $stderrText
        }
        [System.IO.File]::WriteAllText($logPath, $combined, (New-Object System.Text.UTF8Encoding($false)))

        if (-not [string]::IsNullOrEmpty($stdoutText)) {
            Write-Host $stdoutText.TrimEnd()
        }
        if (-not [string]::IsNullOrEmpty($stderrText)) {
            Write-Host $stderrText.TrimEnd() -ForegroundColor DarkYellow
        }

        $code = [int]$process.ExitCode
        if ($code -eq 0) {
            Add-StageResult -Name $Name -Status 'passed' -ExitCode 0 -LogPath $logPath
            Write-Host "$Name : PASSED" -ForegroundColor Green
            return $true
        }

        Add-StageResult -Name $Name -Status 'failed' -ExitCode $code -LogPath $logPath -Details "Child PowerShell exited with code $code"
        Write-Host "$Name : FAILED (child PowerShell exit $code)" -ForegroundColor Red
        return $false
    }
    catch {
        Add-StageResult -Name $Name -Status 'failed' -ExitCode 1 -LogPath $logPath -Details $_.Exception.Message
        Write-Host "$Name : FAILED - $($_.Exception.Message)" -ForegroundColor Red
        return $false
    }
    finally {
        Remove-Item -LiteralPath $stdoutPath, $stderrPath -Force -ErrorAction SilentlyContinue
    }
}

Write-Host '============================================' -ForegroundColor Cyan
Write-Host ' XACIONA PG-3.9.12 FULL REGRESSION' -ForegroundColor Cyan
Write-Host '============================================' -ForegroundColor Cyan
Write-Host "Project: $projectRoot"
Write-Host "Python:  $python"
Write-Host "Reports: $reportsDir"
Write-Host 'SQLite test runs use the test suite temporary data directory.'
Write-Host 'PostgreSQL live checks target only xaciona_pg39_test through existing DPAPI runners.'
Write-Host 'Frontend files are snapshot-checked and never written by this script.'

$frontendBefore = Get-FrontendSnapshot
$frontendStatusBefore = (& git status --short -- 'app/static' 'static' 'templates' 'app/templates' 2>$null | Out-String).Trim()

# Save and later restore relevant process environment. The SQLite test suite
# must not inherit a stale PostgreSQL backend selector from prior test runners.
$environmentNames = @(
    'XACIONA_DB_BACKEND',
    'DATABASE_BACKEND',
    'XACIONACHAT_DATA',
    'XACIONA_DATA',
    'OFFICECHAT_DATA'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$allPassed = $true

try {
    # --------------------------------------------------------
    # Phase A: compile application and test sources.
    # --------------------------------------------------------
    if (-not (Invoke-PythonStage -Name 'Python compileall app tests' -Arguments @('-m', 'compileall', '-q', 'app', 'tests'))) {
        $allPassed = $false
    }

    # --------------------------------------------------------
    # Phase B: explicitly isolate all pytest runs on SQLite.
    # tests/conftest.py creates a unique temporary data directory.
    # --------------------------------------------------------
    [Environment]::SetEnvironmentVariable('XACIONA_DB_BACKEND', 'sqlite', 'Process')
    [Environment]::SetEnvironmentVariable('DATABASE_BACKEND', 'sqlite', 'Process')

    if (-not (Invoke-PythonStage -Name 'Database backend contract schema migration tests (SQLite test config)' -Arguments @(
        '-m', 'pytest', '-q',
        'tests/database',
        'tests/test_pg32_database_integration.py',
        'tests/test_postgresql_schema.py'
    ))) {
        $allPassed = $false
    }

    if (-not (Invoke-PythonStage -Name 'SQLite upload and file approval regression' -Arguments @(
        '-m', 'pytest', '-q',
        'tests/test_03_server_uploads.py',
        'tests/test_17_file_upload_approvals.py'
    ))) {
        $allPassed = $false
    }

    # tests/test_api.py owns a legacy module-scoped first-admin fixture that
    # requires a fresh test database. Other modules use the session-scoped
    # admin fixture from tests/conftest.py. Run the two groups in independent
    # Python processes so each receives its own conftest temporary data dir.
    if (-not (Invoke-PythonStage -Name 'Full application suite excluding isolated legacy API module (SQLite test config)' -Arguments @(
        '-m', 'pytest', '-q', '--ignore=tests/test_api.py'
    ))) {
        $allPassed = $false
    }

    if (-not (Invoke-PythonStage -Name 'Legacy API integration module in isolated pytest process (SQLite test config)' -Arguments @(
        '-m', 'pytest', '-q', 'tests/test_api.py'
    ))) {
        $allPassed = $false
    }
}
finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
}

# ------------------------------------------------------------
# Phase C: re-run live PostgreSQL acceptance using existing
# DPAPI-aware runners. Each runner must complete its own cleanup
# before the next runner is launched. Do not run them concurrently.
# ------------------------------------------------------------
if (-not $SkipLivePostgreSQL) {
    $pgServiceName = 'postgresql-x64-18'
    $pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
    $service = Get-Service -Name $pgServiceName -ErrorAction Stop

    if ($service.Status -ne 'Running') {
        Add-StageResult -Name 'PostgreSQL service readiness' -Status 'failed' -ExitCode 2 -LogPath '' -Details 'PostgreSQL Windows service is not running.'
        $allPassed = $false
    }
    elseif (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) {
        Add-StageResult -Name 'PostgreSQL service readiness' -Status 'failed' -ExitCode 2 -LogPath '' -Details "pg_isready not found: $pgIsReady"
        $allPassed = $false
    }
    else {
        & $pgIsReady -h 127.0.0.1 -p 5432
        if ($LASTEXITCODE -ne 0) {
            Add-StageResult -Name 'PostgreSQL service readiness' -Status 'failed' -ExitCode ([int]$LASTEXITCODE) -LogPath '' -Details 'PostgreSQL is not accepting connections.'
            $allPassed = $false
        }
        else {
            Add-StageResult -Name 'PostgreSQL service readiness' -Status 'passed' -ExitCode 0 -LogPath ''

            $liveStages = @(
                @{ Name = 'PG-3.9.5-3.9.7 live PostgreSQL regression'; Path = 'scripts\database\windows\PG39-Run-RuntimeStages567.ps1' },
                @{ Name = 'PG-3.9.8-3.9.10 live PostgreSQL regression'; Path = 'scripts\database\windows\PG39-Run-RuntimeStages8910.ps1' },
                @{ Name = 'PG-3.9.11 live shutdown regression'; Path = 'scripts\database\windows\PG39-Run-Shutdown.ps1' }
            )

            foreach ($stage in $liveStages) {
                $passed = Invoke-PowerShellStage -Name $stage.Name -RelativePath $stage.Path
                if (-not $passed) {
                    $allPassed = $false
                    Write-Warning 'Stopping further live PostgreSQL reruns after a failed stage. Inspect its report and cleanup evidence before retrying.'
                    break
                }
            }
        }
    }
}
else {
    Add-StageResult -Name 'Live PostgreSQL regression' -Status 'skipped' -ExitCode 0 -LogPath '' -Details 'Skipped by -SkipLivePostgreSQL.'
}

# ------------------------------------------------------------
# Phase D: frontend integrity and final summary.
# ------------------------------------------------------------
$frontendAfter = Get-FrontendSnapshot
$frontendChanged = $false
$frontendDifferences = New-Object System.Collections.Generic.List[string]

# Compare the two hashtables independently. Avoid concatenating their Keys
# collections: Windows PowerShell 5.1 can throw "Argument types do not match"
# when adding certain IDictionary key-collection types.
foreach ($path in $frontendBefore.Keys) {
    if (-not $frontendAfter.ContainsKey($path)) {
        $frontendChanged = $true
        [void]$frontendDifferences.Add("Removed: $path")
    }
    elseif ($frontendBefore[$path] -ne $frontendAfter[$path]) {
        $frontendChanged = $true
        [void]$frontendDifferences.Add("Modified: $path")
    }
}
foreach ($path in $frontendAfter.Keys) {
    if (-not $frontendBefore.ContainsKey($path)) {
        $frontendChanged = $true
        [void]$frontendDifferences.Add("Added: $path")
    }
}

$frontendStatusAfter = (& git status --short -- 'app/static' 'static' 'templates' 'app/templates' 2>$null | Out-String).Trim()
if ($frontendChanged) {
    Add-StageResult -Name 'Frontend content integrity' -Status 'failed' -ExitCode 1 -LogPath '' -Details ($frontendDifferences -join '; ')
    $allPassed = $false
}
else {
    Add-StageResult -Name 'Frontend content integrity' -Status 'passed' -ExitCode 0 -LogPath '' -Details 'SHA-256 snapshots match before and after regression.'
}

# Count statuses with an explicit loop instead of relying on array conversion
# of the generic List[object] under Windows PowerShell 5.1.
$failedStages = 0
$skippedStages = 0
$passedStages = 0
foreach ($stageResult in $script:stageResults) {
    switch ([string]$stageResult.status) {
        'failed'  { $failedStages++ }
        'skipped' { $skippedStages++ }
        'passed'  { $passedStages++ }
    }
}
$finalStatus = if ($failedStages -eq 0 -and $skippedStages -eq 0) { 'passed' } else { 'failed_or_incomplete' }

$report = [ordered]@{
    phase = 'PG-3.9.12'
    title = 'XACIONA Full Regression'
    run_id = $runId
    started_at = $script:runStarted.ToString('o')
    finished_at = (Get-Date).ToString('o')
    status = $finalStatus
    project_root = $projectRoot
    python = $python
    sqlite_test_backend = 'sqlite'
    postgres_test_database = 'xaciona_pg39_test'
    postgres_runtime_role = 'xaciona_app'
    frontend = [ordered]@{
        integrity = if ($frontendChanged) { 'changed' } else { 'unchanged' }
        files_before = $frontendBefore.Count
        files_after = $frontendAfter.Count
        differences = $frontendDifferences.ToArray()
        git_status_before = $frontendStatusBefore
        git_status_after = $frontendStatusAfter
    }
    stage_counts = [ordered]@{
        passed = $passedStages
        failed = $failedStages
        skipped = $skippedStages
        total = $script:stageResults.Count
    }
    stages = $script:stageResults.ToArray()
}

$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $reportPath -Encoding UTF8

Write-Host "`n============================================" -ForegroundColor Cyan
Write-Host " PG-3.9.12 REGRESSION: $finalStatus" -ForegroundColor Cyan
Write-Host " Passed: $passedStages | Failed: $failedStages | Skipped: $skippedStages"
Write-Host " Frontend: $(if ($frontendChanged) { 'CHANGED' } else { 'UNCHANGED' })"
Write-Host " Report: $reportPath"
Write-Host "============================================" -ForegroundColor Cyan

if ($finalStatus -ne 'passed') {
    throw "PG-3.9.12 did not fully pass. Review regression report: $reportPath"
}

Write-Host 'PG-3.9.12 FULL REGRESSION: ALL CHECKS PASSED' -ForegroundColor Green
