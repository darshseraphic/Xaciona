[CmdletBinding()]
param(
    [string]$RepositoryRoot = (Join-Path $PSScriptRoot '..\..\..'),
    [string]$DatabaseHost = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$DatabasePort = 5432,
    [ValidatePattern('^xaciona_pg[A-Za-z0-9_]*$')][string]$DatabaseName = 'xaciona_pg42_test',
    [string]$ApplicationHealthUrl = 'http://127.0.0.1:8484/healthz',
    [string]$AlertWebhookUrl = $env:PG94_ALERT_WEBHOOK_URL,
    [string]$BackupDirectory = $env:PG94_BACKUP_DIR,
    [string]$LogDirectory = $env:PG94_LOG_DIR,
    [string]$TlsRootCertificate = $env:PG94_TLS_ROOT_CERT,
    [string]$RetentionPolicyFile = $env:PG94_RETENTION_POLICY_FILE,
    [string]$RetentionTaskName = $env:PG94_RETENTION_TASK_NAME,
    [string]$OperatorSignoff = '',
    [int]$LoadConcurrency = 4,
    [int]$LoadRequests = 16,
    [switch]$ApproveFinal,
    [switch]$SkipOA1
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepositoryRoot = [System.IO.Path]::GetFullPath($RepositoryRoot)
if (-not (Test-Path -LiteralPath $RepositoryRoot -PathType Container)) {
    throw "XACIONA repository root was not found: $RepositoryRoot"
}
$trackedEnvNames = @(
    'PG94_REPORT_ROOT','PG94_DB_HOST','PG94_DB_PORT','PG94_DB_NAME','PG94_DB_USER',
    'PG94_APP_HEALTH_URL','PG94_LOAD_CONCURRENCY','PG94_LOAD_REQUESTS','PG94_OA1_EXCEPTION_FILE',
    'PG94_ALERT_WEBHOOK_URL','PG94_BACKUP_DIR','PG94_LOG_DIR','PG94_TLS_ROOT_CERT',
    'PG94_RETENTION_POLICY_FILE','PG94_RETENTION_TASK_NAME','PG94_OPERATOR_SIGNOFF',
    'PG94_DATA_DIR','PG94_APP_DATA_DIR','PG94_POSTGRES_DATA_DIR','PG94_DB_PASSWORD'
)
$previousEnvironment = @{}
foreach ($name in $trackedEnvNames) { $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }

try {
$reportRoot = if ($env:LOCALAPPDATA) {
    Join-Path $env:LOCALAPPDATA 'XACIONA\PG94-Reports'
} else {
    Join-Path $RepositoryRoot 'artifacts\pg94-operational-acceptance'
}
New-Item -ItemType Directory -Path $reportRoot -Force | Out-Null
$env:PG94_REPORT_ROOT = $reportRoot
$env:PG94_DB_HOST = $DatabaseHost
$env:PG94_DB_PORT = [string]$DatabasePort
$env:PG94_DB_NAME = $DatabaseName
$env:PG94_DB_USER = 'xaciona_app'
$env:PG94_APP_HEALTH_URL = $ApplicationHealthUrl
$env:PG94_LOAD_CONCURRENCY = [string]$LoadConcurrency
$env:PG94_LOAD_REQUESTS = [string]$LoadRequests
$env:PG94_OA1_EXCEPTION_FILE = Join-Path $RepositoryRoot 'scripts\database\common\pg94-oa1-exceptions.json'

if ($AlertWebhookUrl) { $env:PG94_ALERT_WEBHOOK_URL = $AlertWebhookUrl }
if ($BackupDirectory) { $env:PG94_BACKUP_DIR = [System.IO.Path]::GetFullPath($BackupDirectory) }
if ($LogDirectory) { $env:PG94_LOG_DIR = [System.IO.Path]::GetFullPath($LogDirectory) }
if ($TlsRootCertificate) { $env:PG94_TLS_ROOT_CERT = [System.IO.Path]::GetFullPath($TlsRootCertificate) }
if ($RetentionPolicyFile) { $env:PG94_RETENTION_POLICY_FILE = [System.IO.Path]::GetFullPath($RetentionPolicyFile) }
if ($RetentionTaskName) { $env:PG94_RETENTION_TASK_NAME = $RetentionTaskName }
if ($OperatorSignoff) { $env:PG94_OPERATOR_SIGNOFF = $OperatorSignoff }

$pythonCandidates = @(
    (Join-Path $RepositoryRoot '.venv\Scripts\python.exe'),
    (Join-Path $RepositoryRoot 'venv\Scripts\python.exe')
)
$python = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $python) {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pythonCommand) { $python = $pythonCommand.Source }
}
if (-not $python) {
    throw 'Python was not found. Expected .venv\Scripts\python.exe or python on PATH.'
}
$runner = Join-Path $RepositoryRoot 'scripts\database\pg94_operational_acceptance.py'
if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) {
    throw "PG-9.4 acceptance runner is missing: $runner"
}

    # Read the documented CurrentUser DPAPI blob directly. The provisioning
    # helper's accessor also reapplies the ACL as a side effect, so this launcher
    # deliberately avoids invoking it during an acceptance run that promises
    # read-only ACL inspection. Plaintext remains only in process memory and the
    # child-process environment; it is not sent as an argument or written.
    if ([string]::IsNullOrEmpty($env:PG94_DB_PASSWORD) -and $env:LOCALAPPDATA) {
        $credentialPath = Join-Path $env:LOCALAPPDATA 'XACIONA\Secrets\postgresql-xaciona-app.dpapi'
        if (Test-Path -LiteralPath $credentialPath -PathType Leaf) {
            $protectedText = [System.IO.File]::ReadAllText($credentialPath).Trim()
            if ($protectedText -notmatch '^01000000[0-9A-Fa-f]+$') {
                throw 'The xaciona_app credential file is not a recognized CurrentUser DPAPI SecureString blob.'
            }
            $secureValue = ConvertTo-SecureString -String $protectedText -ErrorAction Stop
            $pointer = [IntPtr]::Zero
            try {
                $pointer = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureValue)
                $env:PG94_DB_PASSWORD = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
            }
            finally {
                if ($pointer -ne [IntPtr]::Zero) { [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
                $secureValue.Dispose()
                $protectedText = $null
            }
        }
    }

    if (-not $SkipOA1) {
        $oa1 = Join-Path $RepositoryRoot 'scripts\database\windows\Invoke-PG94OA1-ReadOnly.ps1'
        $oa1Followup = Join-Path $RepositoryRoot 'scripts\database\windows\Invoke-PG94OA1FollowUp-ReadOnly.ps1'
        if (-not (Test-Path -LiteralPath $oa1 -PathType Leaf)) { throw "OA-1 collector is missing: $oa1" }
        if (-not (Test-Path -LiteralPath $oa1Followup -PathType Leaf)) { throw "OA-1 follow-up collector is missing: $oa1Followup" }
        Write-Host '========== PG-9.4 OA-1: Windows identity, DPAPI and ACL ==========' -ForegroundColor Cyan
        & $oa1 -ProjectRoot $RepositoryRoot -OutputDirectory (Join-Path $reportRoot 'OA1')
        & $oa1Followup -RepositoryRoot $RepositoryRoot -OutputDirectory (Join-Path $reportRoot 'OA1')
    }

    # Whether OA-1 was collected in this invocation or reused with -SkipOA1,
    # resolve the data volumes only from the latest follow-up evidence.
    $latestOA1 = Get-ChildItem -LiteralPath (Join-Path $reportRoot 'OA1') -Filter 'PG94-OA1-FollowUp-*.json' -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
    if ($latestOA1) {
        $oa1Evidence = Get-Content -LiteralPath $latestOA1.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($oa1Evidence.ApplicationDataResolution.SelectedDataDirectory) {
            $env:PG94_APP_DATA_DIR = [string]$oa1Evidence.ApplicationDataResolution.SelectedDataDirectory
        }
        $runningServices = @($oa1Evidence.PostgreSQLServices | Where-Object { $_.State -eq 'Running' -and $_.DataDirectory })
        if ($runningServices.Count -eq 1) {
            $env:PG94_POSTGRES_DATA_DIR = [string]$runningServices[0].DataDirectory
        }
    } elseif ($SkipOA1) {
        throw 'No previous OA-1 follow-up evidence was found. Run without -SkipOA1 to collect the current host inventory.'
    }

    Write-Host '========== PG-9.4 OA-2 through OA-6: bulk operational acceptance ==========' -ForegroundColor Cyan
    $pythonArgs = @($runner, '--stage', 'all')
    if ($OperatorSignoff) { $pythonArgs += @('--operator-signoff', $OperatorSignoff) }
    if ($ApproveFinal) { $pythonArgs += '--approve-final' }
    & $python @pythonArgs
    $pythonExitCode = $LASTEXITCODE
    Write-Host ''
    Write-Host '========== PG-9.4 BULK ACCEPTANCE SUMMARY ==========' -ForegroundColor Cyan
    Write-Host "Evidence root: $reportRoot"
    Write-Host "Python runner exit code: $pythonExitCode"
    if ($pythonExitCode -eq 0) {
        Write-Host 'PG-9.4 OA-1 through OA-6: PASSED (operator acceptance recorded; PG-10 cutover remains separate).' -ForegroundColor Green
    } else {
        Write-Host 'PG-9.4 OA-1 through OA-6: INCOMPLETE or FAILED. Review OA-2 through OA-6 JSON/Markdown reports.' -ForegroundColor Yellow
    }
}
finally {
    foreach ($name in $trackedEnvNames) {
        $previousValue = $previousEnvironment[$name]
        if ($null -eq $previousValue) {
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        } else {
            [Environment]::SetEnvironmentVariable($name, [string]$previousValue, 'Process')
        }
    }
}

# Intentionally do not call exit: this script leaves the operator's PowerShell
# session open so reports and findings can be inspected immediately.
