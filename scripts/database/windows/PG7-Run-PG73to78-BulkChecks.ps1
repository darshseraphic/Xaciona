[CmdletBinding()]
param([switch]$IncludeApplicationSecurityRegression)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Get-Location).Path)
$Runner = Join-Path $Root 'scripts\database\windows\PG7-Run-AllRegressionTests.ps1'
if (-not (Test-Path -LiteralPath $Runner -PathType Leaf)) { throw 'PG-7 bulk regression runner is missing.' }
$Arguments = @{}
if ($IncludeApplicationSecurityRegression) { $Arguments['IncludeApplicationSecurityRegression'] = $true }
& $Runner @Arguments
Write-Host ''
Write-Host 'Bulk implementation checks completed. No PG-7 database phases were applied.' -ForegroundColor Green
Write-Host 'Use docs\PG-7.3-7.8-BULK-RUNBOOK.md for the staged dry-run / Apply / VerifyOnly sequence.'
