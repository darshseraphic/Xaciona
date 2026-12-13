[CmdletBinding()]
param(
    [string]$ManifestPath = '',
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [switch]$AsJson
)

Set-StrictMode -Version Latest
# XACIONA provisioning requires the inbox Windows PowerShell 5.1 modules only.
# Exclude inherited PowerShell 7 / WindowsApps / user module directories:
# conflicting Microsoft.PowerShell.Security copies can load duplicate
# ObjectSecurity extended type data and make Import-Module fail.
if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5) {
    throw 'XACIONA Windows provisioning requires Windows PowerShell 5.1.'
}
$xacionaWindowsPowerShellModules = Join-Path $PSHOME 'Modules'
if (-not (Test-Path -LiteralPath $xacionaWindowsPowerShellModules -PathType Container)) {
    throw "The inbox Windows PowerShell modules directory was not found: $xacionaWindowsPowerShellModules"
}
$env:PSModulePath = $xacionaWindowsPowerShellModules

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
$provisioningModulePath = Join-Path $scriptDirectory 'Xaciona.PostgreSQLProvisioning.psd1'
if (-not (Test-Path -LiteralPath $provisioningModulePath -PathType Leaf)) {
    throw "XACIONA PostgreSQL provisioning module was not found: $provisioningModulePath"
}

# These are standalone child scripts. Import into this script's local scope,
# never force-reload a shared module in the parent/orchestrator runspace.
$importedProvisioningModules = @(
    Import-Module -Name $provisioningModulePath -Scope Local -DisableNameChecking -PassThru -ErrorAction Stop
)
$matchingProvisioningModules = @(
    $importedProvisioningModules | Where-Object {
        $_ -is [System.Management.Automation.PSModuleInfo] -and
        $_.Name -eq 'Xaciona.PostgreSQLProvisioning' -and
        [System.StringComparer]::OrdinalIgnoreCase.Equals(
            [System.IO.Path]::GetFullPath([string]$_.ModuleBase),
            [System.IO.Path]::GetFullPath($scriptDirectory)
        )
    }
)
if ($matchingProvisioningModules.Count -ne 1) {
    throw ("Expected one local XACIONA PostgreSQL provisioning module from '{0}', but found {1}." -f `
        $scriptDirectory, $matchingProvisioningModules.Count)
}
$script:XacionaProvisioningModule = $matchingProvisioningModules[0]

function Invoke-XacionaModuleFunction {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [System.Management.Automation.PSModuleInfo]$Module,
        [Parameter(Mandatory)]
        [ValidateNotNullOrEmpty()]
        [string]$FunctionName,
        [hashtable]$ArgumentTable = @{}
    )

    $functionInfo = $Module.ExportedFunctions[$FunctionName]
    if ($null -eq $functionInfo) {
        $available = @($Module.ExportedFunctions.Keys | ForEach-Object { [string]$_ }) -join ', '
        throw ("Required function '{0}' is not exported by module '{1}'. Available exports: {2}" -f `
            $FunctionName, $Module.Name, $available)
    }

    # FunctionInfo is a CommandInfo object. Invoking it directly binds the call
    # to the specific module instance and avoids ambient name-resolution rules.
    & $functionInfo @ArgumentTable
}

function Get-PropertyValue {
    param($InputObject, [string]$Name)
    if ($null -eq $InputObject) { return $null }
    $property = $InputObject.PSObject.Properties[$Name]
    if ($null -ne $property) { return $property.Value }
    return $null
}

function Get-ServicePathParts {
    param([string]$PathName)
    $binary = $null
    $dataDirectory = $null
    if ($PathName -match '(?i)"(?<path>[^"]*\\pg_ctl\.exe)"') {
        $binary = $Matches['path']
    }
    elseif ($PathName -match '(?i)(?<path>[A-Z]:\\.*?\\pg_ctl\.exe)(?:\s|$)') {
        $binary = $Matches['path']
    }
    if ($PathName -match '(?i)-D\s+"(?<data>[^"]+)"') {
        $dataDirectory = $Matches['data']
    }
    elseif ($PathName -match '(?i)-D\s+(?<data>[^\s]+)') {
        $dataDirectory = $Matches['data']
    }
    if (-not $binary -and $PathName -match '(?i)"(?<path>[^"]*\\postgres\.exe)"') {
        $binary = Join-Path (Split-Path -Parent $Matches['path']) 'pg_ctl.exe'
    }
    if ($binary) {
        return [pscustomobject]@{
            BinaryDirectory = Split-Path -Parent $binary
            DataDirectory = $dataDirectory
        }
    }
    return $null
}

function Add-InstallationCandidate {
    param(
        [hashtable]$Candidates,
        [string]$BinaryDirectory,
        [string]$DataDirectory,
        [string]$ServiceName,
        [string]$ServiceState,
        [string]$ServicePath,
        [int]$ServiceProcessId = 0
    )
    if ([string]::IsNullOrWhiteSpace($BinaryDirectory)) { return }
    $fullBinaryDirectory = [System.IO.Path]::GetFullPath($BinaryDirectory).TrimEnd('\')
    $postgresExe = Join-Path $fullBinaryDirectory 'postgres.exe'
    if (-not (Test-Path -LiteralPath $postgresExe -PathType Leaf)) { return }

    # One PostgreSQL binary installation can host multiple independent clusters.
    # Identify candidates by service (preferred) or data directory, not by bin path alone.
    $existingKey = $null
    if ($ServiceName) {
        foreach ($candidateKey in $Candidates.Keys) {
            $existingCandidate = $Candidates[$candidateKey]
            if ($existingCandidate.BinaryDirectory.Equals($fullBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -and
                $existingCandidate.ServiceName -and
                $existingCandidate.ServiceName.Equals($ServiceName, [StringComparison]::OrdinalIgnoreCase)) {
                $existingKey = $candidateKey
                break
            }
        }
    }
    if (-not $existingKey -and $DataDirectory) {
        $normalizedDataDirectory = [System.IO.Path]::GetFullPath($DataDirectory).TrimEnd('\')
        foreach ($candidateKey in $Candidates.Keys) {
            $existingCandidate = $Candidates[$candidateKey]
            if ($existingCandidate.BinaryDirectory.Equals($fullBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -and
                $existingCandidate.DataDirectory -and
                $existingCandidate.DataDirectory.TrimEnd('\').Equals($normalizedDataDirectory, [StringComparison]::OrdinalIgnoreCase)) {
                $existingKey = $candidateKey
                break
            }
        }
    }

    # A generic PATH/standard-directory discovery should not create a duplicate
    # candidate when a service or registry entry has already identified this bin path.
    if (-not $ServiceName -and -not $DataDirectory) {
        foreach ($candidateKey in $Candidates.Keys) {
            if ($Candidates[$candidateKey].BinaryDirectory.Equals($fullBinaryDirectory, [StringComparison]::OrdinalIgnoreCase)) {
                return
            }
        }
    }

    $key = $existingKey
    if (-not $key) {
        $identity = if ($ServiceName) { 'service:' + $ServiceName.ToLowerInvariant() }
            elseif ($DataDirectory) { 'data:' + [System.IO.Path]::GetFullPath($DataDirectory).ToLowerInvariant() }
            else { 'unassociated' }
        $key = $fullBinaryDirectory.ToLowerInvariant() + '|' + $identity
    }
    if (-not $Candidates.ContainsKey($key)) {
        $Candidates[$key] = [ordered]@{
            BinaryDirectory = $fullBinaryDirectory
            PostgresExecutable = $postgresExe
            PgCtlExecutable = (Join-Path $fullBinaryDirectory 'pg_ctl.exe')
            PgIsReadyExecutable = (Join-Path $fullBinaryDirectory 'pg_isready.exe')
            DataDirectory = $null
            ServiceName = $null
            ServiceState = 'NotRegistered'
            ServicePath = $null
            ServiceProcessId = 0
        }
    }
    $candidate = $Candidates[$key]
    if ($DataDirectory) { $candidate.DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory) }
    if ($ServiceName) {
        $candidate.ServiceName = $ServiceName
        $candidate.ServiceState = $ServiceState
        $candidate.ServicePath = $ServicePath
        $candidate.ServiceProcessId = $ServiceProcessId
    }
}

function Get-PostgreSQLServiceInventory {
    $result = @()
    try {
        $services = Get-CimInstance -ClassName Win32_Service -ErrorAction Stop
    }
    catch {
        Write-Warning 'Windows service inventory could not be queried; registry and standard-path detection will continue.'
        return $result
    }
    foreach ($service in $services) {
        if ($service.Name -notmatch '(?i)postgres' -and $service.PathName -notmatch '(?i)pg_ctl\.exe|postgres\.exe') {
            continue
        }
        $parts = Get-ServicePathParts -PathName ([string]$service.PathName)
        if ($null -eq $parts) { continue }
        $result += [pscustomobject]@{
            Name = [string]$service.Name
            State = [string]$service.State
            PathName = [string]$service.PathName
            ProcessId = [int]$service.ProcessId
            BinaryDirectory = [string]$parts.BinaryDirectory
            DataDirectory = [string]$parts.DataDirectory
        }
    }
    return $result
}

function Get-PostgreSQLListenerOwner {
    param([int]$Port)
    # PID/path attribution is advisory. On Windows, a non-elevated caller may
    # be allowed to read Win32_Process.Name and ParentProcessId while
    # ExecutablePath is withheld for a service-owned process. Retain the
    # parent/process metadata so the detector can corroborate the listener
    # against the exact registered PostgreSQL service without guessing.
    try {
        if (-not (Get-Command -Name Get-NetTCPConnection -ErrorAction SilentlyContinue)) {
            Import-Module -Name NetTCPIP -Scope Local -ErrorAction Stop
        }
        $listener = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop |
            Select-Object -First 1
        if ($listener) {
            $processPath = $null
            $processName = $null
            $parentProcessId = 0
            try {
                $process = Get-CimInstance -ClassName Win32_Process `
                    -Filter ("ProcessId = {0}" -f [int]$listener.OwningProcess) -ErrorAction Stop
                if ($process) {
                    $processPath = [string]$process.ExecutablePath
                    $processName = [string]$process.Name
                    $parentProcessId = [int]$process.ParentProcessId
                }
            }
            catch { }
            return [pscustomobject]@{
                ProcessId = [int]$listener.OwningProcess
                ExecutablePath = $processPath
                ProcessName = $processName
                ParentProcessId = $parentProcessId
                LocalAddress = [string]$listener.LocalAddress
            }
        }
    }
    catch { }
    return $null
}

function Test-ListenerOwnedByDetectedService {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]$ListenerOwner,
        [Parameter(Mandatory)]$Candidate
    )

    # Safe fallback for the Windows access pattern where ExecutablePath is
    # blank for NetworkService-owned processes. This does NOT trust an unknown
    # listener generally: it requires the listening postgres.exe to be the
    # direct child of the exact running pg_ctl.exe service process, and
    # revalidates the service's registered binary and data-directory paths.
    if (-not [string]::IsNullOrWhiteSpace([string]$ListenerOwner.ExecutablePath)) {
        return $false
    }
    if ([string]$ListenerOwner.ProcessName -notmatch '(?i)^postgres\.exe$') {
        return $false
    }
    if ([int]$ListenerOwner.ProcessId -le 0 -or
        [int]$ListenerOwner.ParentProcessId -le 0 -or
        [int]$Candidate.ServiceProcessId -le 0 -or
        [int]$ListenerOwner.ParentProcessId -ne [int]$Candidate.ServiceProcessId -or
        [string]$Candidate.ServiceState -ne 'Running' -or
        [string]::IsNullOrWhiteSpace([string]$Candidate.ServiceName) -or
        [string]::IsNullOrWhiteSpace([string]$Candidate.ServicePath) -or
        [string]::IsNullOrWhiteSpace([string]$Candidate.DataDirectory)) {
        return $false
    }

    try {
        $serviceNameEscaped = ([string]$Candidate.ServiceName).Replace("'", "''")
        $service = Get-CimInstance -ClassName Win32_Service `
            -Filter ("Name='{0}'" -f $serviceNameEscaped) -ErrorAction Stop
        if ($null -eq $service -or
            [string]$service.State -ne 'Running' -or
            [int]$service.ProcessId -ne [int]$Candidate.ServiceProcessId -or
            [string]$service.PathName -cne [string]$Candidate.ServicePath) {
            return $false
        }

        $serviceParts = Get-ServicePathParts -PathName ([string]$service.PathName)
        if ($null -eq $serviceParts -or
            [string]::IsNullOrWhiteSpace([string]$serviceParts.DataDirectory)) {
            return $false
        }

        $expectedBinaryDirectory = [System.IO.Path]::GetFullPath([string]$Candidate.BinaryDirectory).TrimEnd([char[]]@([char]92))
        $registeredBinaryDirectory = [System.IO.Path]::GetFullPath([string]$serviceParts.BinaryDirectory).TrimEnd([char[]]@([char]92))
        $expectedDataDirectory = [System.IO.Path]::GetFullPath([string]$Candidate.DataDirectory).TrimEnd([char[]]@([char]92))
        $registeredDataDirectory = [System.IO.Path]::GetFullPath([string]$serviceParts.DataDirectory).TrimEnd([char[]]@([char]92))
        if (-not $expectedBinaryDirectory.Equals($registeredBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -or
            -not $expectedDataDirectory.Equals($registeredDataDirectory, [StringComparison]::OrdinalIgnoreCase)) {
            return $false
        }

        $serviceProcess = Get-CimInstance -ClassName Win32_Process `
            -Filter ("ProcessId = {0}" -f [int]$service.ProcessId) -ErrorAction Stop
        if ($null -eq $serviceProcess -or [string]$serviceProcess.Name -ine 'pg_ctl.exe') {
            return $false
        }
        if (-not [string]::IsNullOrWhiteSpace([string]$serviceProcess.ExecutablePath)) {
            $expectedPgCtl = [System.IO.Path]::GetFullPath((Join-Path $expectedBinaryDirectory 'pg_ctl.exe'))
            $actualPgCtl = [System.IO.Path]::GetFullPath([string]$serviceProcess.ExecutablePath)
            if (-not $expectedPgCtl.Equals($actualPgCtl, [StringComparison]::OrdinalIgnoreCase)) {
                return $false
            }
        }

        # Re-read the listener process to avoid relying only on stale inventory
        # captured before the service/process checks above.
        $listenerProcess = Get-CimInstance -ClassName Win32_Process `
            -Filter ("ProcessId = {0}" -f [int]$ListenerOwner.ProcessId) -ErrorAction Stop
        if ($null -eq $listenerProcess -or
            [string]$listenerProcess.Name -ine 'postgres.exe' -or
            [int]$listenerProcess.ParentProcessId -ne [int]$service.ProcessId) {
            return $false
        }
        if (-not [string]::IsNullOrWhiteSpace([string]$listenerProcess.ExecutablePath)) {
            $expectedPostgres = [System.IO.Path]::GetFullPath((Join-Path $expectedBinaryDirectory 'postgres.exe'))
            $actualPostgres = [System.IO.Path]::GetFullPath([string]$listenerProcess.ExecutablePath)
            if (-not $expectedPostgres.Equals($actualPostgres, [StringComparison]::OrdinalIgnoreCase)) {
                return $false
            }
        }
        return $true
    }
    catch {
        return $false
    }
}

function Get-RegistryInstallations {
    $result = @()
    $registryPath = 'HKLM:\SOFTWARE\PostgreSQL\Installations'
    if (-not (Test-Path -LiteralPath $registryPath)) { return $result }
    foreach ($key in (Get-ChildItem -LiteralPath $registryPath -ErrorAction SilentlyContinue)) {
        $properties = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction SilentlyContinue
        $baseDirectory = Get-PropertyValue $properties 'Base Directory'
        $dataDirectory = Get-PropertyValue $properties 'Data Directory'
        $serviceId = Get-PropertyValue $properties 'Service ID'
        if (-not $baseDirectory) { continue }
        $result += [pscustomobject]@{
            BinaryDirectory = Join-Path ([string]$baseDirectory) 'bin'
            DataDirectory = [string]$dataDirectory
            ServiceName = [string]$serviceId
        }
    }
    return $result
}

if ($env:OS -ne 'Windows_NT') {
    throw 'PostgreSQL Windows detection can only run on Windows.'
}
if (-not [Environment]::Is64BitOperatingSystem) {
    throw 'XACIONA PostgreSQL provisioning currently supports 64-bit Windows only.'
}
$hostProfile = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaSupportedWindowsHostProfile'

$manifestFullPath = [System.IO.Path]::GetFullPath($ManifestPath)
if (-not (Test-Path -LiteralPath $manifestFullPath -PathType Leaf)) {
    throw "PostgreSQL installer manifest was not found: $manifestFullPath"
}
$manifest = Get-Content -LiteralPath $manifestFullPath -Raw -Encoding UTF8 | ConvertFrom-Json
Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Assert-XacionaInstallerManifest' -ArgumentTable @{ Manifest = $manifest } | Out-Null
$requiredMajor = [int]$manifest.release.major
$minimumVersion = [string]$manifest.release.minimum_compatible_server_version
$requestedPortListeners = @(
    Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
        -FunctionName 'Get-XacionaTcpPortListeners' -ArgumentTable @{ Port = $Port }
)

$candidates = @{}
$services = @(Get-PostgreSQLServiceInventory)
foreach ($service in $services) {
    Add-InstallationCandidate -Candidates $candidates `
        -BinaryDirectory $service.BinaryDirectory `
        -DataDirectory $service.DataDirectory `
        -ServiceName $service.Name `
        -ServiceState $service.State `
        -ServicePath $service.PathName `
        -ServiceProcessId $service.ProcessId
}
foreach ($install in (Get-RegistryInstallations)) {
    $service = $services | Where-Object { $_.Name -eq $install.ServiceName } | Select-Object -First 1
    Add-InstallationCandidate -Candidates $candidates `
        -BinaryDirectory $install.BinaryDirectory `
        -DataDirectory $install.DataDirectory `
        -ServiceName $(if ($service) { $service.Name } else { $install.ServiceName }) `
        -ServiceState $(if ($service) { $service.State } else { 'NotRegistered' }) `
        -ServicePath $(if ($service) { $service.PathName } else { $null }) `
        -ServiceProcessId $(if ($service) { $service.ProcessId } else { 0 })
}

$scanRoots = @()
if ($env:ProgramFiles) { $scanRoots += (Join-Path $env:ProgramFiles 'PostgreSQL') }
if ($env:ProgramW6432) { $scanRoots += (Join-Path $env:ProgramW6432 'PostgreSQL') }
$scanRoots += 'C:\PostgreSQL'
foreach ($root in ($scanRoots | Select-Object -Unique)) {
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { continue }
    foreach ($versionDirectory in (Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue)) {
        Add-InstallationCandidate -Candidates $candidates `
            -BinaryDirectory (Join-Path $versionDirectory.FullName 'bin') `
            -DataDirectory $null -ServiceName $null -ServiceState $null -ServicePath $null
    }
}


$pathCommand = Get-Command 'postgres.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($pathCommand -and $pathCommand.Source) {
    Add-InstallationCandidate -Candidates $candidates `
        -BinaryDirectory (Split-Path -Parent $pathCommand.Source) `
        -DataDirectory $null -ServiceName $null -ServiceState $null -ServicePath $null
}

$detected = @()
foreach ($candidate in $candidates.Values) {
    $versionInfo = (Get-Item -LiteralPath $candidate.PostgresExecutable).VersionInfo
    $versionText = [string]$versionInfo.ProductVersion
    if ([string]::IsNullOrWhiteSpace($versionText)) { $versionText = [string]$versionInfo.FileVersion }
    $version = $null
    try { $version = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'ConvertTo-XacionaPostgreSQLVersion' -ArgumentTable @{ VersionText = $versionText } } catch { }

    $hasDataDirectory = ($candidate.DataDirectory -and (Test-Path -LiteralPath $candidate.DataDirectory -PathType Container))
    $hasPgCtl = Test-Path -LiteralPath $candidate.PgCtlExecutable -PathType Leaf
    $port = 5432
    $portSource = 'default'
    if ($candidate.DataDirectory -and (Test-Path -LiteralPath $candidate.DataDirectory -PathType Container)) {
        $port = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaPostgreSQLPortFromDataDirectory' -ArgumentTable @{ DataDirectory = $candidate.DataDirectory }
        $portSource = 'postgresql.conf / postgresql.auto.conf (best effort)'
    }

    $tcpListenerEndpoints = @(
        Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
            -FunctionName 'Get-XacionaTcpPortListeners' -ArgumentTable @{ Port = $port }
    )
    $tcpListener = ($tcpListenerEndpoints.Count -gt 0)
    $tcpListenerOnLoopback = $false
    foreach ($endpoint in $tcpListenerEndpoints) {
        $address = [System.Net.IPAddress]$endpoint.Address
        if ([System.Net.IPAddress]::IsLoopback($address) -or
            $address.Equals([System.Net.IPAddress]::Any) -or
            $address.Equals([System.Net.IPAddress]::IPv6Any) -or
            ($address.IsIPv4MappedToIPv6 -and [System.Net.IPAddress]::IsLoopback($address.MapToIPv4()))) {
            $tcpListenerOnLoopback = $true
            break
        }
    }
    $listenerOwner = Get-PostgreSQLListenerOwner -Port $port
    # Do not execute binaries discovered on the host during inventory. A later
    # provisioning/health phase can run pg_isready from a verified installation.
    $readiness = if ($tcpListenerOnLoopback) { 'tcp-listener-present' } else { 'no-loopback-listener' }
    $compatible = $false
    if ($version) {
        $compatible = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Test-XacionaPostgreSQLVersion' -ArgumentTable @{ `
            VersionText = $version.ToString(); `
            RequiredMajor = $requiredMajor; `
            MinimumVersion = $minimumVersion `
        }
    }
    $listenerOwnerPid = if ($listenerOwner) { $listenerOwner.ProcessId } else { $null }
    $listenerOwnerPath = if ($listenerOwner) { $listenerOwner.ExecutablePath } else { $null }
    $listenerOwnerName = if ($listenerOwner) { $listenerOwner.ProcessName } else { $null }
    $listenerParentProcessId = if ($listenerOwner) { [int]$listenerOwner.ParentProcessId } else { 0 }
    $listenerPathMatchesCandidate = $false
    if ($listenerOwnerPath) {
        try {
            $listenerPathMatchesCandidate = [System.IO.Path]::GetFullPath($listenerOwnerPath).Equals(
                [System.IO.Path]::GetFullPath($candidate.PostgresExecutable), [StringComparison]::OrdinalIgnoreCase
            )
        }
        catch { $listenerPathMatchesCandidate = $false }
    }
    $listenerMatchesServiceProcessTree = $false
    if ($tcpListener -and -not $listenerOwnerPath -and $listenerOwner) {
        $listenerMatchesServiceProcessTree = Test-ListenerOwnedByDetectedService `
            -ListenerOwner $listenerOwner -Candidate $candidate
    }
    $listenerMatchesDetectedPostgres = ($listenerPathMatchesCandidate -or $listenerMatchesServiceProcessTree)
    $listenerExistsWhileServiceStopped = ($tcpListener -and $candidate.ServiceState -eq 'Stopped')
    $listenerIsUnverified = ($tcpListener -and -not $listenerMatchesDetectedPostgres)
    $listenerPathMismatch = ($listenerOwnerPath -and -not $listenerPathMatchesCandidate)
    $portConflict = ($tcpListener -and ($listenerExistsWhileServiceStopped -or ($listenerPathMismatch -and -not $listenerMatchesServiceProcessTree)))

    $detected += [pscustomobject]@{
        Version = $(if ($version) { $version.ToString() } else { $null })
        VersionMetadata = $versionText
        IsCompatible = $compatible
        CompatibilityRequirement = "PostgreSQL $minimumVersion or newer within major $requiredMajor"
        BinaryDirectory = $candidate.BinaryDirectory
        PostgresExecutable = $candidate.PostgresExecutable
        PgCtlExecutable = $(if (Test-Path -LiteralPath $candidate.PgCtlExecutable) { $candidate.PgCtlExecutable } else { $null })
        PgIsReadyExecutable = $(if (Test-Path -LiteralPath $candidate.PgIsReadyExecutable) { $candidate.PgIsReadyExecutable } else { $null })
        DataDirectory = $candidate.DataDirectory
        HasDataDirectory = [bool]$hasDataDirectory
        HasPgCtl = [bool]$hasPgCtl
        ServiceName = $candidate.ServiceName
        ServiceState = $candidate.ServiceState
        ServicePath = $candidate.ServicePath
        ServiceProcessId = $candidate.ServiceProcessId
        ListenerProcessId = $listenerOwnerPid
        ListenerExecutablePath = $listenerOwnerPath
        ListenerProcessName = $listenerOwnerName
        ListenerParentProcessId = $listenerParentProcessId
        ListenerOwnershipMethod = $(if ($listenerPathMatchesCandidate) { 'ExecutablePath' } elseif ($listenerMatchesServiceProcessTree) { 'VerifiedServiceProcessTree' } elseif ($tcpListener) { 'Unverified' } else { 'NoListener' })
        ListenerMatchesDetectedPostgres = [bool]$listenerMatchesDetectedPostgres
        ListenerOwnerUnverified = [bool]$listenerIsUnverified
        Port = $port
        PortSource = $portSource
        TcpListenerOnLoopback = [bool]$tcpListenerOnLoopback
        TcpListenerPresent = [bool]$tcpListener
        TcpListenerEndpoints = @($tcpListenerEndpoints | ForEach-Object { $_.ToString() })
        Readiness = $readiness
        PortConflict = $portConflict
    }
}

$status = 'NotInstalled'
$canReuse = $false
if ($detected.Count -eq 0 -and $requestedPortListeners.Count -gt 0) {
    $status = 'PortConflict'
}
elseif ($detected.Count -gt 1) {
    $status = 'Ambiguous'
}
elseif ($detected.Count -eq 1) {
    $one = $detected[0]
    if (-not $one.IsCompatible) {
        $status = 'Incompatible'
    }
    elseif (-not $one.HasDataDirectory -or -not $one.HasPgCtl) {
        $status = 'IncompleteInstallation'
    }
    elseif ($one.PortConflict) {
        $status = 'PortConflict'
    }
    elseif ($one.TcpListenerPresent -and $one.ListenerOwnerUnverified) {
        $status = 'ListenerOwnerUnknown'
    }
    elseif ($one.ServiceState -eq 'NotRegistered' -or [string]::IsNullOrWhiteSpace($one.ServiceName)) {
        $status = 'ServiceNotRegistered'
    }
    elseif ($one.ServiceState -eq 'Running' -and $one.Readiness -ne 'tcp-listener-present') {
        $status = 'NotReady'
    }
    elseif ($one.ServiceState -eq 'Running' -and $one.ListenerOwnerUnverified) {
        $status = 'ListenerOwnerUnknown'
    }
    elseif ($one.ServiceState -eq 'Running' -or $one.ServiceState -eq 'Stopped') {
        $status = 'Compatible'
        $canReuse = $true
    }
    else {
        $status = 'ServiceTransition'
    }
}

$result = [pscustomobject]@{
    Status = $status
    CanReuse = $canReuse
    ExpectedMajor = $requiredMajor
    MinimumCompatibleVersion = $minimumVersion
    Platform = 'windows-x64'
    Host = $hostProfile
    RequestedPort = $Port
    RequestedPortListenerCount = $requestedPortListeners.Count
    RequestedPortListeners = @($requestedPortListeners | ForEach-Object { $_.ToString() })
    InstanceCount = $detected.Count
    Instances = @($detected)
    SafetyNotes = @(
        'Detection does not install, upgrade, stop, start, reconfigure, or remove any PostgreSQL service or cluster.',
        'Multiple detected PostgreSQL installations are reported as ambiguous; no instance is selected automatically.',
        'TCP listener inventory uses .NET IPGlobalProperties for IPv4 and IPv6 endpoints; process ownership is optional metadata and an unknown owner is never adopted.',
        'Port parsing is best-effort for the cluster configuration files; included external configuration files are not expanded.'
    )
}

if ($AsJson) {
    $result | ConvertTo-Json -Depth 8
}
else {
    $result
}
