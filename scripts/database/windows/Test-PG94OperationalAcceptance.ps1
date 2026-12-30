[CmdletBinding()]
param(
    [string]$RepositoryRoot = (Join-Path $PSScriptRoot '..\..\..'),
    [switch]$RunFullRepositorySuite
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$RepositoryRoot = [System.IO.Path]::GetFullPath($RepositoryRoot)
$python = Join-Path $RepositoryRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $cmd) { throw 'Python was not found.' }
    $python = $cmd.Source
}
$runner = Join-Path $RepositoryRoot 'scripts\database\pg94_operational_acceptance.py'
$tests = Join-Path $RepositoryRoot 'tests\database\test_pg94_operational_acceptance.py'
Write-Host 'PG-9.4 implementation syntax check...' -ForegroundColor Cyan
& $python -m py_compile $runner
if ($LASTEXITCODE -ne 0) { throw 'PG-9.4 Python implementation compilation failed.' }
Write-Host 'PG-9.4 operational acceptance unit tests...' -ForegroundColor Cyan
& $python -m pytest $tests -q
$focusedCode = $LASTEXITCODE
if ($focusedCode -ne 0) { throw "PG-9.4 focused test suite failed with exit code $focusedCode." }
if ($RunFullRepositorySuite) {
    Write-Host 'Full repository regression suite...' -ForegroundColor Cyan
    & $python -m pytest -q
    $fullCode = $LASTEXITCODE
    if ($fullCode -ne 0) { throw "Full repository regression suite failed with exit code $fullCode." }
}
Write-Host 'PG-9.4 implementation checks completed successfully.' -ForegroundColor Green
Write-Host 'This test script does not execute live OA acceptance or modify services, ACLs, credentials, databases, or backend settings.'
