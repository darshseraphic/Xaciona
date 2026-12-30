[CmdletBinding()]
param(
    [string]$InventoryReport,
    [string]$CredentialReport,
    [string]$MigratorCredentialReport,
    [string]$AdminCredentialReport,
    [string]$PolicyPath = (Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Operations\PG94-Operations-Policy.json'),
    [string]$OutputDirectory = (Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-9.4 operations acceptance requires a user-local application data directory.'
}
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$PythonScript = Join-Path $ProjectRoot 'scripts\database\pg94_operations.py'
$PolicyTemplate = Join-Path $ProjectRoot 'scripts\database\PG94-Operations-Policy.template.json'
foreach ($Required in @($Python, $PythonScript, $PolicyTemplate)) {
    if (-not (Test-Path -LiteralPath $Required -PathType Leaf)) {
        throw "Required PG-9.4 operations file is missing: $Required"
    }
}

if ([string]::IsNullOrWhiteSpace($InventoryReport)) {
    $InventoryDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
    $LatestInventory = Get-ChildItem -LiteralPath $InventoryDirectory `
        -Filter 'PG94-operational-readiness-*.json' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $LatestInventory) {
        throw 'No PG-9.4.1 inventory report was found. Run PG94-Run-OperationalReadiness.ps1 first.'
    }
    $InventoryReport = $LatestInventory.FullName
}
if (-not (Test-Path -LiteralPath $InventoryReport -PathType Leaf)) {
    throw "PG-9.4.1 inventory report was not found: $InventoryReport"
}

if ([string]::IsNullOrWhiteSpace($CredentialReport)) {
    $CredentialDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports'
    $LatestCredentialReport = Get-ChildItem -LiteralPath $CredentialDirectory `
        -Filter 'PG943-credential-store-*.json' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $LatestCredentialReport) {
        throw 'No PG-9.4.3 credential verifier report was found. Run PG94-Test-CredentialStore.ps1 under the intended application identity first.'
    }
    $CredentialReport = $LatestCredentialReport.FullName
}
if (-not (Test-Path -LiteralPath $CredentialReport -PathType Leaf)) {
    throw "PG-9.4.3 credential verifier report was not found: $CredentialReport"
}

foreach ($RoleReport in @(
    @{ Name = 'xaciona_migrator'; Path = $MigratorCredentialReport },
    @{ Name = 'postgres'; Path = $AdminCredentialReport }
)) {
    if ([string]::IsNullOrWhiteSpace($RoleReport.Path)) {
        throw "PG-9.4.3 $($RoleReport.Name) verifier report is required. Run PG94-Test-RoleCredentialStore.ps1 under that role's designated Windows identity, then provide the sanitized report path."
    }
    if (-not (Test-Path -LiteralPath $RoleReport.Path -PathType Leaf)) {
        throw "PG-9.4.3 $($RoleReport.Name) verifier report was not found: $($RoleReport.Path)"
    }
}

if (-not (Test-Path -LiteralPath $PolicyPath -PathType Leaf)) {
    $PolicyParent = Split-Path -Parent $PolicyPath
    New-Item -ItemType Directory -Path $PolicyParent -Force | Out-Null
    Copy-Item -LiteralPath $PolicyTemplate -Destination $PolicyPath
    Write-Host 'Created the PG-9.4 operator policy template:' -ForegroundColor Yellow
    Write-Host $PolicyPath -ForegroundColor Cyan
    Write-Host 'Complete its owner, approval, routing, retention, topology and drill fields, then rerun this command.' -ForegroundColor Yellow
    return
}

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$RunId = [guid]::NewGuid().ToString('N').Substring(0, 10)
$OutputPath = Join-Path $OutputDirectory ('PG94-acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $RunId + '.json')
& $Python $PythonScript --policy $PolicyPath --inventory-report $InventoryReport `
    --credential-report $CredentialReport `
    --migrator-credential-report $MigratorCredentialReport `
    --admin-credential-report $AdminCredentialReport `
    --output $OutputPath
$ExitCode = $LASTEXITCODE
if (-not (Test-Path -LiteralPath $OutputPath -PathType Leaf)) {
    throw 'PG-9.4 acceptance validator did not produce a report.'
}
$Result = Get-Content -LiteralPath $OutputPath -Raw | ConvertFrom-Json
Write-Host ''
if ($Result.status -eq 'accepted') {
    Write-Host 'PG-9.4 STATUS: ACCEPTED' -ForegroundColor Green
} else {
    Write-Host 'PG-9.4 STATUS: REVIEW REQUIRED' -ForegroundColor Yellow
}
Write-Host ('Subphases passed: ' + $Result.summary.subphases_passed + '/' + $Result.summary.subphases_total)
Write-Host ('Open issues: ' + $Result.summary.open_issues)
Write-Host ('Report: ' + $OutputPath)
if ($ExitCode -eq 2) {
    throw 'PG-9.4 validator could not process its inputs. See the validation message above.'
}
if ($ExitCode -eq 1) {
    Write-Warning 'PG-9.4 evidence is incomplete. The report is saved; resolve the listed issues before acceptance.'
}
