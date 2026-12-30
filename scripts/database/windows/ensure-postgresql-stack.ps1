[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ProjectRoot,
    [Parameter(Mandatory)][string]$PythonPath,
    [switch]$Elevated,
    [string]$ExpectedUserSid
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

$ProjectRoot = [System.IO.Path]::GetFullPath($ProjectRoot)
$PythonPath = [System.IO.Path]::GetFullPath($PythonPath)
$WindowsScripts = Join-Path $ProjectRoot 'scripts\database\windows'
$InstallationDirectory = Join-Path $env:ProgramFiles 'PostgreSQL\18'
$DataDirectory = Join-Path $InstallationDirectory 'data'
$Port = 5432
$ManifestPath = Join-Path $WindowsScripts '..\common\installer-manifest.json'
$DetectorPath = Join-Path $WindowsScripts 'detect-postgresql.ps1'
$EnsurePath = Join-Path $WindowsScripts 'ensure-postgresql.ps1'
$ServicePath = Join-Path $WindowsScripts 'ensure-postgresql-service.ps1'
$InitializerPath = Join-Path $WindowsScripts 'initialize-xaciona-database.ps1'
$MigrationPath = Join-Path $WindowsScripts 'apply-postgresql-migrations.ps1'
$SchemaPath = Join-Path $ProjectRoot 'app\database\backends\postgresql_schema.sql'
$CredentialManifest = Join-Path $WindowsScripts 'Xaciona.PostgreSQLCredentials.psd1'

foreach ($path in @($PythonPath, $ManifestPath, $DetectorPath, $EnsurePath, $ServicePath, $InitializerPath, $MigrationPath, $SchemaPath, $CredentialManifest)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "A required XACIONA one-click PostgreSQL component is missing: $path"
    }
}

# Check the transport prerequisites before elevation, service hardening,
# credential provisioning or schema writes. A CA file alone does not prove
# the server certificate is valid for the configured loopback address.
if ($env:XACIONA_DB_SSL_MODE -ne 'verify-full' -or
    [string]::IsNullOrWhiteSpace($env:XACIONA_DB_SSL_ROOT_CERT) -or
    -not [System.IO.Path]::IsPathRooted($env:XACIONA_DB_SSL_ROOT_CERT) -or
    -not (Test-Path -LiteralPath $env:XACIONA_DB_SSL_ROOT_CERT -PathType Leaf)) {
    throw 'PostgreSQL preparation stopped before service or database changes. Supply XACIONA_DB_SSL_MODE=verify-full and an absolute XACIONA_DB_SSL_ROOT_CERT path to the approved CA. The PostgreSQL server must already support TLS for 127.0.0.1.'
}

if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
    throw 'Automatic PostgreSQL provisioning requires supported 64-bit Windows and 64-bit Windows PowerShell.'
}

function Test-XacionaAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Quote-XacionaArgument {
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Value)
    if ($Value.Contains('"')) { throw 'A startup argument contains an unsupported quote character.' }
    return '"' + $Value + '"'
}

function Invoke-XacionaJsonScript {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][hashtable]$Arguments,
        [Parameter(Mandatory)][string]$Description
    )
    $output = @(& $Path @Arguments)
    $text = ($output | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) {
        throw "$Description returned no status output."
    }
    try { return ($text | ConvertFrom-Json -ErrorAction Stop) }
    catch { throw "$Description returned invalid JSON status output." }
}

function Invoke-XacionaPowerShellChild {
    param(
        [Parameter(Mandatory)][string]$ScriptPath,
        [Parameter(Mandatory)][string[]]$ScriptArguments,
        [Parameter(Mandatory)][string]$Description,
        [ValidateRange(30, 1800)][int]$TimeoutSeconds = 900
    )
    $enginePath = Join-Path $PSHOME 'powershell.exe'
    if (-not (Test-Path -LiteralPath $enginePath -PathType Leaf)) {
        throw 'Could not locate the current 64-bit Windows PowerShell executable.'
    }
    $argumentParts = @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Quote-XacionaArgument $ScriptPath)) + $ScriptArguments
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $enginePath
    $start.Arguments = ($argumentParts -join ' ')
    $start.WorkingDirectory = $ProjectRoot
    $start.EnvironmentVariables['PSModulePath'] = (Join-Path $PSHOME 'Modules')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            try { $process.Kill() } catch { }
            try { $process.WaitForExit() } catch { }
            throw "$Description timed out. No automatic uninstall or data deletion was attempted."
        }
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        if ($stdout) { Write-Host $stdout.TrimEnd() }
        if ($stderr) { Write-Host $stderr.TrimEnd() -ForegroundColor Yellow }
        if ($process.ExitCode -ne 0) {
            throw ("{0} failed with exit code {1}. {2}" -f $Description, $process.ExitCode, $stderr.Trim())
        }
    }
    finally { $process.Dispose() }
}

function Invoke-XacionaElevatedStack {
    param([Parameter(Mandatory)][string]$OriginalUserSid)
    $enginePath = Join-Path $PSHOME 'powershell.exe'
    $arguments = @(
        '-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass',
        '-File', (Quote-XacionaArgument $PSCommandPath),
        '-ProjectRoot', (Quote-XacionaArgument $ProjectRoot),
        '-PythonPath', (Quote-XacionaArgument $PythonPath),
        '-Elevated',
        '-ExpectedUserSid', (Quote-XacionaArgument $OriginalUserSid)
    )
    try {
        Write-Host 'Administrator permission is required to install or repair the PostgreSQL Windows service. Windows will display a UAC prompt.' -ForegroundColor Yellow
        $child = Start-Process -FilePath $enginePath -ArgumentList ($arguments -join ' ') -Verb RunAs -Wait -PassThru -ErrorAction Stop
        exit ([int]$child.ExitCode)
    }
    catch {
        Write-Error 'PostgreSQL setup elevation was cancelled or could not be started. No database deletion or SQLite change was attempted.'
        exit 5
    }
}

function Invoke-XacionaPythonModule {
    param(
        [Parameter(Mandatory)][string[]]$Arguments,
        [Parameter(Mandatory)][string]$Password,
        [Parameter(Mandatory)][string]$Description,
        [ValidateRange(10, 600)][int]$TimeoutSeconds = 90
    )
    $envNames = @('XACIONA_DB_BACKEND','XACIONA_DB_HOST','XACIONA_DB_PORT','XACIONA_DB_NAME','XACIONA_DB_USER','XACIONA_DB_PASSWORD','PYTHONPATH')
    $previous = @{}
    foreach ($name in $envNames) { $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $PythonPath
    $start.Arguments = ($Arguments -join ' ')
    $start.WorkingDirectory = $ProjectRoot
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables['XACIONA_DB_BACKEND'] = 'postgresql'
    $start.EnvironmentVariables['XACIONA_DB_HOST'] = '127.0.0.1'
    $start.EnvironmentVariables['XACIONA_DB_PORT'] = [string]$Port
    $start.EnvironmentVariables['XACIONA_DB_NAME'] = 'xaciona'
    $start.EnvironmentVariables['XACIONA_DB_USER'] = 'xaciona_migrator'
    $start.EnvironmentVariables['XACIONA_DB_PASSWORD'] = $Password
    $start.EnvironmentVariables['PGSSLMODE'] = 'verify-full'
    $start.EnvironmentVariables['PGSSLROOTCERT'] = $env:XACIONA_DB_SSL_ROOT_CERT
    $start.EnvironmentVariables['PGGSSENCMODE'] = 'disable'
    $start.EnvironmentVariables['PYTHONPATH'] = $ProjectRoot
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            try { $process.Kill() } catch { }
            try { $process.WaitForExit() } catch { }
            throw "$Description timed out."
        }
        $stdout = $stdoutTask.GetAwaiter().GetResult().Trim()
        $stderr = $stderrTask.GetAwaiter().GetResult().Trim()
        $json = $null
        if ($stdout) {
            try { $json = $stdout | ConvertFrom-Json -ErrorAction Stop }
            catch { throw "$Description returned invalid JSON status output. $stderr" }
        }
        if ($process.ExitCode -ne 0) {
            $detail = if ($json -and $json.Error) { [string]$json.Error } elseif ($stderr) { $stderr } else { $stdout }
            throw ("{0} failed (exit {1}): {2}" -f $Description, $process.ExitCode, $detail)
        }
        return $json
    }
    finally {
        foreach ($name in $envNames) { [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process') }
        $start.EnvironmentVariables.Remove('XACIONA_DB_PASSWORD')
        $process.Dispose()
    }
}

function Invoke-XacionaPsqlSchema {
    param([Parameter(Mandatory)][string]$Password)
    $psql = Join-Path $InstallationDirectory 'bin\psql.exe'
    if (-not (Test-Path -LiteralPath $psql -PathType Leaf)) { throw "PostgreSQL client not found: $psql" }
    $schemaFile = $SchemaPath
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $psql
    $quotedFile = '"' + $schemaFile.Replace('"', '\"') + '"'
    $start.Arguments = "-X -w -v ON_ERROR_STOP=1 -h 127.0.0.1 -p $Port -U xaciona_migrator -d xaciona -f $quotedFile"
    $start.WorkingDirectory = $ProjectRoot
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables['PGPASSWORD'] = $Password
    $start.EnvironmentVariables['PGSSLMODE'] = 'verify-full'
    $start.EnvironmentVariables['PGSSLROOTCERT'] = $env:XACIONA_DB_SSL_ROOT_CERT
    $start.EnvironmentVariables['PGGSSENCMODE'] = 'disable'
    $start.EnvironmentVariables['PGCONNECT_TIMEOUT'] = '8'
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(180000)) {
            try { $process.Kill() } catch { }
            try { $process.WaitForExit() } catch { }
            throw 'PG-3.3 schema application timed out.'
        }
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        if ($stdout) { Write-Host $stdout.TrimEnd() }
        if ($process.ExitCode -ne 0) {
            if ($stderr) { Write-Host $stderr.TrimEnd() -ForegroundColor Red }
            throw "PG-3.3 schema DDL failed with psql exit code $($process.ExitCode)."
        }
    }
    finally {
        $start.EnvironmentVariables.Remove('PGPASSWORD')
        $process.Dispose()
    }
}

function Get-XacionaCredentialModule {
    # Import at script/global scope and return the concrete module object. This
    # avoids a module imported inside a helper function disappearing from the
    # caller's command scope under Windows PowerShell 5.1.
    $modules = @(Import-Module -Name $CredentialManifest -Global -Force -DisableNameChecking -PassThru -ErrorAction Stop)
    $matchingModules = @($modules | Where-Object { $_ -is [System.Management.Automation.PSModuleInfo] -and $_.Name -eq 'Xaciona.PostgreSQLCredentials' })
    if ($matchingModules.Count -ne 1) { throw 'Could not load exactly one XACIONA DPAPI credential module.' }
    return $matchingModules[0]
}

function Invoke-XacionaCredentialModuleFunction {
    param(
        [Parameter(Mandatory)][System.Management.Automation.PSModuleInfo]$Module,
        [Parameter(Mandatory)][string]$FunctionName,
        [hashtable]$ArgumentTable = @{}
    )
    $functionInfo = $Module.ExportedFunctions[$FunctionName]
    if ($null -eq $functionInfo) { throw "Required XACIONA credential function is not exported: $FunctionName" }
    & $functionInfo @ArgumentTable
}

function Get-XacionaProfileFromDetectedInstance {
    param([Parameter(Mandatory)]$Inventory)
    if ($Inventory.InstanceCount -ne 1 -or $Inventory.Status -ne 'Compatible' -or -not $Inventory.CanReuse) {
        throw ("PostgreSQL detection state '{0}' with {1} instance(s) is not eligible for automatic reuse. XACIONA will not choose between or reconfigure an unrecognized cluster." -f $Inventory.Status, $Inventory.InstanceCount)
    }
    $instance = $Inventory.Instances[0]
    $expectedBin = [System.IO.Path]::GetFullPath((Join-Path $InstallationDirectory 'bin')).TrimEnd('\')
    $actualBin = [System.IO.Path]::GetFullPath([string]$instance.BinaryDirectory).TrimEnd('\')
    $actualData = [System.IO.Path]::GetFullPath([string]$instance.DataDirectory).TrimEnd('\')
    $expectedData = [System.IO.Path]::GetFullPath($DataDirectory).TrimEnd('\')
    $currentPort = [int]$instance.Port
    if (-not $actualBin.Equals($expectedBin, [StringComparison]::OrdinalIgnoreCase) -or
        -not $actualData.Equals($expectedData, [StringComparison]::OrdinalIgnoreCase) -or
        $currentPort -notin @(5432, 5433)) {
        throw 'A PostgreSQL instance exists, but its binary/data directory or source port is outside the recognized XACIONA Program Files profiles. No cluster was adopted or changed.'
    }
    # Port 5433 is accepted only as a known previous XACIONA setup state. The
    # requested canonical port 5432 must be free before the service manager is
    # allowed to normalize the existing cluster to 5432.
    if ($currentPort -ne $Port -and [int]$Inventory.RequestedPortListenerCount -gt 0) {
        throw 'The canonical PostgreSQL port 5432 is already occupied. XACIONA will not stop or reconfigure the process that owns it.'
    }
    $service = Get-CimInstance -ClassName Win32_Service -Filter ("Name='{0}'" -f ([string]$instance.ServiceName).Replace("'", "''")) -ErrorAction Stop
    if ($null -eq $service) { throw 'The detected PostgreSQL service could not be re-read from Windows service inventory.' }
    $startName = [string]$service.StartName
    if ($startName -match '(?i)(?:^|\\)NetworkService$' -and $instance.ServiceName -eq 'postgresql-x64-18') {
        return [pscustomobject]@{ ServiceName = 'postgresql-x64-18'; ServiceAccount = 'NetworkService'; Profile = 'Existing EDB NetworkService profile'; CurrentPort = $currentPort }
    }
    if ($startName -match '(?i)(?:^|\\)xaciona_pgsvc18$' -and $instance.ServiceName -eq 'XacionaPostgreSQL18') {
        return [pscustomobject]@{ ServiceName = 'XacionaPostgreSQL18'; ServiceAccount = 'xaciona_pgsvc18'; Profile = 'XACIONA dedicated service profile'; CurrentPort = $currentPort }
    }
    throw ("The existing PostgreSQL service identity '{0}' is not one of XACIONA's explicitly supported service profiles. No automatic service/account change was made." -f $startName)
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$currentSid = [string]$identity.User.Value
if (Test-XacionaAdministrator) {
    if ($ExpectedUserSid -and $ExpectedUserSid -ne $currentSid) {
        throw 'UAC elevation used a different Windows identity. DPAPI CurrentUser credentials cannot be transferred across Windows users.'
    }
}
elseif ($Elevated) {
    throw 'The elevated XACIONA PostgreSQL worker did not receive administrator privileges.'
}

Write-Host ''
Write-Host '============================================' -ForegroundColor DarkCyan
Write-Host ' XACIONA AUTOMATIC POSTGRESQL PREPARATION' -ForegroundColor Cyan
Write-Host '============================================' -ForegroundColor DarkCyan
Write-Host "Canonical installation: $InstallationDirectory"
Write-Host "Canonical data directory: $DataDirectory"
Write-Host "Canonical endpoint: 127.0.0.1:$Port"
Write-Host 'The application remains on SQLite; this prepares PostgreSQL and validates PG-3.3 through PG-3.5.'

Write-Host "`nDetecting PostgreSQL installation and port ownership..." -ForegroundColor Cyan
$inventory = Invoke-XacionaJsonScript -Path $DetectorPath -Arguments @{ Port = $Port; ManifestPath = $ManifestPath; AsJson = $true } -Description 'PostgreSQL detector'
$freshInstall = ($inventory.Status -eq 'NotInstalled' -and [int]$inventory.InstanceCount -eq 0 -and [int]$inventory.RequestedPortListenerCount -eq 0)
if ($freshInstall) {
    $profile = [pscustomobject]@{ ServiceName = 'XacionaPostgreSQL18'; ServiceAccount = 'xaciona_pgsvc18'; Profile = 'Fresh XACIONA installation' }
    $serviceReady = $false
    Write-Host 'No existing PostgreSQL cluster found. The pinned installer will be downloaded and verified automatically.' -ForegroundColor Yellow
}
else {
    $profile = Get-XacionaProfileFromDetectedInstance -Inventory $inventory
    Write-Host ("Detected supported service profile: {0} ({1})." -f $profile.ServiceName, $profile.Profile) -ForegroundColor Green
    Write-Host "`nChecking existing service health without elevation..." -ForegroundColor Cyan
    $serviceState = Invoke-XacionaJsonScript -Path $ServicePath -Arguments @{
        Action = 'Status'; ServiceName = $profile.ServiceName; InstallationDirectory = $InstallationDirectory;
        DataDirectory = $DataDirectory; ServiceAccount = $profile.ServiceAccount; Port = $profile.CurrentPort; AsJson = $true
    } -Description 'PostgreSQL service status'
    $serviceReady = ($profile.CurrentPort -eq $Port -and $serviceState.Status -eq 'Ready' -and $serviceState.PgIsReady -and
        $serviceState.TcpHost -eq '127.0.0.1' -and $serviceState.LocalOnlyConfigurationManaged -and
        $serviceState.ScramLoopbackAuthenticationManaged)
    if ($serviceReady) { Write-Host 'Existing PostgreSQL service is healthy; no UAC prompt or installer run is needed.' -ForegroundColor Green }
}

if (-not $serviceReady) {
    if (-not (Test-XacionaAdministrator)) {
        Invoke-XacionaElevatedStack -OriginalUserSid $currentSid
    }
    Write-Host "`nInstalling, hardening or normalizing the verified PostgreSQL service..." -ForegroundColor Cyan
    if ($freshInstall) {
        $ensureArguments = @(
            '-ManifestPath', (Quote-XacionaArgument $ManifestPath),
            '-InstallationDirectory', (Quote-XacionaArgument $InstallationDirectory),
            '-DataDirectory', (Quote-XacionaArgument $DataDirectory),
            '-Port', [string]$Port,
            '-ServiceName', $profile.ServiceName,
            '-ServiceAccount', $profile.ServiceAccount,
            '-AsJson'
        )
        Invoke-XacionaPowerShellChild -ScriptPath $EnsurePath -ScriptArguments $ensureArguments -Description 'PostgreSQL provisioning' -TimeoutSeconds 1200
    }
    else {
        # Reuse only the explicitly recognized Program Files cluster/service.
        # The service manager safely applies local-only/SCRAM settings and can
        # normalize the known former 5433 configuration to canonical port 5432.
        $serviceArguments = @(
            '-Action', 'EnsureRunning',
            '-ServiceName', $profile.ServiceName,
            '-InstallationDirectory', (Quote-XacionaArgument $InstallationDirectory),
            '-DataDirectory', (Quote-XacionaArgument $DataDirectory),
            '-ServiceAccount', $profile.ServiceAccount,
            '-Port', [string]$Port,
            '-AsJson'
        )
        Invoke-XacionaPowerShellChild -ScriptPath $ServicePath -ScriptArguments $serviceArguments -Description 'PostgreSQL service hardening and port normalization' -TimeoutSeconds 300
    }
    $serviceState = Invoke-XacionaJsonScript -Path $ServicePath -Arguments @{
        Action = 'Status'; ServiceName = $profile.ServiceName; InstallationDirectory = $InstallationDirectory;
        DataDirectory = $DataDirectory; ServiceAccount = $profile.ServiceAccount; Port = $Port; AsJson = $true
    } -Description 'PostgreSQL post-install health check'
    if ($serviceState.Status -ne 'Ready' -or -not $serviceState.PgIsReady -or
        $serviceState.TcpHost -ne '127.0.0.1' -or -not $serviceState.LocalOnlyConfigurationManaged -or
        -not $serviceState.ScramLoopbackAuthenticationManaged) {
        $failedChecks = @()
        if ($serviceState.Status -ne 'Ready') { $failedChecks += ("Status={0}" -f [string]$serviceState.Status) }
        if (-not $serviceState.PgIsReady) { $failedChecks += 'PgIsReady=false' }
        if ($serviceState.TcpHost -ne '127.0.0.1') { $failedChecks += ("TcpHost={0}" -f [string]$serviceState.TcpHost) }
        if (-not $serviceState.LocalOnlyConfigurationManaged) { $failedChecks += 'LocalOnlyConfigurationManaged=false' }
        if (-not $serviceState.ScramLoopbackAuthenticationManaged) { $failedChecks += 'ScramLoopbackAuthenticationManaged=false' }
        $readinessDetail = [string]$serviceState.ReadinessError
        if ([string]::IsNullOrWhiteSpace($readinessDetail)) { $readinessDetail = 'No additional diagnostic was returned by the service manager.' }
        throw ("PostgreSQL installation/service hardening did not reach the required Ready state. Failed checks: {0}. Detail: {1}" -f ($failedChecks -join ', '), $readinessDetail)
    }
}

Write-Host "`nInitializing or verifying XACIONA database roles and credentials..." -ForegroundColor Cyan
$databaseState = Invoke-XacionaJsonScript -Path $InitializerPath -Arguments @{
    InstallationDirectory = $InstallationDirectory; DataDirectory = $DataDirectory; Port = $Port;
    ServiceName = $profile.ServiceName; ServiceAccount = $profile.ServiceAccount; AsJson = $true
} -Description 'XACIONA database initializer'
if ($databaseState.Status -notin @('Initialized', 'AlreadyInitialized') -or
    $databaseState.Database -ne 'xaciona' -or $databaseState.DatabaseOwner -ne 'xaciona_owner' -or
    $databaseState.SchemaOwner -ne 'xaciona_owner' -or $databaseState.CredentialProvider -ne 'Windows DPAPI CurrentUser' -or
    -not $databaseState.NoPasswordsLogged -or $databaseState.SQLiteChanged) {
    throw 'XACIONA database/role initialization did not satisfy the expected PG-2.6 contract.'
}
Write-Host ("Database and DPAPI role credentials verified: {0}." -f $databaseState.Status) -ForegroundColor Green

Write-Host "`nValidating or deploying the PG-3.3 application schema..." -ForegroundColor Cyan
$credentialModule = Get-XacionaCredentialModule
$migratorCredential = $null
try {
    $migratorCredential = Invoke-XacionaCredentialModuleFunction -Module $credentialModule -FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_migrator' }
    if ([string]::IsNullOrWhiteSpace([string]$migratorCredential.PlainText)) { throw 'The protected migrator credential is empty.' }
    $schemaStatus = Invoke-XacionaPythonModule -Arguments @('-m','app.database.backends.postgresql_runtime_check','--schema-check','--json') -Password $migratorCredential.PlainText -Description 'PG-3.3 schema validation'
    if ($schemaStatus.Status -eq 'Incomplete') {
        Write-Host 'The managed schema is incomplete; applying the idempotent PG-3.3 DDL in its transaction.' -ForegroundColor Yellow
        Invoke-XacionaPsqlSchema -Password $migratorCredential.PlainText
        $schemaStatus = Invoke-XacionaPythonModule -Arguments @('-m','app.database.backends.postgresql_runtime_check','--schema-check','--json') -Password $migratorCredential.PlainText -Description 'PG-3.3 post-deployment validation'
    }
    if ($schemaStatus.Status -ne 'Valid' -or $schemaStatus.RequiredTables -ne 34 -or $schemaStatus.RequiredIndexes -ne 28 -or
        @($schemaStatus.MissingTables).Count -ne 0 -or @($schemaStatus.MissingColumns).Count -ne 0 -or @($schemaStatus.MissingIndexes).Count -ne 0) {
        throw 'PG-3.3 schema validation did not confirm all 34 required tables and 28 required indexes.'
    }
    Write-Host 'PG-3.3 schema: 34 tables, required columns and 28 indexes validated.' -ForegroundColor Green
}
finally {
    if ($migratorCredential) {
        $migratorCredential.PlainText = $null
        if ($migratorCredential.SecureString) { $migratorCredential.SecureString.Dispose() }
    }
    if ($credentialModule) { Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue }
}

Write-Host "`nApplying or verifying PG-3.4 versioned migrations..." -ForegroundColor Cyan
& $MigrationPath -ProjectRoot $ProjectRoot -PythonPath $PythonPath -HostName '127.0.0.1' -Port $Port -Database 'xaciona'

Write-Host "`nRunning live PG-3.5 SQL compatibility smoke checks..." -ForegroundColor Cyan
$credentialModule = Get-XacionaCredentialModule
$migratorCredential = $null
try {
    $migratorCredential = Invoke-XacionaCredentialModuleFunction -Module $credentialModule -FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_migrator' }
    $compatibilityState = Invoke-XacionaPythonModule -Arguments @('-m','app.database.backends.postgresql_runtime_check','--compatibility-smoke','--json') -Password $migratorCredential.PlainText -Description 'PG-3.5 live SQL compatibility verification'
    if ($compatibilityState.Status -ne 'Passed' -or @($compatibilityState.Checks).Count -lt 6 -or $compatibilityState.ApplicationRowsChanged) {
        throw 'PG-3.5 live SQL compatibility verification did not pass all checks.'
    }
    Write-Host ("PG-3.5 live compatibility checks passed: {0}." -f ($compatibilityState.Checks -join ', ')) -ForegroundColor Green
}
finally {
    if ($migratorCredential) {
        $migratorCredential.PlainText = $null
        if ($migratorCredential.SecureString) { $migratorCredential.SecureString.Dispose() }
    }
    if ($credentialModule) { Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue }
}

$result = [pscustomobject]@{
    Status = 'Ready'
    PostgreSQLVersion = $serviceState.Version
    InstallationDirectory = $InstallationDirectory
    DataDirectory = $DataDirectory
    ServiceName = $profile.ServiceName
    ServiceAccountProfile = $profile.ServiceAccount
    Database = 'xaciona'
    DatabaseOwner = 'xaciona_owner'
    MigratorRole = 'xaciona_migrator'
    ApplicationRole = 'xaciona_app'
    Host = '127.0.0.1'
    Port = $Port
    Authentication = 'SCRAM-SHA-256'
    PG33Schema = 'Valid'
    RequiredTables = 34
    RequiredIndexes = 28
    PG34Migration = 'UpToDate'
    PG35LiveCompatibility = 'Passed'
    ApplicationBackendChanged = $false
    ActiveApplicationDatabase = 'SQLite'
    SQLiteChanged = $false
    ProgramDataClusterDeleted = $false
    CompletedAtUtc = [DateTime]::UtcNow.ToString('o')
}
Write-Host ''
Write-Host '============================================' -ForegroundColor DarkCyan
Write-Host ' XACIONA POSTGRESQL STACK READY' -ForegroundColor Green
Write-Host '============================================' -ForegroundColor DarkCyan
Write-Host 'PG-3.3 schema valid; PG-3.4 migration registry up to date; PG-3.5 live compatibility smoke passed.'
Write-Host 'SQLite remains the active application backend. No application rows were imported.'
$result | ConvertTo-Json -Depth 6
