[CmdletBinding()]
param(
    [ValidateSet('EnsureRunning', 'Start', 'Stop', 'Restart', 'Status')]
    [string]$Action = 'EnsureRunning',
    [string]$ServiceName = 'XacionaPostgreSQL18',
    [string]$InstallationDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18'),
    [string]$DataDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18\data'),
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_]{2,19}$')][string]$ServiceAccount = 'xaciona_pgsvc18',
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [ValidateRange(5, 300)][int]$ReadyTimeoutSeconds = 90,
    [switch]$AsJson,
    [switch]$ValidateModulesOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Resolve this script's own directory in script scope. Do not rely on a
# variable inherited from the caller; these scripts are also run standalone
# during module preflight and may be invoked by different parent scripts.
$scriptDirectory = $null
if (-not [string]::IsNullOrWhiteSpace($PSCommandPath)) {
    $scriptDirectory = [System.IO.Path]::GetDirectoryName(
        [System.IO.Path]::GetFullPath($PSCommandPath)
    )
}
if ([string]::IsNullOrWhiteSpace($scriptDirectory) -and
    -not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
    $scriptDirectory = [System.IO.Path]::GetFullPath($PSScriptRoot)
}
if ([string]::IsNullOrWhiteSpace($scriptDirectory)) {
    throw 'Could not determine the directory containing this XACIONA database script.'
}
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

    # Invoke the exact FunctionInfo owned by this PSModuleInfo. This does not
    # depend on whether Import-Module placed a name in the script/global scope.
    & $functionInfo @ArgumentTable
}

function Assert-XacionaModuleFunctionExports {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [System.Management.Automation.PSModuleInfo]$Module,
        [Parameter(Mandatory)]
        [string[]]$FunctionNames
    )

    $available = @($Module.ExportedFunctions.Keys | ForEach-Object { [string]$_ })
    $missing = @($FunctionNames | Where-Object { $available -notcontains $_ })
    if ($missing.Count -gt 0) {
        throw ("Module '{0}' is missing required exported function(s): {1}" -f `
            $Module.Name, ($missing -join ', '))
    }
}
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
        $null = Import-Module -Name $fullPath -Global -ErrorAction Stop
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

$provisioningModulePath = [System.IO.Path]::GetFullPath(
    (Join-Path $scriptDirectory 'Xaciona.PostgreSQLProvisioning.psm1')
)
$credentialModulePath = [System.IO.Path]::GetFullPath(
    (Join-Path $scriptDirectory 'Xaciona.PostgreSQLCredentials.psd1')
)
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
Assert-XacionaModuleFunctionExports -Module $script:XacionaProvisioningModule -FunctionNames @(
    'Get-XacionaSupportedWindowsHostProfile',
    'Get-XacionaPostgreSQLServiceCommandDetails',
    'Test-XacionaPostgreSQLVersion'
)
Assert-XacionaModuleFunctionExports -Module $script:XacionaCredentialModule -FunctionNames @(
    'Get-XacionaProtectedCredential', 'ConvertTo-XacionaSqlLiteral'
)

function Test-IsAdministrator {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [System.Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Wait-XacionaServiceState {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$ExpectedState,
        [int]$TimeoutSeconds = 60
    )
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        $service = Get-Service -Name $Name -ErrorAction Stop
        $service.Refresh()
        if ([string]$service.Status -eq $ExpectedState) { return $service }
        Start-Sleep -Milliseconds 500
    } while ([DateTime]::UtcNow -lt $deadline)
    $last = Get-Service -Name $Name -ErrorAction Stop
    throw ("Windows service '{0}' did not reach state '{1}' within {2} seconds (current state: {3})." -f $Name, $ExpectedState, $TimeoutSeconds, $last.Status)
}

function Test-XacionaPgReady {
    param(
        [Parameter(Mandatory)][string]$PgIsReadyPath,
        [Parameter(Mandatory)][int]$DatabasePort,
        [int]$TimeoutSeconds = 90
    )
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $lastOutput = ''
    do {
        $start = [System.Diagnostics.ProcessStartInfo]::new()
        $start.FileName = $PgIsReadyPath
        $start.Arguments = ('-h 127.0.0.1 -p {0} -t 2 -q' -f $DatabasePort)
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $process = [System.Diagnostics.Process]::new()
        $process.StartInfo = $start
        try {
            [void]$process.Start()
            $stdout = $process.StandardOutput.ReadToEnd()
            $stderr = $process.StandardError.ReadToEnd()
            $process.WaitForExit()
            if ($process.ExitCode -eq 0) { return $true }
            $lastOutput = ($stdout + ' ' + $stderr).Trim()
        }
        finally {
            $process.Dispose()
        }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)
    throw ("PostgreSQL did not become ready on 127.0.0.1:{0} within {1} seconds. {2}" -f $DatabasePort, $TimeoutSeconds, $lastOutput)
}


function Assert-XacionaEffectivePostgreSQLSettings {
    param(
        [Parameter(Mandatory)][string]$PsqlPath,
        [Parameter(Mandatory)][int]$DatabasePort
    )
    $credential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'postgres' }
    $password = [string]$credential.PlainText

    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $PsqlPath
    # Verify effective settings and the parsed pg_hba rules. Do not use marker
    # comments as proof of security: a valid pre-existing loopback SCRAM rule
    # is equally secure, and Status must report the effective policy truthfully.
    $sql = @"
SELECT
    current_setting('listen_addresses') || '|' ||
    current_setting('password_encryption') || '|' ||
    current_setting('port') || '|' ||
    CASE WHEN
        EXISTS (
            SELECT 1
            FROM pg_hba_file_rules h
            WHERE h.type = 'host'
              AND h.database @> ARRAY['all']::text[]
              AND h.user_name @> ARRAY['all']::text[]
              AND (
                  (h.address = '127.0.0.1' AND h.netmask = '255.255.255.255')
                  OR (h.address = '127.0.0.1/32' AND h.netmask IS NULL)
              )
              AND h.auth_method = 'scram-sha-256'
              AND h.error IS NULL
        )
        AND NOT EXISTS (
            SELECT 1
            FROM pg_hba_file_rules h
            WHERE h.type LIKE 'host%'
              AND (
                  h.error IS NOT NULL
                  OR h.auth_method <> 'scram-sha-256'
                  OR h.address IS NULL
                  OR NOT (
                      (h.address = '127.0.0.1' AND h.netmask = '255.255.255.255')
                      OR (h.address = '127.0.0.1/32' AND h.netmask IS NULL)
                      OR (h.address = '::1' AND h.netmask = 'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff')
                      OR (h.address = '::1/128' AND h.netmask IS NULL)
                  )
              )
        )
    THEN 'true' ELSE 'false' END;
"@
    $sql = ($sql -replace '[\r\n]+', ' ').Trim()
    $start.Arguments = ('-X -w -h 127.0.0.1 -p {0} -U postgres -d postgres -A -t -c "{1}"' -f $DatabasePort, $sql)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables['PGPASSWORD'] = $password
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(15000)) {
            try { $process.Kill() } catch { }
            try { $process.WaitForExit() } catch { }
            throw 'Authenticated PostgreSQL settings verification timed out.'
        }
        $stdout = $stdoutTask.GetAwaiter().GetResult().Trim()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) {
            throw ("Authenticated PostgreSQL settings verification failed (psql exit code {0}): {1}" -f $process.ExitCode, $stderr.Trim())
        }
        $parts = $stdout.Split('|')
        if ($parts.Count -ne 4) {
            throw ("PostgreSQL security verification returned an unexpected result. Expected four fields, received: '{0}'." -f $stdout)
        }
        $expectedListenAddresses = '127.0.0.1'
        $expectedPasswordEncryption = 'scram-sha-256'
        $expectedPort = [string]$DatabasePort
        $localOnlyVerified = ($parts[0].Trim() -eq $expectedListenAddresses -and
            $parts[1].Trim() -eq $expectedPasswordEncryption -and
            $parts[2].Trim() -eq $expectedPort)
        $scramLoopbackVerified = ($parts[3].Trim().ToLowerInvariant() -eq 'true')
        $issues = @()
        if (-not $localOnlyVerified) {
            $issues += ("effective settings were '{0}|{1}|{2}', expected '{3}|{4}|{5}'" -f
                $parts[0].Trim(), $parts[1].Trim(), $parts[2].Trim(),
                $expectedListenAddresses, $expectedPasswordEncryption, $expectedPort)
        }
        if (-not $scramLoopbackVerified) {
            $issues += 'pg_hba_file_rules does not prove a valid 127.0.0.1/32 SCRAM rule with no non-loopback host rules or HBA parse errors'
        }
        return [pscustomobject]@{
            LocalOnlyConfigurationManaged = [bool]$localOnlyVerified
            ScramLoopbackAuthenticationManaged = [bool]$scramLoopbackVerified
            Error = ($issues -join '; ')
        }
    }
    finally {
        $start.EnvironmentVariables.Remove('PGPASSWORD')
        $password = $null
        if ($null -ne $credential) { $credential.PlainText = $null; $credential.SecureString.Dispose() }
        $process.Dispose()
    }
}

function Test-ConflictingAutoConfig {
    param([Parameter(Mandatory)][string]$AutoConfigPath, [Parameter(Mandatory)][int]$ExpectedPort)
    if (-not (Test-Path -LiteralPath $AutoConfigPath -PathType Leaf)) { return }
    $values = @{}
    foreach ($line in (Get-Content -LiteralPath $AutoConfigPath -ErrorAction Stop)) {
        if ($line -match '^\s*(listen_addresses|password_encryption|port)\s*=\s*''?(.*?)''?\s*(?:#.*)?$') {
            $values[$Matches[1].ToLowerInvariant()] = $Matches[2].Trim().Trim([char]39).Trim([char]34)
        }
    }
    if ($values.ContainsKey('listen_addresses') -and $values.listen_addresses -ne '127.0.0.1') {
        throw 'postgresql.auto.conf overrides listen_addresses. XACIONA will not silently override an ALTER SYSTEM setting.'
    }
    if ($values.ContainsKey('password_encryption') -and $values.password_encryption -ne 'scram-sha-256') {
        throw 'postgresql.auto.conf overrides password_encryption. Resolve the existing ALTER SYSTEM setting before provisioning.'
    }
    if ($values.ContainsKey('port') -and [int]$values.port -ne $ExpectedPort) {
        throw 'postgresql.auto.conf overrides the configured PostgreSQL port. Resolve the existing ALTER SYSTEM setting first.'
    }
}

function Set-ManagedTextBlock {
    param(
        [Parameter(Mandatory)][string]$LiteralPath,
        [Parameter(Mandatory)][string]$BeginMarker,
        [Parameter(Mandatory)][string]$EndMarker,
        [Parameter(Mandatory)][string]$BlockText,
        [switch]$Prepend
    )
    if (-not (Test-Path -LiteralPath $LiteralPath -PathType Leaf)) {
        throw "Required PostgreSQL configuration file is missing: $LiteralPath"
    }
    $original = [System.IO.File]::ReadAllText($LiteralPath)
    $pattern = '(?ms)^' + [regex]::Escape($BeginMarker) + '\r?\n.*?^' + [regex]::Escape($EndMarker) + '\r?\n?'
    if ([regex]::IsMatch($original, $pattern)) {
        $blockRegex = [regex]::new($pattern)
        $updated = $blockRegex.Replace($original, ($BlockText + "`r`n"), 1)
    }
    elseif ($Prepend) {
        $updated = $BlockText + "`r`n" + $original.TrimStart("`r", "`n")
    }
    else {
        $updated = $original.TrimEnd("`r", "`n") + "`r`n" + $BlockText + "`r`n"
    }
    if ($updated -ceq $original) { return $false }

    $backupPath = $LiteralPath + '.xaciona-pg25.bak'
    if (-not (Test-Path -LiteralPath $backupPath -PathType Leaf)) {
        Copy-Item -LiteralPath $LiteralPath -Destination $backupPath -ErrorAction Stop
    }
    $temporary = $LiteralPath + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [System.IO.File]::WriteAllText($temporary, $updated, [System.Text.UTF8Encoding]::new($false))
        Move-Item -LiteralPath $temporary -Destination $LiteralPath -Force
    }
    finally {
        if (Test-Path -LiteralPath $temporary -PathType Leaf) {
            Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
        }
    }
    return $true
}

function Set-XacionaLocalOnlyConfiguration {
    param([Parameter(Mandatory)][string]$ClusterDirectory, [Parameter(Mandatory)][int]$DatabasePort)
    $postgresqlConf = Join-Path $ClusterDirectory 'postgresql.conf'
    $autoConf = Join-Path $ClusterDirectory 'postgresql.auto.conf'
    $pgHbaConf = Join-Path $ClusterDirectory 'pg_hba.conf'
    foreach ($path in @($postgresqlConf, $pgHbaConf)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "PostgreSQL configuration file is missing: $path"
        }
        $configItem = Get-Item -LiteralPath $path -Force
        if (($configItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "PostgreSQL configuration file '$path' must not be a reparse point."
        }
    }
    if (Test-Path -LiteralPath $autoConf) {
        $autoItem = Get-Item -LiteralPath $autoConf -Force
        if ($autoItem.PSIsContainer -or (($autoItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw 'postgresql.auto.conf must be a normal file, not a directory or reparse point.'
        }
    }
    Test-ConflictingAutoConfig -AutoConfigPath $autoConf -ExpectedPort $DatabasePort

    $settingsBlock = @(
        '# BEGIN XACIONA MANAGED SETTINGS',
        "listen_addresses = '127.0.0.1'",
        "password_encryption = 'scram-sha-256'",
        "port = $DatabasePort",
        '# END XACIONA MANAGED SETTINGS'
    ) -join "`r`n"
    $hbaBlock = @(
        '# BEGIN XACIONA MANAGED HOST AUTHENTICATION',
        'host all all 127.0.0.1/32 scram-sha-256',
        '# END XACIONA MANAGED HOST AUTHENTICATION'
    ) -join "`r`n"
    # Apply the SCRAM HBA rule first. On Windows, new pg_hba.conf rules take
    # effect for subsequent connections immediately, before a server restart.
    $hbaChanged = Set-ManagedTextBlock -LiteralPath $pgHbaConf `
        -BeginMarker '# BEGIN XACIONA MANAGED HOST AUTHENTICATION' `
        -EndMarker '# END XACIONA MANAGED HOST AUTHENTICATION' -BlockText $hbaBlock -Prepend
    $configChanged = Set-ManagedTextBlock -LiteralPath $postgresqlConf `
        -BeginMarker '# BEGIN XACIONA MANAGED SETTINGS' `
        -EndMarker '# END XACIONA MANAGED SETTINGS' -BlockText $settingsBlock
    return [pscustomobject]@{ Changed = [bool]($configChanged -or $hbaChanged); ConfigChanged = [bool]$configChanged; HbaChanged = [bool]$hbaChanged }
}

if ($ValidateModulesOnly) {
    $versionAccepted = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
        -FunctionName 'Test-XacionaPostgreSQLVersion' -ArgumentTable @{ VersionText = '18.7' }
    $sqlLiteral = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule `
        -FunctionName 'ConvertTo-XacionaSqlLiteral' -ArgumentTable @{ Value = "XACIONA's module probe" }
    if (-not $versionAccepted -or $sqlLiteral -ne "'XACIONA''s module probe'") {
        throw 'XACIONA PostgreSQL service module preflight returned an unexpected helper result.'
    }
    $preflightResult = [pscustomobject]@{
        Status = 'ModulePreflightPassed'
        ProvisioningModule = $script:XacionaProvisioningModule.Name
        CredentialModule = $script:XacionaCredentialModule.Name
        ServiceActionExecuted = $false
    }
    if ($AsJson) { $preflightResult | ConvertTo-Json -Depth 4 } else { $preflightResult }
    return
}

if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
    throw 'PostgreSQL Windows service management requires 64-bit Windows and a 64-bit PowerShell process.'
}
$hostProfile = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaSupportedWindowsHostProfile'
$InstallationDirectory = [System.IO.Path]::GetFullPath($InstallationDirectory)
$DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory)
$expectedBinaryDirectory = [System.IO.Path]::GetFullPath((Join-Path $InstallationDirectory 'bin'))
foreach ($managedDirectory in @($InstallationDirectory, $expectedBinaryDirectory, $DataDirectory)) {
    if (-not (Test-Path -LiteralPath $managedDirectory -PathType Container)) {
        throw "XACIONA-managed PostgreSQL directory is missing: $managedDirectory"
    }
    $managedItem = Get-Item -LiteralPath $managedDirectory -Force
    if (($managedItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "XACIONA-managed PostgreSQL directory '$managedDirectory' must not be a reparse point."
    }
}

$serviceInfo = Get-CimInstance -ClassName Win32_Service -Filter ("Name='{0}'" -f $ServiceName.Replace("'", "''")) -ErrorAction Stop
if ($null -eq $serviceInfo) {
    throw "XACIONA PostgreSQL service '$ServiceName' is not registered. Reinstall/repair it through the approved installer; this script will not register an unrelated cluster."
}
$serviceDetails = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaPostgreSQLServiceCommandDetails' -ArgumentTable @{ PathName = [string]$serviceInfo.PathName }
if (-not $serviceDetails.BinaryDirectory.Equals($expectedBinaryDirectory, [StringComparison]::OrdinalIgnoreCase) -or
    -not $serviceDetails.DataDirectory.Equals($DataDirectory, [StringComparison]::OrdinalIgnoreCase) -or
    ($serviceDetails.ServiceName -and $serviceDetails.ServiceName -ne $ServiceName)) {
    throw 'The selected Windows service does not point to the XACIONA-managed PostgreSQL installation and data directory. No service action was performed.'
}
if ([string]$serviceInfo.StartName -notmatch ('(?i)(?:^|\\)' + [regex]::Escape($ServiceAccount) + '$')) {
    throw 'The XACIONA PostgreSQL service is not running under the dedicated XACIONA service account. No service action was performed.'
}
foreach ($requiredFile in @(
    (Join-Path $expectedBinaryDirectory 'pg_ctl.exe'),
    (Join-Path $expectedBinaryDirectory 'pg_isready.exe'),
    (Join-Path $expectedBinaryDirectory 'psql.exe'),
    (Join-Path $expectedBinaryDirectory 'postgres.exe'),
    (Join-Path $DataDirectory 'PG_VERSION'),
    (Join-Path $DataDirectory 'postgresql.conf'),
    (Join-Path $DataDirectory 'pg_hba.conf')
)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "The selected PostgreSQL instance is incomplete: required file missing: $requiredFile"
    }
    $requiredItem = Get-Item -LiteralPath $requiredFile -Force
    if (($requiredItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "The selected PostgreSQL instance contains a reparse-point executable/configuration file: $requiredFile"
    }
}
$clusterMajor = (Get-Content -LiteralPath (Join-Path $DataDirectory 'PG_VERSION') -Raw).Trim()
if ($clusterMajor -ne '18') {
    throw "The XACIONA service points to PostgreSQL cluster major '$clusterMajor'; this PG-2 baseline requires major 18."
}
$serverVersionInfo = (Get-Item -LiteralPath (Join-Path $expectedBinaryDirectory 'postgres.exe')).VersionInfo
$versionText = [string]$serverVersionInfo.ProductVersion
if ([string]::IsNullOrWhiteSpace($versionText)) { $versionText = [string]$serverVersionInfo.FileVersion }
if (-not (Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Test-XacionaPostgreSQLVersion' -ArgumentTable @{ VersionText = $versionText })) {
    throw "The selected PostgreSQL server binary is outside the approved version policy: '$versionText'."
}
if (-not (Test-IsAdministrator) -and $Action -ne 'Status') {
    throw 'Administrator privileges are required to manage the PostgreSQL Windows service and apply local-only configuration.'
}

$service = Get-Service -Name $ServiceName -ErrorAction Stop
$configurationChanged = $false
if ($Action -in @('EnsureRunning', 'Start', 'Restart')) {
    $configResult = Set-XacionaLocalOnlyConfiguration -ClusterDirectory $DataDirectory -DatabasePort $Port
    $configurationChanged = [bool]$configResult.Changed
}

$ready = $false
$managedConfig = $false
$managedHba = $false
$readinessError = $null
if ($Action -eq 'Status') {
    if ([string]$service.Status -eq 'Running') {
        try {
            Test-XacionaPgReady -PgIsReadyPath (Join-Path $expectedBinaryDirectory 'pg_isready.exe') `
                -DatabasePort $Port -TimeoutSeconds 5 | Out-Null
            $securityState = Assert-XacionaEffectivePostgreSQLSettings -PsqlPath (Join-Path $expectedBinaryDirectory 'psql.exe') `
                -DatabasePort $Port
            $managedConfig = [bool]$securityState.LocalOnlyConfigurationManaged
            $managedHba = [bool]$securityState.ScramLoopbackAuthenticationManaged
            $ready = ($managedConfig -and $managedHba)
            if (-not $ready) { $readinessError = [string]$securityState.Error }
        }
        catch {
            $ready = $false
            $readinessError = $_.Exception.Message
        }
    }
    else { $readinessError = 'PostgreSQL Windows service is not running.' }
}
elseif ($Action -eq 'Stop') {
    if (-not (Test-IsAdministrator)) { throw 'Administrator privileges are required to stop PostgreSQL.' }
    if ([string]$service.Status -eq 'StartPending') {
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Running' -TimeoutSeconds 60
    }
    if ([string]$service.Status -eq 'StopPending') {
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Stopped' -TimeoutSeconds 60
    }
    elseif ([string]$service.Status -ne 'Stopped') {
        Stop-Service -Name $ServiceName -ErrorAction Stop
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Stopped' -TimeoutSeconds 60
    }
    $managedConfig = (Get-Content -LiteralPath (Join-Path $DataDirectory 'postgresql.conf') -Raw) -match '(?m)^# BEGIN XACIONA MANAGED SETTINGS$'
    $managedHba = (Get-Content -LiteralPath (Join-Path $DataDirectory 'pg_hba.conf') -Raw) -match '(?m)^# BEGIN XACIONA MANAGED HOST AUTHENTICATION$'
}
else {
    if (-not (Test-IsAdministrator)) { throw 'Administrator privileges are required to start/restart PostgreSQL.' }
    $service = Get-Service -Name $ServiceName -ErrorAction Stop
    if ([string]$service.Status -eq 'StartPending') {
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Running' -TimeoutSeconds 60
    }
    elseif ([string]$service.Status -eq 'StopPending') {
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Stopped' -TimeoutSeconds 60
    }
    if ([string]$service.Status -eq 'Running' -and ($Action -eq 'Restart' -or $configurationChanged)) {
        Stop-Service -Name $ServiceName -ErrorAction Stop
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Stopped' -TimeoutSeconds 60
    }
    Set-Service -Name $ServiceName -StartupType Automatic -ErrorAction Stop
    $service = Get-Service -Name $ServiceName -ErrorAction Stop
    if ([string]$service.Status -eq 'Stopped') {
        Start-Service -Name $ServiceName -ErrorAction Stop
        $service = Wait-XacionaServiceState -Name $ServiceName -ExpectedState 'Running' -TimeoutSeconds 60
    }
    elseif ([string]$service.Status -ne 'Running') {
        throw ("PostgreSQL service is in an unexpected transition state: {0}." -f $service.Status)
    }
    Test-XacionaPgReady -PgIsReadyPath (Join-Path $expectedBinaryDirectory 'pg_isready.exe') `
        -DatabasePort $Port -TimeoutSeconds $ReadyTimeoutSeconds | Out-Null
    $securityState = Assert-XacionaEffectivePostgreSQLSettings -PsqlPath (Join-Path $expectedBinaryDirectory 'psql.exe') `
        -DatabasePort $Port
    $managedConfig = [bool]$securityState.LocalOnlyConfigurationManaged
    $managedHba = [bool]$securityState.ScramLoopbackAuthenticationManaged
    if (-not $managedConfig -or -not $managedHba) {
        throw ("PostgreSQL security policy verification failed after EnsureRunning: {0}" -f [string]$securityState.Error)
    }
    $ready = $true
}
$service = Get-Service -Name $ServiceName -ErrorAction Stop
$serviceInfo = Get-CimInstance -ClassName Win32_Service -Filter ("Name='{0}'" -f $ServiceName.Replace("'", "''")) -ErrorAction Stop
$result = [pscustomobject]@{
    Status = if ([string]$service.Status -eq 'Running' -and $ready) { 'Ready' } elseif ([string]$service.Status -eq 'Stopped') { 'Stopped' } else { 'NotReady' }
    Action = $Action
    ServiceName = $ServiceName
    ServiceState = [string]$service.Status
    ServiceStartName = [string]$serviceInfo.StartName
    StartupType = [string]$serviceInfo.StartMode
    Version = $versionText
    InstallationDirectory = $InstallationDirectory
    DataDirectory = $DataDirectory
    Host = $hostProfile
    Port = $Port
    TcpHost = '127.0.0.1'
    PgIsReady = [bool]$ready
    LocalOnlyConfigurationManaged = [bool]$managedConfig
    ScramLoopbackAuthenticationManaged = [bool]$managedHba
    ConfigurationChanged = [bool]$configurationChanged
    ReadinessError = $readinessError
}
if ($AsJson) { $result | ConvertTo-Json -Depth 6 } else { $result }
