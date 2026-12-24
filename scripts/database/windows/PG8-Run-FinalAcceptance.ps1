[CmdletBinding()]
param(
    [ValidateRange(1,100000)][int]$ExpectedMinimumPassedTests = 1
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$FinalScript = Join-Path $ProjectRoot 'scripts\database\pg8_final_acceptance.py'
$ReportsDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG8-Reports'

foreach ($Required in @($Python, $FinalScript)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) {
        throw "Required PG-8 final acceptance file is missing: $Required"
    }
}
if (-not (Test-Path -LiteralPath $ReportsDirectory -PathType Container)) {
    throw "PG-8 evidence directory does not exist: $ReportsDirectory"
}

$ReportPath = Join-Path $ReportsDirectory (
    'PG8-final-acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' +
    [guid]::NewGuid().ToString('N').Substring(0, 10) + '.json'
)
$PytestCommand = 'pytest -q tests\database tests\database_migration tests\app\test_pg7_startup_guard.py'

Write-Host ''
Write-Host 'XACIONA PG-8 FINAL ACCEPTANCE' -ForegroundColor Cyan
Write-Host ('Project:  ' + $ProjectRoot)
Write-Host ('Evidence: ' + $ReportsDirectory)
Write-Host 'Scope:    consolidated PG-8.1 through PG-8.7 reports plus database/SQLite/PG-7 regression tests.'
Write-Host 'Mode:     offline report verification; no database connection, DML, DDL, migrations, or service restart.' -ForegroundColor DarkCyan
Write-Host ''

Push-Location $ProjectRoot
try {
    $PytestOutput = & $Python -m pytest -q `
        tests\database `
        tests\database_migration `
        tests\app\test_pg7_startup_guard.py 2>&1
    $PytestExitCode = $LASTEXITCODE
    $PytestLines = @($PytestOutput | ForEach-Object { $_.ToString() })
    $PytestLines | ForEach-Object { Write-Host $_ }

    if ($PytestExitCode -ne 0) {
        throw "PG-8 final regression tests failed (exit code $PytestExitCode)."
    }

    $SummaryLine = $PytestLines | Where-Object { $_ -match '\b\d+ passed\b' } | Select-Object -Last 1
    if (-not $SummaryLine) {
        throw 'Could not find a successful pytest passed-count summary.'
    }
    $Match = [regex]::Match($SummaryLine, '\b(?<count>\d+) passed\b')
    if (-not $Match.Success) {
        throw 'Could not parse the pytest passed count.'
    }
    $PassedCount = [int]$Match.Groups['count'].Value
    if ($PassedCount -lt $ExpectedMinimumPassedTests) {
        throw "Only $PassedCount tests passed; expected at least $ExpectedMinimumPassedTests."
    }

    Write-Host ''
    Write-Host ("Regression tests passed: $PassedCount") -ForegroundColor Green
    & $Python $FinalScript `
        --reports-directory $ReportsDirectory `
        --report-path $ReportPath `
        --pytest-passed-count $PassedCount `
        --pytest-command $PytestCommand
    $FinalExitCode = $LASTEXITCODE
    if ($FinalExitCode -ne 0 -or -not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
        throw "PG-8 final consolidated acceptance is blocked. Inspect the report: $ReportPath"
    }
    $FinalReport = Get-Content -LiteralPath $ReportPath -Raw | ConvertFrom-Json
    if ($FinalReport.status -ne 'passed') {
        throw "PG-8 final acceptance status is $($FinalReport.status). Report: $ReportPath"
    }

    Write-Host ''
    Write-Host 'XACIONA PG-8 FINAL ACCEPTANCE PASSED' -ForegroundColor Green
    Write-Host ('Evidence report: ' + $ReportPath) -ForegroundColor Green
    Write-Host 'Production cutover: NOT AUTHORIZED' -ForegroundColor Yellow
}
finally {
    Pop-Location
}
