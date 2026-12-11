[CmdletBinding()]
param(
    [string]$ManifestPath = '',
    [string]$InstallationDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18'),
    [string]$DataDirectory = (Join-Path $env:ProgramData 'XACIONA\PostgreSQL\18\data'),
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_-]{2,79}$')][string]$ServiceName = 'XacionaPostgreSQL18',
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_]{2,19}$')][string]$ServiceAccount = 'xaciona_pgsvc18',
    [ValidateRange(10, 300)][int]$ReadyTimeoutSeconds = 90,
    [ValidateRange(10, 300)][int]$CommandTimeoutSeconds = 90,
    [switch]$Elevated,
    [string]$ExpectedUserSid,
    [switch]$AsJson
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Resolve this script's directory after parameter binding. Automatic variables
# such as $PSScriptRoot are not reliable in parameter default expressions.
$scriptDirectory = $null
if (-not [string]::IsNullOrWhiteSpace($PSCommandPath)) {
    $scriptDirectory = [System.IO.Path]::GetDirectoryName([System.IO.Path]::GetFullPath($PSCommandPath))
}
if ([string]::IsNullOrWhiteSpace($scriptDirectory)) {
    $scriptDirectory = $PSScriptRoot
}
if ([string]::IsNullOrWhiteSpace($scriptDirectory)) {
    throw 'Could not determine the directory containing this XACIONA provisioning script.'
}
if ([string]::IsNullOrWhiteSpace($ManifestPath)) {
    $ManifestPath = Join-Path $scriptDirectory '..\common\installer-manifest.json'
}
$ManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)

function Test-XacionaAdministrator {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [System.Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
}

function ConvertTo-XacionaQuotedArgument {
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Value)
    if ($Value.Contains('"')) {
        throw 'A provisioning argument contains an unsupported quote character.'
    }
    return '"' + $Value + '"'
}

function Write-XacionaStage {
    param([Parameter(Mandatory)][int]$Number, [Parameter(Mandatory)][string]$Message)
    Write-Host (('[{0}/8] {1}' -f $Number, $Message)) -ForegroundColor Cyan
}

function Invoke-XacionaJsonScript {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][hashtable]$Arguments,
        [Parameter(Mandatory)][string]$Description
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw ("Required {0} script is missing: {1}" -f $Description, $Path)
    }
    $raw = (& $Path @Arguments | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($raw)) {
        throw ("The {0} script returned no status output." -f $Description)
    }
    try {
        return ($raw | ConvertFrom-Json -ErrorAction Stop)
    }
    catch {
        throw ("The {0} script returned invalid JSON status output." -f $Description)
    }
}

function Invoke-XacionaElevation {
    param([Parameter(Mandatory)][string]$OriginalUserSid)

    if (-not [Environment]::Is64BitProcess) {
        throw 'PostgreSQL provisioning requires 64-bit PowerShell. Run start.bat from a normal 64-bit Windows session.'
    }

    $engineName = if ($PSVersionTable.PSEdition -eq 'Core') { 'pwsh.exe' } else { 'powershell.exe' }
    $enginePath = Join-Path $PSHOME $engineName
    if (-not (Test-Path -LiteralPath $enginePath -PathType Leaf)) {
        throw 'Could not locate the current 64-bit PowerShell executable for administrator elevation.'
    }

    $fullManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)
    $fullInstallPath = [System.IO.Path]::GetFullPath($InstallationDirectory)
    $fullDataPath = [System.IO.Path]::GetFullPath($DataDirectory)
    $scriptPath = [System.IO.Path]::GetFullPath($PSCommandPath)
    $argumentParts = @(
        '-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass',
        '-File', (ConvertTo-XacionaQuotedArgument $scriptPath),
        '-Elevated',
        '-ExpectedUserSid', (ConvertTo-XacionaQuotedArgument $OriginalUserSid),
        '-ManifestPath', (ConvertTo-XacionaQuotedArgument $fullManifestPath),
        '-InstallationDirectory', (ConvertTo-XacionaQuotedArgument $fullInstallPath),
        '-DataDirectory', (ConvertTo-XacionaQuotedArgument $fullDataPath),
        '-Port', [string]$Port,
        '-ServiceName', $ServiceName,
        '-ServiceAccount', $ServiceAccount,
        '-ReadyTimeoutSeconds', [string]$ReadyTimeoutSeconds,
        '-CommandTimeoutSeconds', [string]$CommandTimeoutSeconds
    )
    if ($AsJson) { $argumentParts += '-AsJson' }

    try {
        $child = Start-Process -FilePath $enginePath -ArgumentList ($argumentParts -join ' ') `
            -Verb RunAs -Wait -PassThru -ErrorAction Stop
        return [int]$child.ExitCode
    }
    catch {
        throw 'Administrator elevation was cancelled or could not be started. No PostgreSQL provisioning actions were performed.'
    }
}

# This workflow is deliberately Windows-only. start.sh provides guidance on
# Linux/macOS without attempting to invoke Windows installers or service APIs.
if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
    throw 'The automated XACIONA PostgreSQL provisioning workflow supports 64-bit Windows only.'
}
if (-not [Environment]::Is64BitProcess) {
    throw 'The automated XACIONA PostgreSQL provisioning workflow requires 64-bit PowerShell. Use the start.bat launcher from a 64-bit Windows session.'
}

$currentSid = [string][System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
if (Test-XacionaAdministrator) {
    if ($ExpectedUserSid -and $currentSid -ne $ExpectedUserSid) {
        throw 'UAC elevated under a different Windows account. XACIONA requires the same Windows identity for DPAPI CurrentUser credentials; rerun using the original account.'
    }
}
else {
    if ($Elevated) {
        throw 'The elevated provisioning worker did not receive administrator privileges.'
    }
    Write-Host 'Administrator permission is required to manage the PostgreSQL Windows service.'
    Write-Host 'Windows will display a UAC prompt. XACIONA will require the same Windows account for DPAPI credential ownership.'
    try {
        $elevatedExitCode = Invoke-XacionaElevation -OriginalUserSid $currentSid
        exit $elevatedExitCode
    }
    catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
        exit 5
    }
}

$ManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)
$InstallationDirectory = [System.IO.Path]::GetFullPath($InstallationDirectory)
$DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory)
$windowsScripts = $scriptDirectory
$detectorPath = Join-Path $windowsScripts 'detect-postgresql.ps1'
$resolverPath = Join-Path $windowsScripts 'resolve-installer.ps1'
$installerPath = Join-Path $windowsScripts 'install-postgresql.ps1'
$servicePath = Join-Path $windowsScripts 'ensure-postgresql-service.ps1'
$initializerPath = Join-Path $windowsScripts 'initialize-xaciona-database.ps1'

$result = $null
try {
    if (-not (Test-Path -LiteralPath $ManifestPath -PathType Leaf)) {
        throw "PostgreSQL installer manifest is missing: $ManifestPath"
    }
    foreach ($scriptPath in @($detectorPath, $resolverPath, $installerPath, $servicePath, $initializerPath)) {
        if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
            throw "A required PostgreSQL provisioning component is missing: $scriptPath"
        }
    }

    Write-Host ''
    Write-Host '========================================' -ForegroundColor DarkCyan
    Write-Host '       XACIONA POSTGRESQL SETUP' -ForegroundColor Cyan
    Write-Host '========================================' -ForegroundColor DarkCyan

    Write-XacionaStage -Number 1 -Message 'Detecting PostgreSQL installation...'
    $inventory = Invoke-XacionaJsonScript -Path $detectorPath -Arguments @{
        ManifestPath = $ManifestPath
        AsJson = $true
    } -Description 'PostgreSQL detection'
    Write-Host ("      Detection status: {0}; instances: {1}." -f $inventory.Status, $inventory.InstanceCount)

    $newInstallation = $false
    $installationMethod = 'Reused'
    if ($inventory.Status -eq 'NotInstalled' -and [int]$inventory.InstanceCount -eq 0) {
        $newInstallation = $true
        Write-XacionaStage -Number 2 -Message 'Verifying the approved PostgreSQL installer...'
        $resolution = Invoke-XacionaJsonScript -Path $resolverPath -Arguments @{
            ManifestPath = $ManifestPath
            AsJson = $true
        } -Description 'PostgreSQL installer resolver'
        if ($resolution.Status -ne 'Verified' -or -not $resolution.InstallerPath -or $resolution.Executed) {
            throw 'The PostgreSQL installer was not verified or the resolver reported an unexpected execution state.'
        }
        Write-Host ("      PostgreSQL {0} installer verified; SHA-256 and Authenticode checks passed." -f $resolution.Version) -ForegroundColor Green

        Write-XacionaStage -Number 3 -Message 'Installing PostgreSQL in unattended mode...'
        $installOutput = @(& $installerPath -ManifestPath $ManifestPath `
            -InstallerPath ([string]$resolution.InstallerPath) `
            -InstallationDirectory $InstallationDirectory -DataDirectory $DataDirectory `
            -Port $Port -ServiceName $ServiceName -ServiceAccount $ServiceAccount)
        $installResult = @($installOutput | Where-Object { $null -ne $_ } | Select-Object -Last 1)
        if ($installResult.Count -eq 0 -or $installResult[0].Status -notin @('Installed', 'AlreadyInstalled')) {
            throw 'The PostgreSQL installer did not return a successful installation status.'
        }
        if ($installResult[0].ServiceReadiness -ne 'Ready') {
            throw 'PostgreSQL installation completed without a verified ready service.'
        }
        $installationMethod = [string]$installResult[0].Status
        Write-Host ("      Installation status: {0}." -f $installResult[0].Status) -ForegroundColor Green
    }
    elseif ($inventory.Status -eq 'Compatible' -and [int]$inventory.InstanceCount -eq 1 -and $inventory.CanReuse) {
        $existing = $inventory.Instances[0]
        $expectedBinaryDirectory = [System.IO.Path]::GetFullPath((Join-Path $InstallationDirectory 'bin'))
        $detectedBinaryDirectory = [System.IO.Path]::GetFullPath([string]$existing.BinaryDirectory)
        $detectedDataDirectory = [System.IO.Path]::GetFullPath([string]$existing.DataDirectory)
        if (-not [string]::Equals([string]$existing.ServiceName, $ServiceName, [StringComparison]::OrdinalIgnoreCase) -or
            -not [string]::Equals($detectedBinaryDirectory, $expectedBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -or
            -not [string]::Equals($detectedDataDirectory, $DataDirectory, [StringComparison]::OrdinalIgnoreCase) -or
            [int]$existing.Port -ne $Port) {
            throw 'A compatible PostgreSQL installation exists, but it is not the exact XACIONA-managed service and paths. XACIONA will not automatically adopt or reconfigure it.'
        }
        Write-XacionaStage -Number 2 -Message 'Compatible XACIONA installation found; installer download skipped.'
        Write-Host ("      Existing PostgreSQL {0} installation will be reused." -f $existing.Version) -ForegroundColor Green
        Write-XacionaStage -Number 3 -Message 'Installation already present; no installer changes required.'
    }
    else {
        throw ("PostgreSQL provisioning stopped safely. Detection status '{0}' with {1} instance(s) is not eligible for automatic installation or reuse. Resolve the detected condition manually; no existing installation was changed." -f $inventory.Status, $inventory.InstanceCount)
    }

    Write-XacionaStage -Number 4 -Message 'Checking and ensuring the XACIONA PostgreSQL service...'
    $serviceState = Invoke-XacionaJsonScript -Path $servicePath -Arguments @{
        Action = 'EnsureRunning'
        ServiceName = $ServiceName
        InstallationDirectory = $InstallationDirectory
        DataDirectory = $DataDirectory
        ServiceAccount = $ServiceAccount
        Port = $Port
        ReadyTimeoutSeconds = $ReadyTimeoutSeconds
        AsJson = $true
    } -Description 'PostgreSQL service manager'
    if ($serviceState.Status -ne 'Ready' -or $serviceState.ServiceName -ne $ServiceName -or
        [int]$serviceState.Port -ne $Port -or -not $serviceState.PgIsReady) {
        throw 'The XACIONA PostgreSQL Windows service did not reach the expected Ready state.'
    }
    Write-Host '      Windows service is running and PostgreSQL is accepting loopback connections.' -ForegroundColor Green

    Write-XacionaStage -Number 5 -Message 'Verifying PostgreSQL readiness and network policy...'
    if ($serviceState.TcpHost -ne '127.0.0.1' -or -not $serviceState.LocalOnlyConfigurationManaged -or
        -not $serviceState.ScramLoopbackAuthenticationManaged) {
        throw 'PostgreSQL readiness succeeded, but local-only/SCRAM service hardening was not confirmed.'
    }
    Write-Host ("      Ready on 127.0.0.1:{0}; SCRAM loopback authentication confirmed." -f $Port) -ForegroundColor Green

    Write-XacionaStage -Number 6 -Message 'Initializing/verifying the XACIONA database and roles...'
    $databaseState = Invoke-XacionaJsonScript -Path $initializerPath -Arguments @{
        InstallationDirectory = $InstallationDirectory
        DataDirectory = $DataDirectory
        Port = $Port
        ServiceName = $ServiceName
        ServiceAccount = $ServiceAccount
        CommandTimeoutSeconds = $CommandTimeoutSeconds
        AsJson = $true
    } -Description 'XACIONA database initializer'
    if ($databaseState.Status -notin @('Initialized', 'AlreadyInitialized') -or
        $databaseState.Database -ne 'xaciona' -or $databaseState.DatabaseOwner -ne 'xaciona_owner' -or
        $databaseState.CredentialProvider -ne 'Windows DPAPI CurrentUser' -or -not $databaseState.NoPasswordsLogged -or
        $databaseState.SQLiteChanged) {
        throw 'XACIONA database initialization returned a status that does not satisfy the PG-2.6/PG-2.7 provisioning contract.'
    }
    Write-Host ("      Database status: {0}; roles and authentication verified." -f $databaseState.Status) -ForegroundColor Green

    Write-XacionaStage -Number 7 -Message 'Verifying protected credential files...'
    $secretsDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\Secrets'
    $requiredCredentialFiles = @(
        'postgresql-superuser-bootstrap.dpapi',
        'postgresql-xaciona-app.dpapi',
        'postgresql-xaciona-migrator.dpapi',
        'postgresql-credential-index.json'
    )
    foreach ($credentialFile in $requiredCredentialFiles) {
        $credentialPath = Join-Path $secretsDirectory $credentialFile
        if (-not (Test-Path -LiteralPath $credentialPath -PathType Leaf)) {
            throw "A required protected PostgreSQL credential artifact is missing: $credentialFile"
        }
        $credentialItem = Get-Item -LiteralPath $credentialPath -Force
        if (($credentialItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "A protected PostgreSQL credential artifact is a reparse point: $credentialFile"
        }
    }
    if (-not [string]::Equals([System.IO.Path]::GetFullPath([string]$databaseState.CredentialIndex),
            [System.IO.Path]::GetFullPath((Join-Path $secretsDirectory 'postgresql-credential-index.json')),
            [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The database initializer reported a credential index outside the approved per-user secrets directory.'
    }
    Write-Host '      DPAPI credential artifacts are present; no password values were displayed.' -ForegroundColor Green

    Write-XacionaStage -Number 8 -Message 'Running final PostgreSQL health verification...'
    $finalState = Invoke-XacionaJsonScript -Path $servicePath -Arguments @{
        Action = 'Status'
        ServiceName = $ServiceName
        InstallationDirectory = $InstallationDirectory
        DataDirectory = $DataDirectory
        ServiceAccount = $ServiceAccount
        Port = $Port
        ReadyTimeoutSeconds = $ReadyTimeoutSeconds
        AsJson = $true
    } -Description 'Final PostgreSQL health check'
    if ($finalState.Status -ne 'Ready' -or -not $finalState.PgIsReady -or $finalState.TcpHost -ne '127.0.0.1' -or
        -not $finalState.LocalOnlyConfigurationManaged -or -not $finalState.ScramLoopbackAuthenticationManaged) {
        throw 'The final PostgreSQL service/database health check did not pass.'
    }

    $result = [pscustomobject]@{
        Status = 'Ready'
        ProvisioningMode = 'Explicit start.bat --prepare-postgresql'
        Installation = $installationMethod
        PostgreSQLVersion = $finalState.Version
        ServiceName = $ServiceName
        ServiceState = $finalState.ServiceState
        Database = 'xaciona'
        DatabaseInitialization = $databaseState.Status
        CredentialProvider = 'Windows DPAPI CurrentUser'
        CredentialArtifactsVerified = $true
        Host = '127.0.0.1'
        Port = $Port
        ApplicationBackendChanged = $false
        ActiveApplicationDatabase = 'SQLite'
        SQLiteChanged = $false
        CompletedAtUtc = [DateTime]::UtcNow.ToString('o')
    }

    Write-Host ''
    Write-Host '========================================' -ForegroundColor DarkCyan
    Write-Host '  POSTGRESQL READY FOR XACIONA PG-3' -ForegroundColor Green
    Write-Host '========================================' -ForegroundColor DarkCyan
    Write-Host 'The XACIONA application still uses SQLite until the PostgreSQL backend migration is completed.'
    if ($AsJson) { $result | ConvertTo-Json -Depth 6 }
    exit 0
}
catch {
    $safeMessage = [string]$_.Exception.Message
    if ([string]::IsNullOrWhiteSpace($safeMessage)) { $safeMessage = 'PostgreSQL provisioning failed for an unspecified reason.' }
    Write-Host ''
    Write-Host ('XACIONA PostgreSQL provisioning failed: ' + $safeMessage) -ForegroundColor Red
    Write-Host 'No automatic uninstall, database deletion, credential rotation, or SQLite migration was attempted.' -ForegroundColor Yellow
    if ($AsJson) {
        [pscustomobject]@{
            Status = 'Failed'
            Error = $safeMessage
            ApplicationBackendChanged = $false
            ActiveApplicationDatabase = 'SQLite'
            FailedAtUtc = [DateTime]::UtcNow.ToString('o')
        } | ConvertTo-Json -Depth 5
    }
    exit 1
}
