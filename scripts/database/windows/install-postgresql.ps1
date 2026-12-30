[CmdletBinding()]
param(
    [string]$ManifestPath = '',
    [string]$InstallerPath,
    [string]$InstallationDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18'),
    [string]$DataDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18\data'),
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_-]{2,79}$')][string]$ServiceName = 'XacionaPostgreSQL18',
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_]{2,19}$')][string]$ServiceAccount = 'xaciona_pgsvc18',
    [string]$ExpectedUserSid,
    [switch]$Elevated,
    [switch]$ValidateModulesOnly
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

# Load the built-in utility module explicitly. Startup is launched with -NoProfile,
# and must not depend on implicit module auto-loading for Get-FileHash.
$utilityModuleManifest = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
if (-not (Test-Path -LiteralPath $utilityModuleManifest -PathType Leaf)) {
    throw "The built-in PowerShell utility module was not found: $utilityModuleManifest"
}
Import-Module -Name $utilityModuleManifest -Scope Local -ErrorAction Stop
if (-not (Get-Command -Name Get-FileHash -ErrorAction SilentlyContinue)) {
    throw 'The built-in Microsoft.PowerShell.Utility module did not provide Get-FileHash.'
}

# Authenticode and ACL commands are supplied by Microsoft.PowerShell.Security,
# declared as a RequiredModule and invoked with explicit module qualification.

function Import-XacionaModuleInfo {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [ValidateNotNullOrEmpty()]
        [string]$LiteralPath
    )

    $fullPath = [System.IO.Path]::GetFullPath($LiteralPath)
    if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
        throw "Required XACIONA module file was not found: $fullPath"
    }

    $expectedName = [System.IO.Path]::GetFileNameWithoutExtension($fullPath)
    $expectedBase = [System.IO.Path]::GetDirectoryName($fullPath)

    # This helper is itself a function. -Global is intentional: -Scope Local
    # would put the imported module in this helper's temporary function scope.
    # Do not use -Force; this must reuse an already-loaded, matching module.
    $existing = @(
        Get-Module -Name $expectedName -All | Where-Object {
            [System.StringComparer]::OrdinalIgnoreCase.Equals(
                [System.IO.Path]::GetFullPath([string]$_.ModuleBase), $expectedBase
            )
        }
    )

    if ($existing.Count -eq 0) {
        $null = Import-Module -Name $fullPath -Global -DisableNameChecking -ErrorAction Stop
        $existing = @(
            Get-Module -Name $expectedName -All | Where-Object {
                [System.StringComparer]::OrdinalIgnoreCase.Equals(
                    [System.IO.Path]::GetFullPath([string]$_.ModuleBase), $expectedBase
                )
            }
        )
    }

    if ($existing.Count -ne 1) {
        throw ("Expected exactly one loaded instance of module '{0}' from '{1}', but found {2}. Start a fresh XACIONA provisioning process; XACIONA will not force-reload a module with ambiguous scope." -f `
            $expectedName, $expectedBase, $existing.Count)
    }

    $moduleInfo = $existing[0]
    if ($moduleInfo -isnot [System.Management.Automation.PSModuleInfo]) {
        throw "PowerShell did not return a valid PSModuleInfo for '$fullPath'."
    }

    return $moduleInfo
}

function Get-XacionaNestedModuleInfo {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [System.Management.Automation.PSModuleInfo]$ParentModule,
        [Parameter(Mandatory)]
        [ValidateNotNullOrEmpty()]
        [string]$NestedModuleName,
        [Parameter(Mandatory)]
        [ValidateNotNullOrEmpty()]
        [string]$ExpectedModuleBase
    )

    $expectedBase = [System.IO.Path]::GetFullPath($ExpectedModuleBase)
    $nestedMatches = @(
        $ParentModule.NestedModules | Where-Object {
            $_.Name -eq $NestedModuleName -and
            [System.StringComparer]::OrdinalIgnoreCase.Equals(
                [System.IO.Path]::GetFullPath([string]$_.ModuleBase), $expectedBase
            )
        }
    )

    if ($nestedMatches.Count -ne 1) {
        $available = @($ParentModule.NestedModules | ForEach-Object {
            '{0} ({1})' -f $_.Name, $_.ModuleBase
        }) -join '; '
        throw ("Expected exactly one nested module '{0}' under '{1}' from '{2}', but found {3}. Available nested modules: {4}" -f `
            $NestedModuleName, $ParentModule.Name, $expectedBase, $nestedMatches.Count, $available)
    }

    return $nestedMatches[0]
}

$provisioningModulePath = Join-Path $scriptDirectory 'Xaciona.PostgreSQLProvisioning.psm1'
$credentialModulePath = Join-Path $scriptDirectory 'Xaciona.PostgreSQLCredentials.psd1'
foreach ($requiredModulePath in @($provisioningModulePath, $credentialModulePath)) {
    if (-not (Test-Path -LiteralPath $requiredModulePath -PathType Leaf)) {
        throw "A required XACIONA PostgreSQL module is missing: $requiredModulePath"
    }
}
$script:XacionaCredentialModule = Import-XacionaModuleInfo -LiteralPath $credentialModulePath
# The credential manifest loads PostgreSQLProvisioning exactly once as a
# NestedModule. Use that child PSModuleInfo instead of importing the same
# .psm1 again into a second scope.
$script:XacionaProvisioningModule = Get-XacionaNestedModuleInfo `
    -ParentModule $script:XacionaCredentialModule `
    -NestedModuleName 'Xaciona.PostgreSQLProvisioning' `
    -ExpectedModuleBase $scriptDirectory

function Invoke-XacionaModuleFunction {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][System.Management.Automation.PSModuleInfo]$Module,
        [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$FunctionName,
        [hashtable]$ArgumentTable = @{}
    )
    $functionInfo = $Module.ExportedFunctions[$FunctionName]
    if ($null -eq $functionInfo) {
        $available = @($Module.ExportedFunctions.Keys | ForEach-Object { [string]$_ }) -join ', '
        throw ("Required function '{0}' is not exported by module '{1}'. Available exports: {2}" -f `
            $FunctionName, $Module.Name, $available)
    }
    & $functionInfo @ArgumentTable
}

function Assert-XacionaModuleFunctionExports {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][System.Management.Automation.PSModuleInfo]$Module,
        [Parameter(Mandatory)][string[]]$FunctionNames
    )
    $available = @($Module.ExportedFunctions.Keys | ForEach-Object { [string]$_ })
    $missing = @($FunctionNames | Where-Object { $available -notcontains $_ })
    if ($missing.Count -gt 0) {
        throw ("Module '{0}' is missing required exported function(s): {1}" -f $Module.Name, ($missing -join ', '))
    }
}

Assert-XacionaModuleFunctionExports -Module $script:XacionaProvisioningModule -FunctionNames @(
    'Assert-XacionaInstallerManifest', 'Test-XacionaAuthenticodeSignature',
    'Get-XacionaSupportedWindowsHostProfile', 'New-XacionaRandomPassword',
    'Set-XacionaPrivateDirectoryAcl', 'Set-XacionaPrivateFileAcl',
    'Get-XacionaPostgreSQLServiceCommandDetails', 'Test-XacionaPostgreSQLVersion',
    'Get-XacionaTcpPortListeners'
)
Assert-XacionaModuleFunctionExports -Module $script:XacionaCredentialModule -FunctionNames @(
    'Get-OrCreate-XacionaProtectedCredential', 'ConvertTo-XacionaSqlLiteral'
)

function Test-IsAdministrator {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [System.Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Quote-ProcessArgument {
    param([Parameter(Mandatory)][string]$Value)
    if ($Value.Contains('"')) { throw 'A command argument contains an unsupported quote character.' }
    return '"' + $Value + '"'
}

function Get-DetectedPostgreSQLState {
    param(
        [Parameter(Mandatory)][string]$DetectorPath,
        [ValidateRange(1, 65535)][int]$Port = 5432
    )
    $jsonText = (& $DetectorPath -Port $Port -AsJson | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($jsonText)) { throw 'PostgreSQL detection returned no result.' }
    return ($jsonText | ConvertFrom-Json -ErrorAction Stop)
}

function Assert-InstallerArtifact {
    param(
        [Parameter(Mandatory)][string]$LiteralPath,
        [Parameter(Mandatory)]$Manifest
    )
    if (-not (Test-Path -LiteralPath $LiteralPath -PathType Leaf)) {
        throw 'The verified PostgreSQL installer file is missing.'
    }
    $item = Get-Item -LiteralPath $LiteralPath -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 -or
        $item.Length -le 0 -or $item.Length -gt [int64]$Manifest.installer.maximum_download_bytes) {
        throw 'The PostgreSQL installer cache entry is not a regular file or has an invalid size.'
    }
    $actualHash = (Get-FileHash -LiteralPath $LiteralPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne ([string]$Manifest.installer.sha256).ToLowerInvariant()) {
        throw 'The PostgreSQL installer no longer matches the pinned SHA-256.'
    }
    [void](Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
        -FunctionName 'Test-XacionaAuthenticodeSignature' -ArgumentTable @{ `
            LiteralPath = $LiteralPath; `
            ExpectedSignerSimpleName = [string]$Manifest.installer.authenticode.expected_signer_simple_name `
        })
}

function Assert-TargetDirectorySafe {
    param([Parameter(Mandatory)][string]$LiteralPath)
    if (-not (Test-Path -LiteralPath $LiteralPath)) { return }
    $item = Get-Item -LiteralPath $LiteralPath -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 -or -not $item.PSIsContainer) {
        throw "Installation target '$LiteralPath' is not a normal directory. Refusing to use it."
    }
    throw "Installation target '$LiteralPath' already exists. XACIONA will not overwrite or reinitialize it."
}

function Get-ServiceInstanceDetails {
    param([Parameter(Mandatory)][string]$Name)
    $service = Get-CimInstance -ClassName Win32_Service -Filter ("Name='{0}'" -f $Name.Replace("'", "''")) -ErrorAction Stop
    if ($null -eq $service) { return $null }
    return $service
}

if (-not [Environment]::Is64BitProcess) { throw 'Run PostgreSQL provisioning from 64-bit PowerShell on supported x64 Windows.' }
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA) -or [string]::IsNullOrWhiteSpace($env:ProgramData)) { throw 'Required Windows profile or ProgramData environment paths are unavailable.' }
$fullManifestPath = [System.IO.Path]::GetFullPath($ManifestPath)
if (-not (Test-Path -LiteralPath $fullManifestPath -PathType Leaf)) {
    throw "PostgreSQL installer manifest not found: $fullManifestPath"
}
$manifest = Get-Content -LiteralPath $fullManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Assert-XacionaInstallerManifest' -ArgumentTable @{ Manifest = $manifest } | Out-Null
if ($ValidateModulesOnly) {
    $versionAccepted = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
        -FunctionName 'Test-XacionaPostgreSQLVersion' -ArgumentTable @{ VersionText = '18.7' }
    $sqlLiteral = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule `
        -FunctionName 'ConvertTo-XacionaSqlLiteral' -ArgumentTable @{ Value = "XACIONA's module probe" }
    $portInventory = @(
        Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
            -FunctionName 'Get-XacionaTcpPortListeners' -ArgumentTable @{ Port = $Port }
    )
    if (-not $versionAccepted -or $sqlLiteral -ne "'XACIONA''s module probe'") {
        throw 'XACIONA PostgreSQL module preflight returned an unexpected helper result.'
    }
    [pscustomobject]@{
        Status = 'ModulePreflightPassed'
        ProvisioningModule = $script:XacionaProvisioningModule.Name
        CredentialModule = $script:XacionaCredentialModule.Name
        ManifestValidation = 'Passed'
        PortInspection = 'Passed'
        PortListenerCount = $portInventory.Count
        InstallerExecuted = $false
    }
    return
}
$InstallationDirectory = [System.IO.Path]::GetFullPath($InstallationDirectory)
$DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory)

if (-not $Elevated) {
    $expectedSidForElevation = [string][System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($InstallerPath) {
        Assert-InstallerArtifact -LiteralPath ([System.IO.Path]::GetFullPath($InstallerPath)) -Manifest $manifest
        $resolvedInstaller = [System.IO.Path]::GetFullPath($InstallerPath)
    }
    else {
        $resolver = Join-Path $scriptDirectory 'resolve-installer.ps1'
        $resolution = & $resolver
        if ($null -eq $resolution -or -not $resolution.InstallerPath) {
            throw 'Could not obtain a verified PostgreSQL installer from PG-2.3.'
        }
        $resolvedInstaller = [System.IO.Path]::GetFullPath([string]$resolution.InstallerPath)
    }
    Assert-InstallerArtifact -LiteralPath $resolvedInstaller -Manifest $manifest

    if (-not (Test-IsAdministrator)) {
        $engineName = if ($PSVersionTable.PSEdition -eq 'Core') { 'pwsh.exe' } else { 'powershell.exe' }
        $powershellPath = Join-Path $PSHOME $engineName
        $scriptPath = [System.IO.Path]::GetFullPath($PSCommandPath)
        $argumentParts = @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Quote-ProcessArgument $scriptPath),
            '-Elevated', '-ManifestPath', (Quote-ProcessArgument $fullManifestPath),
            '-InstallerPath', (Quote-ProcessArgument $resolvedInstaller),
            '-InstallationDirectory', (Quote-ProcessArgument $InstallationDirectory),
            '-DataDirectory', (Quote-ProcessArgument $DataDirectory),
            '-Port', [string]$Port, '-ServiceName', $ServiceName, '-ServiceAccount', $ServiceAccount,
            '-ExpectedUserSid', (Quote-ProcessArgument $expectedSidForElevation)
        )
        $argumentLine = $argumentParts -join ' '
        try {
            $child = Start-Process -FilePath $powershellPath -ArgumentList $argumentLine -Verb RunAs -Wait -PassThru
            exit [int]$child.ExitCode
        }
        catch {
            throw 'Administrator elevation was cancelled or could not be started. PostgreSQL was not installed.'
        }
    }

    # If the current PowerShell session is already elevated, avoid launching a
    # second UAC process and continue using this same Windows user profile.
    $InstallerPath = $resolvedInstaller
    $ExpectedUserSid = $expectedSidForElevation
}

if (-not (Test-IsAdministrator)) {
    throw 'The elevated installation worker did not receive administrator privileges.'
}
if ($ExpectedUserSid) {
    $elevatedUserSid = [string][System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($elevatedUserSid -ne $ExpectedUserSid) {
        throw 'UAC elevated under a different Windows account. XACIONA requires the same user profile for DPAPI credential ownership; rerun from an elevated session belonging to the original user.'
    }
}
$hostProfile = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaSupportedWindowsHostProfile'
Assert-InstallerArtifact -LiteralPath ([System.IO.Path]::GetFullPath($InstallerPath)) -Manifest $manifest

$detector = Join-Path $scriptDirectory 'detect-postgresql.ps1'
$inventory = Get-DetectedPostgreSQLState -DetectorPath $detector -Port $Port
if ($inventory.Status -eq 'Compatible' -and $inventory.InstanceCount -eq 1) {
    $existing = $inventory.Instances[0]
    $expectedBinaryDirectory = [System.IO.Path]::GetFullPath((Join-Path $InstallationDirectory 'bin'))
    $actualBinaryDirectory = [System.IO.Path]::GetFullPath([string]$existing.BinaryDirectory)
    $actualDataDirectory = [System.IO.Path]::GetFullPath([string]$existing.DataDirectory)
    if (-not [string]::Equals([string]$existing.ServiceName, $ServiceName, [StringComparison]::OrdinalIgnoreCase) -or
        -not $actualBinaryDirectory.Equals($expectedBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -or
        -not $actualDataDirectory.Equals($DataDirectory, [StringComparison]::OrdinalIgnoreCase) -or
        [int]$existing.Port -ne $Port) {
        throw 'A compatible PostgreSQL installation exists, but it is not the exact XACIONA-managed service and paths. XACIONA will not automatically adopt or modify it.'
    }
    $serviceManager = Join-Path $scriptDirectory 'ensure-postgresql-service.ps1'
    $serviceResult = & $serviceManager -Action EnsureRunning -ServiceName $ServiceName `
        -InstallationDirectory $InstallationDirectory -DataDirectory $DataDirectory `
        -ServiceAccount $ServiceAccount -Port $Port -AsJson
    $serviceResultObject = ($serviceResult | Out-String).Trim() | ConvertFrom-Json -ErrorAction Stop
    if ($serviceResultObject.Status -ne 'Ready') {
        throw 'The existing XACIONA PostgreSQL installation was detected, but its service did not pass PG-2.5 readiness checks.'
    }
    $result = [pscustomobject]@{
        Status = 'AlreadyInstalled'
        Installed = $false
        ReusedExistingInstallation = $true
        Version = $existing.Version
        ServiceName = $existing.ServiceName
        ServiceState = [string]$serviceResultObject.ServiceState
        ServiceReadiness = [string]$serviceResultObject.Status
        DataDirectory = $existing.DataDirectory
        Port = $existing.Port
        Host = $hostProfile
        InstallerExecuted = $false
    }
    $result
    return
}
if ($inventory.Status -ne 'NotInstalled' -or [int]$inventory.InstanceCount -ne 0) {
    throw ("PostgreSQL installation blocked by safe-detection status '{0}'. No existing installation was changed. Resolve the detected condition before installing." -f $inventory.Status)
}

# The selected port must be free on every interface. Use the .NET listener
# inventory helper, not NetTCPIP module auto-loading. The
# API reports IPv4 and IPv6 listening endpoints and returns an empty array only
# when the inventory completed successfully and found no listener.
try {
    $portListeners = @(
        Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
            -FunctionName 'Get-XacionaTcpPortListeners' -ArgumentTable @{ Port = $Port }
    )
}
catch {
    $rootException = $_.Exception.GetBaseException()
    $detail = '{0}: {1}' -f $rootException.GetType().FullName, $rootException.Message
    throw ("XACIONA could not reliably inspect listening TCP port {0}. Installation is blocked rather than assuming the port is free. Listener inspection error: {1}" -f $Port, $detail)
}
if ($portListeners.Count -gt 0) {
    $endpoints = @($portListeners | ForEach-Object { $_.ToString() } | Sort-Object -Unique)
    throw ("TCP port {0} is already in use by listener endpoint(s): {1}. XACIONA will not stop or reconfigure those processes." -f $Port, ($endpoints -join ', '))
}

$existingServiceAccount = @(Get-CimInstance -ClassName Win32_UserAccount `
    -Filter ("LocalAccount=TRUE AND Name='{0}'" -f $ServiceAccount.Replace("'", "''")) -ErrorAction Stop)
if ($existingServiceAccount.Count -gt 0) {
    throw ("The dedicated Windows service account '{0}' already exists but no compatible PostgreSQL cluster was detected. Refusing to reset or reuse an account whose password/ownership is unknown." -f $ServiceAccount)
}

Assert-TargetDirectorySafe -LiteralPath $InstallationDirectory
Assert-TargetDirectorySafe -LiteralPath $DataDirectory
$installationParent = Split-Path -Parent $InstallationDirectory
$dataParent = Split-Path -Parent $DataDirectory
New-Item -ItemType Directory -Path $installationParent -Force | Out-Null
New-Item -ItemType Directory -Path $dataParent -Force | Out-Null
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'LOCALAPPDATA is unavailable; cannot securely store the PostgreSQL bootstrap credential.' }
$profileXacionaRoot = Join-Path $env:LOCALAPPDATA 'XACIONA'
New-Item -ItemType Directory -Path $profileXacionaRoot -Force | Out-Null
$profileRootItem = Get-Item -LiteralPath $profileXacionaRoot -Force
if (($profileRootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw 'The per-user XACIONA profile directory must not be a reparse point.'
}
$credential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-OrCreate-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'postgres' }
$superPassword = [string]$credential.PlainText
$servicePassword = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'New-XacionaRandomPassword'
$programDataXacionaRoot = Join-Path $env:ProgramData 'XACIONA'
New-Item -ItemType Directory -Path $programDataXacionaRoot -Force | Out-Null
$programDataRootItem = Get-Item -LiteralPath $programDataXacionaRoot -Force
if (($programDataRootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw 'The ProgramData XACIONA directory must not be a junction, symlink, or other reparse point.'
}
$stagingRoot = Join-Path $programDataXacionaRoot 'Provisioning'
New-Item -ItemType Directory -Path $stagingRoot -Force | Out-Null
$stagingItem = Get-Item -LiteralPath $stagingRoot -Force
if (($stagingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw 'PostgreSQL provisioning staging directory must not be a reparse point.'
}
Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Set-XacionaPrivateDirectoryAcl' -ArgumentTable @{ LiteralPath = $stagingRoot } | Out-Null
$runDirectory = Join-Path $stagingRoot ([guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $runDirectory -Force | Out-Null
Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Set-XacionaPrivateDirectoryAcl' -ArgumentTable @{ LiteralPath = $runDirectory } | Out-Null
$optionFilePath = Join-Path $runDirectory 'edb-installer.options'
$debugTracePath = Join-Path $runDirectory 'edb-installer.debugtrace'
$failureTracePath = $null

try {
    # EDB PostgreSQL 18 already defaults to C:\Program Files\PostgreSQL\18.
    # When XACIONA uses that exact default, omit `prefix` entirely instead of
    # sending the path through the option file. This avoids the recurring EDB
    # parser error reported as: Unknown option: -- C:\Program Files\PostgreSQL\18.
    # Custom installation directories still use the documented `prefix=` entry.
    $edbDefaultPrefix = [System.IO.Path]::GetFullPath((Join-Path $env:ProgramFiles 'PostgreSQL\18'))
    $useEdbDefaultPrefix = [string]::Equals(
        $InstallationDirectory,
        $edbDefaultPrefix,
        [System.StringComparison]::OrdinalIgnoreCase
    )
    if ($useEdbDefaultPrefix) {
        Write-Host ("Using EDB's built-in installation directory; omitting the explicit prefix option: {0}" -f $InstallationDirectory)
    }
    else {
        Write-Host ("Using the configured custom PostgreSQL installation directory: {0}" -f $InstallationDirectory)
    }

    $optionLines = @(
        'mode=unattended',
        'unattendedmodeui=none'
    )
    if (-not $useEdbDefaultPrefix) {
        $optionLines += 'prefix=' + $InstallationDirectory
    }
    $optionLines += @(
        'datadir=' + $DataDirectory,
        'serverport=' + $Port,
        'superaccount=postgres',
        'superpassword=' + $superPassword,
        'serviceaccount=' + $ServiceAccount,
        'servicepassword=' + $servicePassword,
        'servicename=' + $ServiceName,
        'enable-components=server,commandlinetools',
        'create_shortcuts=0',
        'install_runtimes=1',
        'enable_acledit=1'
    )
    foreach ($line in $optionLines) {
        if ($line -match '[\r\n]') { throw 'Installer option values cannot contain line breaks.' }
    }
    [System.IO.File]::WriteAllLines($optionFilePath, [string[]]$optionLines, [System.Text.Encoding]::ASCII)
    Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Set-XacionaPrivateFileAcl' -ArgumentTable @{ LiteralPath = $optionFilePath } | Out-Null

    Write-Host 'Installing the verified PostgreSQL server in unattended mode...'
    # EDB's option file is a plain properties file: one key=value pair per
    # line, with values left unquoted (including Windows paths containing spaces).
    # Keep installation settings and secrets in that ACL-protected file. EDB
    # documents debuglevel/debugtrace as installer command-line switches, so pass
    # those separately. The debug trace stays inside this ACL-protected run
    # directory and is moved to the protected diagnostics directory on failure.
    # The option file itself is always deleted in finally.
    $installerArguments = @(
        '--optionfile'
        (Quote-ProcessArgument -Value $optionFilePath)
        '--debuglevel'
        '4'
        '--debugtrace'
        (Quote-ProcessArgument -Value $debugTracePath)
    ) -join ' '
    $process = Start-Process -FilePath ([System.IO.Path]::GetFullPath($InstallerPath)) `
        -ArgumentList $installerArguments -Wait -PassThru -WindowStyle Hidden -ErrorAction Stop
    if ([int]$process.ExitCode -ne 0) {
        if (Test-Path -LiteralPath $debugTracePath -PathType Leaf) {
            $diagnosticsDirectory = Join-Path $stagingRoot 'Diagnostics'
            New-Item -ItemType Directory -Path $diagnosticsDirectory -Force | Out-Null
            Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
                -FunctionName 'Set-XacionaPrivateDirectoryAcl' -ArgumentTable @{ LiteralPath = $diagnosticsDirectory } | Out-Null
            $traceName = 'postgresql-installer-{0}.debugtrace' -f [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
            $failureTracePath = Join-Path $diagnosticsDirectory $traceName
            Move-Item -LiteralPath $debugTracePath -Destination $failureTracePath -ErrorAction Stop
            Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
                -FunctionName 'Set-XacionaPrivateFileAcl' -ArgumentTable @{ LiteralPath = $failureTracePath } | Out-Null
        }
        if ($failureTracePath) {
            throw ("EDB PostgreSQL installer returned exit code {0}. A protected diagnostic trace was saved to: {1}. The trace may contain sensitive configuration values; do not share it without redacting secrets." -f $process.ExitCode, $failureTracePath)
        }
        throw ("EDB PostgreSQL installer returned exit code {0}. No diagnostic trace was produced. The installer was not retried and no existing cluster was touched." -f $process.ExitCode)
    }

    $serviceInfo = Get-ServiceInstanceDetails -Name $ServiceName
    if ($null -eq $serviceInfo) {
        throw 'The EDB installer returned success, but the expected XACIONA PostgreSQL Windows service was not registered.'
    }
    $serviceDetails = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaPostgreSQLServiceCommandDetails' -ArgumentTable @{ PathName = [string]$serviceInfo.PathName }
    $expectedBinaryDirectory = Join-Path $InstallationDirectory 'bin'
    if (-not $serviceDetails.BinaryDirectory.Equals($expectedBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -or
        -not $serviceDetails.DataDirectory.Equals($DataDirectory, [StringComparison]::OrdinalIgnoreCase) -or
        ($serviceDetails.ServiceName -and $serviceDetails.ServiceName -ne $ServiceName)) {
        throw 'The registered PostgreSQL service does not point to the installation and data directories requested by XACIONA.'
    }
    $pgVersionPath = Join-Path $DataDirectory 'PG_VERSION'
    if (-not (Test-Path -LiteralPath $pgVersionPath -PathType Leaf)) {
        throw 'PostgreSQL service was registered, but the data directory does not contain PG_VERSION.'
    }
    $clusterMajor = (Get-Content -LiteralPath $pgVersionPath -Raw).Trim()
    if ($clusterMajor -ne [string]$manifest.release.major) {
        throw "The initialized PostgreSQL cluster major version '$clusterMajor' does not match the approved major version."
    }
    $postgresExecutable = Join-Path $expectedBinaryDirectory 'postgres.exe'
    if (-not (Test-Path -LiteralPath $postgresExecutable -PathType Leaf)) {
        throw 'The PostgreSQL server executable is missing after installation.'
    }
    $binaryVersionInfo = (Get-Item -LiteralPath $postgresExecutable).VersionInfo
    $binaryVersionText = [string]$binaryVersionInfo.ProductVersion
    if ([string]::IsNullOrWhiteSpace($binaryVersionText)) { $binaryVersionText = [string]$binaryVersionInfo.FileVersion }
    if (-not (Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Test-XacionaPostgreSQLVersion' -ArgumentTable @{ VersionText = $binaryVersionText })) {
        throw 'The installed PostgreSQL server binary version does not meet the pinned compatibility policy.'
    }

    # Apply PG-2.5 hardening and readiness checks immediately after installation,
    # before reporting the newly installed server as ready.
    $serviceManager = Join-Path $scriptDirectory 'ensure-postgresql-service.ps1'
    $serviceResult = & $serviceManager -Action EnsureRunning -ServiceName $ServiceName `
        -InstallationDirectory $InstallationDirectory -DataDirectory $DataDirectory `
        -ServiceAccount $ServiceAccount -Port $Port -AsJson
    $serviceResultObject = ($serviceResult | Out-String).Trim() | ConvertFrom-Json -ErrorAction Stop
    if ($serviceResultObject.Status -ne 'Ready') {
        throw 'PostgreSQL was installed, but PG-2.5 service hardening/readiness checks did not reach Ready.'
    }

    $serviceInfo = Get-ServiceInstanceDetails -Name $ServiceName
    $result = [pscustomobject]@{
        Status = 'Installed'
        Installed = $true
        ReusedExistingInstallation = $false
        Version = $binaryVersionText
        ServiceName = $ServiceName
        ServiceState = [string]$serviceInfo.State
        ServiceReadiness = [string]$serviceResultObject.Status
        ServiceAccount = [string]$serviceInfo.StartName
        InstallationDirectory = $InstallationDirectory
        DataDirectory = $DataDirectory
        Port = $Port
        Host = $hostProfile
        BootstrapCredentialPath = $credential.Path
        BootstrapCredentialProtectedWith = 'Windows DPAPI (current user)'
        BootstrapCredentialReused = [bool]$credential.Reused
        InstallerExecuted = $true
    }
    Write-Host 'PostgreSQL installation and service-registration checks completed.'
    $result
}
finally {
    # The service account password is held only in the protected option file and
    # the installer process. PostgreSQL/SCM retains the account configuration;
    # XACIONA does not need the plaintext Windows service-account password.
    $superPassword = $null
    $servicePassword = $null
    $optionLines = $null
    if ($null -ne $credential) {
        $credential.PlainText = $null
        $credential.SecureString.Dispose()
    }
    if (Test-Path -LiteralPath $runDirectory -PathType Container) {
        Remove-Item -LiteralPath $runDirectory -Recurse -Force -ErrorAction SilentlyContinue
    }
}
