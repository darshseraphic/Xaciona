[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ============================================================
# XACIONA PG-3.9.5 / 3.9.6 / 3.9.7 backend runtime acceptance
# Windows PowerShell 5.1
#
# Uses only the isolated xaciona_pg39_test PostgreSQL database
# and the xaciona_app runtime role. It does not alter frontend
# assets, the primary xaciona database, SQLite, or existing keys.
# ============================================================

$resolvedRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$pythonPath = Join-Path $resolvedRoot '.venv\Scripts\python.exe'
$harnessPath = Join-Path $resolvedRoot 'scripts\database\pg39_runtime_567.py'
$credentialManifest = Join-Path $resolvedRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'

if ($env:OS -ne 'Windows_NT') {
    throw 'This acceptance runner requires Windows PowerShell and the existing CurrentUser DPAPI credential store.'
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'LOCALAPPDATA is unavailable.'
}

$expectedRootFiles = @(
    (Join-Path $resolvedRoot 'app\main.py'),
    $pythonPath,
    $harnessPath,
    $credentialManifest
)
foreach ($requiredPath in $expectedRootFiles) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required XACIONA file not found: $requiredPath"
    }
}

$testData = [System.IO.Path]::GetFullPath(
    (Join-Path $env:LOCALAPPDATA 'XACIONA\PG39-TestData')
)
$adminCredentialPath = Join-Path $testData 'pg39-admin-credential.json'
$reportDirectory = Join-Path $testData 'reports'
$reportName = 'PG39-runtime-567-acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json'
$reportPath = Join-Path $reportDirectory $reportName

if (-not (Test-Path -LiteralPath $testData -PathType Container)) {
    throw "The isolated PG-3.9 data directory does not exist: $testData"
}
if (-not (Test-Path -LiteralPath $adminCredentialPath -PathType Leaf)) {
    throw "The existing DPAPI administrator credential file is missing: $adminCredentialPath"
}

$fullRoot = [System.IO.Path]::GetFullPath($resolvedRoot).TrimEnd('\') + '\'
$fullTestData = [System.IO.Path]::GetFullPath($testData).TrimEnd('\') + '\'
if ($fullTestData.StartsWith($fullRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'The PG-3.9 test data directory must remain outside the project directory.'
}

# PostgreSQL is managed by its Windows service. Fail fast rather than
# unexpectedly starting/stopping the user's database service in a test run.
$serviceName = 'postgresql-x64-18'
$pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'
$service = Get-Service -Name $serviceName -ErrorAction Stop
if ($service.Status -ne 'Running') {
    throw "PostgreSQL service '$serviceName' is not running. Start and verify it before running this acceptance harness."
}
if (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) {
    throw "PostgreSQL readiness utility not found: $pgIsReady"
}
& $pgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) {
    throw 'PostgreSQL at 127.0.0.1:5432 is not accepting connections.'
}

# Preserve every process-scoped value this runner changes.
$environmentNames = @(
    'XACIONA_PG39_PROJECT_ROOT',
    'XACIONA_PG39_ADMIN_USERNAME',
    'XACIONA_PG39_ADMIN_PASSWORD',
    'XACIONA_PG39_REPORT',
    'XACIONA_DB_BACKEND',
    'XACIONA_DB_HOST',
    'XACIONA_DB_PORT',
    'XACIONA_DB_NAME',
    'XACIONA_DB_USER',
    'XACIONA_DB_PASSWORD',
    'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX',
    'XACIONA_DB_POOL_TIMEOUT',
    'XACIONACHAT_DATA',
    'XACIONA_DISABLE_BACKGROUND_MAINTENANCE',
    'XACIONA_ALLOWED_HOSTS'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$module = $null
$appCredential = $null
$adminSecure = $null
$adminPassword = $null
$bstr = [IntPtr]::Zero
$pythonExitCode = 1

try {
    Write-Host "`n============================================" -ForegroundColor Cyan
    Write-Host ' XACIONA PG-3.9.5 / 3.9.6 / 3.9.7' -ForegroundColor Cyan
    Write-Host ' BACKEND RUNTIME ACCEPTANCE' -ForegroundColor Cyan
    Write-Host "============================================" -ForegroundColor Cyan

    Write-Host "Project:       $resolvedRoot"
    Write-Host 'Backend:       PostgreSQL'
    Write-Host 'Database:      xaciona_pg39_test'
    Write-Host 'Runtime role:  xaciona_app'
    Write-Host 'Endpoint:      127.0.0.1:5432'
    Write-Host 'Pool:          minimum=2, maximum=4, timeout=3s'
    Write-Host "Test data:     $testData"
    Write-Host 'Credential:    Windows DPAPI CurrentUser'
    Write-Host 'Frontend:      unchanged; no frontend files are written'

    Write-Host "`n=== LOADING EXISTING PROTECTED CREDENTIALS ===" -ForegroundColor Yellow

    $module = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $appCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    if ([string]::IsNullOrWhiteSpace([string]$appCredential.PlainText)) {
        throw 'The protected xaciona_app credential is empty.'
    }

    $storedAdmin = Get-Content -LiteralPath $adminCredentialPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ([int]$storedAdmin.version -ne 1 -or
        [string]::IsNullOrWhiteSpace([string]$storedAdmin.username) -or
        [string]::IsNullOrWhiteSpace([string]$storedAdmin.password_dpapi)) {
        throw 'The existing PG-3.9 administrator credential file is unsupported or incomplete.'
    }
    # Under Set-StrictMode, direct access to a JSON property that is absent
    # raises PropertyNotFoundException. Check the PSObject property collection
    # first because the existing v1 credential document may predate this field.
    $recoveryBackupProperty = $storedAdmin.PSObject.Properties['recovery_codes_dpapi']
    if ($null -eq $recoveryBackupProperty -or
        [string]::IsNullOrWhiteSpace([string]$recoveryBackupProperty.Value)) {
        Write-Warning 'The recovery-code DPAPI backup is currently absent. PG-3.9.8 owns recovery-code verification/remediation; this runner will not regenerate or modify recovery codes.'
    }

    $adminSecure = ConvertTo-SecureString -String ([string]$storedAdmin.password_dpapi) -ErrorAction Stop
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($adminSecure)
    $adminPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if ([string]::IsNullOrWhiteSpace($adminPassword)) {
        throw 'Could not decrypt the existing PG-3.9 administrator password.'
    }

    # Create the report directory in the isolated test data area only.
    New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null

    $processValues = @{
        'XACIONA_PG39_PROJECT_ROOT' = $resolvedRoot
        'XACIONA_PG39_ADMIN_USERNAME' = [string]$storedAdmin.username
        'XACIONA_PG39_ADMIN_PASSWORD' = $adminPassword
        'XACIONA_PG39_REPORT' = $reportPath
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = 'xaciona_pg39_test'
        'XACIONA_DB_USER' = 'xaciona_app'
        'XACIONA_DB_PASSWORD' = [string]$appCredential.PlainText
        'XACIONA_DB_POOL_MIN' = '2'
        'XACIONA_DB_POOL_MAX' = '4'
        'XACIONA_DB_POOL_TIMEOUT' = '3'
        'XACIONACHAT_DATA' = $testData
        'XACIONA_DISABLE_BACKGROUND_MAINTENANCE' = '1'
        'XACIONA_ALLOWED_HOSTS' = 'localhost,127.0.0.1,::1,testserver'
    }
    foreach ($entry in $processValues.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process')
    }

    Write-Host "`n=== RUNNING PG-3.9.5 / 3.9.6 / 3.9.7 ===" -ForegroundColor Cyan
    Push-Location $resolvedRoot
    try {
        & $pythonPath $harnessPath
        $pythonExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }

    if ($pythonExitCode -ne 0) {
        throw "PG-3.9.5 / 3.9.6 / 3.9.7 runtime acceptance failed with Python exit code $pythonExitCode. Review the output and report."
    }

    Write-Host "`nAcceptance report: $reportPath" -ForegroundColor Green
    if (Test-Path -LiteralPath $reportPath -PathType Leaf) {
        Write-Host 'Machine-readable report: PRESENT' -ForegroundColor Green
    }
    else {
        Write-Warning 'The runtime harness passed but did not create its JSON report.'
    }

    Write-Host "`n=== PG-3.9.5 / 3.9.6 / 3.9.7: ALL PASSED ===" -ForegroundColor Green
}
finally {
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }

    if ($bstr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    if ($adminSecure) {
        $adminSecure.Dispose()
    }
    if ($appCredential) {
        $appCredential.PlainText = $null
        if ($appCredential.SecureString) {
            $appCredential.SecureString.Dispose()
        }
    }

    $adminPassword = $null
    $storedAdmin = $null
    if ($module) {
        Remove-Module -ModuleInfo $module -Force -ErrorAction SilentlyContinue
    }
    Write-Host "`nOriginal process environment restored; sensitive references cleared." -ForegroundColor DarkGray
}
