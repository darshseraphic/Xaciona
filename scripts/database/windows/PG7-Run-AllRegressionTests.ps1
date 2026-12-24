[CmdletBinding()]
param(
    [switch]$IncludeApplicationSecurityRegression
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Get-Location).Path)
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'XACIONA virtual-environment Python was not found.' }
$CompileRoots = @('app','tools\database_migration','scripts\database','tests\database_migration','tests\app')
foreach ($Relative in $CompileRoots) {
    $Path = Join-Path $Root $Relative
    if (Test-Path -LiteralPath $Path) {
        & $Python -m compileall -q $Path
        if ($LASTEXITCODE -ne 0) { throw "Python compilation failed under $Relative." }
    }
}
$TestPaths = @(
    'tests\database_migration',
    'tests\database\test_postgresql_migrations.py',
    'tests\app\test_pg7_startup_guard.py'
)
if ($IncludeApplicationSecurityRegression) {
    $TestPaths += @('tests\test_05_rate_limits.py','tests\test_06_admin_2fa.py','tests\test_14_security_audit.py','tests\test_postgresql_schema.py')
}
$Resolved = @()
foreach ($Relative in $TestPaths) {
    $Path = Join-Path $Root $Relative
    if (-not (Test-Path -LiteralPath $Path)) { throw "Required regression test path is missing: $Relative" }
    $Resolved += $Path
}
Write-Host 'PG-7 bulk regression test suite' -ForegroundColor Cyan
Write-Host 'This runner does not connect to PostgreSQL, mutate SQLite, copy keys, or execute migrations.'
$PytestArgs = @('-m','pytest','-q') + $Resolved + @('--disable-warnings')
& $Python @PytestArgs
if ($LASTEXITCODE -ne 0) { throw "PG-7 bulk regression tests failed with exit code $LASTEXITCODE." }
Write-Host 'PG-7 bulk regression tests: PASSED' -ForegroundColor Green
