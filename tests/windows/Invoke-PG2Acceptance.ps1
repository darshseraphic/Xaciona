[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [switch]$ProvisionPostgreSQL,
    [switch]$RunFullRegression,
    [string]$ReportPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Load the built-in utility module explicitly. Startup is launched with -NoProfile,
# and must not depend on implicit module auto-loading for Get-FileHash.
$utilityModuleManifest = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
if (-not (Test-Path -LiteralPath $utilityModuleManifest -PathType Leaf)) {
    throw "The built-in PowerShell utility module was not found: $utilityModuleManifest"
}
Import-Module -Name $utilityModuleManifest -Force -ErrorAction Stop
if (-not (Get-Command -Name Get-FileHash -ErrorAction SilentlyContinue)) {
    throw 'The built-in Microsoft.PowerShell.Utility module did not provide Get-FileHash.'
}


function Get-XacionaDataSnapshot {
    param([string]$DataPath)
    $snapshot = @{}
    if (Test-Path -LiteralPath $DataPath -PathType Container) {
        foreach ($file in Get-ChildItem -LiteralPath $DataPath -File -Recurse -Force) {
            if (($file.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Runtime data snapshot encountered a reparse point: $($file.FullName)"
            }
            $relative = $file.FullName.Substring($DataPath.TrimEnd('\').Length).TrimStart('\')
            $snapshot[$relative] = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    return $snapshot
}

function Test-XacionaSnapshotsEqual {
    param([hashtable]$Before, [hashtable]$After)
    if ($Before.Count -ne $After.Count) { return $false }
    foreach ($key in $Before.Keys) {
        if (-not $After.ContainsKey($key) -or $Before[$key] -ne $After[$key]) { return $false }
    }
    return $true
}

function Get-XacionaCredentialSnapshot {
    param([string]$SecretsPath)
    $snapshot = @{}
    foreach ($name in @(
        'postgresql-superuser-bootstrap.dpapi',
        'postgresql-xaciona-app.dpapi',
        'postgresql-xaciona-migrator.dpapi',
        'postgresql-credential-index.json'
    )) {
        $path = Join-Path $SecretsPath $name
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $snapshot[$name] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    return $snapshot
}

function Write-XacionaAcceptanceReport {
    param([string]$Path, [object]$Report)
    $directory = Split-Path -Parent $Path
    New-Item -ItemType Directory -Path $directory -Force -Confirm:$false | Out-Null
    $temporary = $Path + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $Report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $temporary -Encoding UTF8 -Confirm:$false
        Move-Item -LiteralPath $temporary -Destination $Path -Force -Confirm:$false
    }
    finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force -Confirm:$false -ErrorAction SilentlyContinue }
    }
}

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$reportDirectory = Join-Path $projectRoot 'tests\windows\reports'
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $ReportPath = Join-Path $reportDirectory ('PG-2-acceptance-' + [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '.json')
}
$ReportPath = [System.IO.Path]::GetFullPath($ReportPath)
$report = [ordered]@{
    schema_version = 1
    phase = 'PG-2.9/PG-2.10'
    machine = $env:COMPUTERNAME
    started_at_utc = [DateTime]::UtcNow.ToString('o')
    operating_system = $null
    pester = 'NotRun'
    python_tests = 'NotRun'
    full_regression = 'NotRequested'
    normal_startup_smoke = 'NotRun'
    initial_postgresql_detection = 'NotRun'
    first_provisioning_run = 'NotRequested'
    second_provisioning_run = 'NotRequested'
    service_health = 'NotRun'
    database_idempotency = 'NotRun'
    credentials_preserved = 'NotRun'
    sqlite_data_preserved = 'NotRun'
    status = 'InProgress'
    notes = @()
}
$oldNoPause = $env:XACIONA_NO_PAUSE
$env:XACIONA_NO_PAUSE = '1'
try {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
        throw 'PG-2 acceptance must run on a 64-bit Windows host.'
    }
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    $processor = Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1
    if ($null -eq $processor -or [int]$processor.Architecture -ne 9) {
        throw 'PG-2 acceptance is limited to AMD64/x64 Windows.'
    }
    $report.operating_system = [string]$os.Caption
    if ([string]$os.Caption -notmatch '(?i)Windows 11|Windows Server 2022|Windows Server 2025') {
        throw "Unsupported Windows acceptance host: $($os.Caption)"
    }

    $bootstrapPath = Join-Path $projectRoot 'scripts\bootstrap\windows\bootstrap-xaciona.ps1'
    $bootstrap = & $bootstrapPath -InstallDevDependencies
    if ($null -eq $bootstrap -or $bootstrap.Status -ne 'Ready') {
        throw 'XACIONA first-run Python/dependency bootstrap did not reach Ready.'
    }
    $pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
        throw 'The XACIONA virtual environment was not created by the one-click bootstrap.'
    }

    # Include the per-user module root used by developer installations that
    # deliberately avoid the redirected OneDrive Documents module folder.
    $localModuleRoot = Join-Path $env:LOCALAPPDATA 'PowerShell\Modules'
    if (Test-Path -LiteralPath $localModuleRoot -PathType Container) {
        $existingModulePaths = @($env:PSModulePath -split [System.IO.Path]::PathSeparator)
        if ($localModuleRoot -notin $existingModulePaths) {
            $env:PSModulePath = $localModuleRoot + [System.IO.Path]::PathSeparator + $env:PSModulePath
        }
    }
    $pesterModule = Get-Module -ListAvailable -Name Pester |
        Where-Object { $_.Version -ge [version]'5.0' } |
        Sort-Object Version -Descending | Select-Object -First 1
    if ($null -eq $pesterModule) {
        throw 'Pester 5 or newer is required for PG-2 Windows acceptance. Install it for the test operator, not for end users.'
    }
    Import-Module -Name $pesterModule.Path -Force -ErrorAction Stop
    $pesterPath = Join-Path $projectRoot 'tests\database_provisioning\powershell'
    $pesterResult = Invoke-Pester -Path $pesterPath -PassThru
    if ($null -eq $pesterResult -or $pesterResult.Result -ne 'Passed' -or
        [int]$pesterResult.TotalCount -le 0 -or
        [int]$pesterResult.PassedCount -ne [int]$pesterResult.TotalCount -or
        [int]$pesterResult.FailedCount -gt 0) {
        throw 'The PowerShell/Pester provisioning suite did not pass every discovered test.'
    }
    $report.pester = [string]$pesterResult.PassedCount + 'Passed/' + [string]$pesterResult.FailedCount + 'Failed'

    & $pythonPath -m pytest (Join-Path $projectRoot 'tests\database') (Join-Path $projectRoot 'tests\database_provisioning') -q
    if ($LASTEXITCODE -ne 0) { throw 'Focused Python database/provisioning tests failed.' }
    $report.python_tests = 'Passed'

    if ($RunFullRegression) {
        & $pythonPath -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw 'The full application regression suite returned a non-zero exit code.' }
        $report.full_regression = 'Passed'
    }

    # --help exercises the same normal start.bat -> bootstrap -> project venv -> run.py
    # chain without initializing application data or starting a persistent server.
    $commandProcessor = if ($env:ComSpec) { $env:ComSpec } else { Join-Path $env:SystemRoot 'System32\cmd.exe' }
    $smokeProcess = Start-Process -FilePath $commandProcessor -ArgumentList '/d /c start.bat --help' `
        -WorkingDirectory $projectRoot -Wait -PassThru -NoNewWindow -ErrorAction Stop
    if ($smokeProcess.ExitCode -ne 0) { throw 'The normal start.bat one-click startup smoke test failed.' }
    $report.normal_startup_smoke = 'Passed'

    $detector = Join-Path $projectRoot 'scripts\database\windows\detect-postgresql.ps1'
    $initialText = (& $detector -AsJson | Out-String).Trim()
    $initialState = $initialText | ConvertFrom-Json -ErrorAction Stop
    $report.initial_postgresql_detection = [string]$initialState.Status

    if (-not $ProvisionPostgreSQL) {
        $report.notes += 'PostgreSQL provisioning was not executed. Re-run this harness with -ProvisionPostgreSQL on a disposable Windows VM to complete PG-2.10 runtime acceptance.'
        $report.status = 'AutomatedTestsPassed_RuntimeAcceptancePending'
    }
    else {
        Write-Warning 'The next step can install a PostgreSQL Windows service. Run only on a disposable test VM or a machine explicitly approved for XACIONA PostgreSQL provisioning.'
        if (-not $PSCmdlet.ShouldProcess("PostgreSQL service/database on $env:COMPUTERNAME", 'Install or initialize XACIONA PostgreSQL')) {
            $report.status = 'Cancelled'
            $report.notes += 'The operator did not approve PostgreSQL provisioning; no PostgreSQL installation was attempted.'
            return
        }
        $dataPath = Join-Path $projectRoot 'data'
        $sqliteBefore = Get-XacionaDataSnapshot -DataPath $dataPath
        $commandProcessor = if ($env:ComSpec) { $env:ComSpec } else { Join-Path $env:SystemRoot 'System32\cmd.exe' }
        $prepareProcess = Start-Process -FilePath $commandProcessor -ArgumentList '/d /c start.bat --prepare-postgresql' `
            -WorkingDirectory $projectRoot -Wait -PassThru -NoNewWindow -ErrorAction Stop
        if ($prepareProcess.ExitCode -ne 0) {
            throw "The first one-click PostgreSQL provisioning run failed with exit code $($prepareProcess.ExitCode)."
        }
        $report.first_provisioning_run = 'Passed'

        $serviceScript = Join-Path $projectRoot 'scripts\database\windows\ensure-postgresql-service.ps1'
        $serviceText = (& $serviceScript -Action Status -AsJson | Out-String).Trim()
        $serviceState = $serviceText | ConvertFrom-Json -ErrorAction Stop
        if ($serviceState.Status -ne 'Ready' -or -not $serviceState.PgIsReady -or
            $serviceState.TcpHost -ne '127.0.0.1') {
            throw 'The post-provision PostgreSQL service did not pass the expected loopback/readiness checks.'
        }
        $report.service_health = 'Passed'

        $secretsPath = Join-Path $env:LOCALAPPDATA 'XACIONA\Secrets'
        $credentialBefore = Get-XacionaCredentialSnapshot -SecretsPath $secretsPath
        $initializer = Join-Path $projectRoot 'scripts\database\windows\initialize-xaciona-database.ps1'
        $initText = (& $initializer -AsJson | Out-String).Trim()
        $initState = $initText | ConvertFrom-Json -ErrorAction Stop
        if ($initState.Status -ne 'AlreadyInitialized') {
            throw "Expected repeat initialization to report AlreadyInitialized, received '$($initState.Status)'."
        }
        $report.database_idempotency = 'Passed'

        $repeatProcess = Start-Process -FilePath $commandProcessor -ArgumentList '/d /c start.bat --prepare-postgresql' `
            -WorkingDirectory $projectRoot -Wait -PassThru -NoNewWindow -ErrorAction Stop
        if ($repeatProcess.ExitCode -ne 0) {
            throw "The second one-click PostgreSQL provisioning run failed with exit code $($repeatProcess.ExitCode)."
        }
        $report.second_provisioning_run = 'Passed'
        $credentialAfter = Get-XacionaCredentialSnapshot -SecretsPath $secretsPath
        if (-not (Test-XacionaSnapshotsEqual -Before $credentialBefore -After $credentialAfter)) {
            throw 'Protected PostgreSQL credential files changed during repeat provisioning. Credential rotation is not permitted during idempotent startup.'
        }
        $report.credentials_preserved = 'Passed'

        $sqliteAfter = Get-XacionaDataSnapshot -DataPath $dataPath
        if (-not (Test-XacionaSnapshotsEqual -Before $sqliteBefore -After $sqliteAfter)) {
            throw 'Existing XACIONA SQLite/application data changed during PostgreSQL provisioning.'
        }
        $report.sqlite_data_preserved = 'Passed'
        $report.status = 'Passed'
    }
}
catch {
    $report.status = 'Failed'
    $report.notes += [string]$_.Exception.Message
    throw
}
finally {
    if ($null -eq $oldNoPause) { Remove-Item Env:\XACIONA_NO_PAUSE -Confirm:$false -ErrorAction SilentlyContinue }
    else { $env:XACIONA_NO_PAUSE = $oldNoPause }
    $report.completed_at_utc = [DateTime]::UtcNow.ToString('o')
    Write-XacionaAcceptanceReport -Path $ReportPath -Report ([pscustomobject]$report)
    Write-Host ("PG-2 acceptance report: {0}" -f $ReportPath) -ForegroundColor Cyan
}
