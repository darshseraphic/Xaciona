[CmdletBinding()]
param(
    [string]$InstallationDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18'),
    [string]$DataDirectory = (Join-Path $env:ProgramFiles 'PostgreSQL\18\data'),
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_-]{2,79}$')][string]$ServiceName = 'XacionaPostgreSQL18',
    [ValidatePattern('^[A-Za-z][A-Za-z0-9_]{2,19}$')][string]$ServiceAccount = 'xaciona_pgsvc18',
    [ValidateRange(10, 300)][int]$CommandTimeoutSeconds = 90,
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
    'Set-XacionaPrivateFileAcl',
    'Test-XacionaPostgreSQLVersion'
)
Assert-XacionaModuleFunctionExports -Module $script:XacionaCredentialModule -FunctionNames @(
    'Get-XacionaSecretsDirectory', 'Get-XacionaProtectedCredential',
    'Get-OrCreate-XacionaProtectedCredential', 'ConvertTo-XacionaSecretPlainText',
    'ConvertTo-XacionaSqlLiteral', 'Write-XacionaCredentialIndex'
)

function ConvertFrom-XacionaBoolean {
    param([Parameter(Mandatory)][string]$Value)
    $normalized = $Value.Trim().ToLowerInvariant()
    if ($normalized -in @('t', 'true', '1')) { return $true }
    if ($normalized -in @('f', 'false', '0')) { return $false }
    throw 'PostgreSQL returned an invalid boolean value during initialization.'
}

function Protect-XacionaDiagnostic {
    param([AllowNull()][string]$Text, [string[]]$Secrets)
    $safe = [string]$Text
    foreach ($secret in $Secrets) {
        if (-not [string]::IsNullOrEmpty($secret)) {
            $safe = $safe.Replace($secret, '[REDACTED]')
        }
    }
    return $safe
}

function Invoke-XacionaPsql {
    param(
        [Parameter(Mandatory)][string]$PsqlPath,
        [Parameter(Mandatory)][ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$User,
        [Parameter(Mandatory)][ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$Database,
        [Parameter(Mandatory)][ValidateRange(1, 65535)][int]$DatabasePort,
        [Parameter(Mandatory)][System.Security.SecureString]$SecurePassword,
        [Parameter(Mandatory)][string]$SqlText,
        [Parameter(Mandatory)][int]$TimeoutSeconds,
        [string[]]$KnownSecrets = @()
    )

    $password = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'ConvertTo-XacionaSecretPlainText' -ArgumentTable @{ SecureValue = $SecurePassword }
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $PsqlPath
    $start.Arguments = ('-X -q -w -h 127.0.0.1 -p {0} -U {1} -d {2} -A -t -F "|" -v ON_ERROR_STOP=1' -f $DatabasePort, $User, $Database)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables['PGPASSWORD'] = $password
    $start.EnvironmentVariables['PGCONNECT_TIMEOUT'] = '5'
    $start.EnvironmentVariables['PGAPPNAME'] = 'XACIONA-PG2-6'

    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        # Drain both output pipes asynchronously while feeding SQL over stdin.
        # No role password is written to a file or included in process arguments.
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $process.StandardInput.Write($SqlText)
        $process.StandardInput.Close()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            try { $process.Kill() } catch { }
            throw 'PostgreSQL initialization command timed out; no automatic credential rotation or destructive recovery was attempted.'
        }
        $process.WaitForExit()
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) {
            $safeError = Protect-XacionaDiagnostic -Text $stderr -Secrets ($KnownSecrets + @($password))
            throw ("PostgreSQL initialization command failed (psql exit code {0}). {1}" -f $process.ExitCode, $safeError.Trim())
        }
        return [string]$stdout
    }
    finally {
        $start.EnvironmentVariables.Remove('PGPASSWORD')
        $password = $null
        $process.Dispose()
    }
}

function Invoke-XacionaPsqlPlainQuery {
    param(
        [Parameter(Mandatory)][string]$PsqlPath,
        [Parameter(Mandatory)][ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$User,
        [Parameter(Mandatory)][ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$Database,
        [Parameter(Mandatory)][int]$DatabasePort,
        [Parameter(Mandatory)][System.Security.SecureString]$SecurePassword,
        [Parameter(Mandatory)][string]$Query,
        [Parameter(Mandatory)][int]$TimeoutSeconds,
        [string[]]$KnownSecrets = @()
    )
    return Invoke-XacionaPsql -PsqlPath $PsqlPath -User $User -Database $Database `
        -DatabasePort $DatabasePort -SecurePassword $SecurePassword -SqlText ($Query + "`r`n") `
        -TimeoutSeconds $TimeoutSeconds -KnownSecrets $KnownSecrets
}

function Get-XacionaExistingRoleState {
    param([string]$Output)
    $roles = @{}
    foreach ($line in ($Output -split "`r?`n")) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $parts = $line.Split('|')
        if ($parts.Count -ne 8) { throw 'PostgreSQL returned an unexpected role inventory row.' }
        $roles[$parts[0]] = [pscustomobject]@{
            CanLogin = ConvertFrom-XacionaBoolean $parts[1]
            IsSuperuser = ConvertFrom-XacionaBoolean $parts[2]
            CanCreateDb = ConvertFrom-XacionaBoolean $parts[3]
            CanCreateRole = ConvertFrom-XacionaBoolean $parts[4]
            CanReplicate = ConvertFrom-XacionaBoolean $parts[5]
            BypassRls = ConvertFrom-XacionaBoolean $parts[6]
            Inherit = ConvertFrom-XacionaBoolean $parts[7]
        }
    }
    return $roles
}

function Assert-XacionaRolePolicy {
    param([hashtable]$Roles)
    $expected = @{
        xaciona_owner = @{ CanLogin = $false }
        xaciona_migrator = @{ CanLogin = $true }
        xaciona_app = @{ CanLogin = $true }
    }
    foreach ($roleName in $expected.Keys) {
        if (-not $Roles.ContainsKey($roleName)) { continue }
        $role = $Roles[$roleName]
        if ($role.CanLogin -ne $expected[$roleName].CanLogin -or $role.IsSuperuser -or
            $role.CanCreateDb -or $role.CanCreateRole -or $role.CanReplicate -or
            $role.BypassRls -or $role.Inherit) {
            throw "Existing PostgreSQL role '$roleName' does not match XACIONA's least-privilege role policy. No role attributes or passwords were changed."
        }
    }
}


if ($ValidateModulesOnly) {
    $versionAccepted = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule `
        -FunctionName 'Test-XacionaPostgreSQLVersion' -ArgumentTable @{ VersionText = '18.7' }
    $sqlLiteral = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule `
        -FunctionName 'ConvertTo-XacionaSqlLiteral' -ArgumentTable @{ Value = "XACIONA's module probe" }
    if (-not $versionAccepted -or $sqlLiteral -ne "'XACIONA''s module probe'") {
        throw 'XACIONA database initialization module preflight returned an unexpected helper result.'
    }
    $preflightResult = [pscustomobject]@{
        Status = 'ModulePreflightPassed'
        ProvisioningModule = $script:XacionaProvisioningModule.Name
        CredentialModule = $script:XacionaCredentialModule.Name
        DatabaseInitialized = $false
    }
    if ($AsJson) { $preflightResult | ConvertTo-Json -Depth 4 } else { $preflightResult }
    return
}

if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
    throw 'XACIONA database initialization requires supported 64-bit Windows and a 64-bit PowerShell process.'
}
$hostProfile = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaSupportedWindowsHostProfile'
$InstallationDirectory = [System.IO.Path]::GetFullPath($InstallationDirectory)
$DataDirectory = [System.IO.Path]::GetFullPath($DataDirectory)
$binaryDirectory = [System.IO.Path]::GetFullPath((Join-Path $InstallationDirectory 'bin'))
$psqlPath = Join-Path $binaryDirectory 'psql.exe'
foreach ($requiredPath in @($psqlPath, (Join-Path $DataDirectory 'PG_VERSION'))) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required PostgreSQL file is missing: $requiredPath"
    }
    $requiredItem = Get-Item -LiteralPath $requiredPath -Force
    if (($requiredItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "Required PostgreSQL file is a reparse point: $requiredPath"
    }
}
if ((Get-Content -LiteralPath (Join-Path $DataDirectory 'PG_VERSION') -Raw).Trim() -ne '18') {
    throw 'The selected PostgreSQL cluster is not the approved PostgreSQL 18 cluster.'
}

# PG-2.5 Status performs an authenticated, read-only check against the exact
# XACIONA service, binary/data paths, service account, localhost policy and SCRAM.
$serviceManager = Join-Path $scriptDirectory 'ensure-postgresql-service.ps1'
$serviceText = (& $serviceManager -Action Status -ServiceName $ServiceName `
    -InstallationDirectory $InstallationDirectory -DataDirectory $DataDirectory `
    -ServiceAccount $ServiceAccount -Port $Port -AsJson | Out-String).Trim()
if ([string]::IsNullOrWhiteSpace($serviceText)) {
    throw 'PG-2.5 service verification returned no status. Database initialization is blocked.'
}
$serviceState = $serviceText | ConvertFrom-Json -ErrorAction Stop
if ($serviceState.Status -ne 'Ready' -or $serviceState.ServiceName -ne $ServiceName -or
    [int]$serviceState.Port -ne $Port -or
    -not [string]::Equals([string]$serviceState.InstallationDirectory, $InstallationDirectory, [StringComparison]::OrdinalIgnoreCase) -or
    -not [string]::Equals([string]$serviceState.DataDirectory, $DataDirectory, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The XACIONA PostgreSQL service did not pass the exact PG-2.5 readiness/identity checks. No database objects were changed.'
}

$secretsDirectory = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-XacionaSecretsDirectory'
$lockPath = Join-Path $secretsDirectory 'postgresql-initialization.lock'
$lockStream = $null
$appCredential = $null
$migratorCredential = $null
$bootstrapCredential = $null
try {
    try {
        if (-not (Test-Path -LiteralPath $lockPath)) {
            $creator = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::CreateNew,
                [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
            $creator.Dispose()
            Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Set-XacionaPrivateFileAcl' -ArgumentTable @{ LiteralPath = $lockPath } | Out-Null
        }
        $lockItem = Get-Item -LiteralPath $lockPath -Force
        if ($lockItem.PSIsContainer -or (($lockItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw 'The database initialization lock must be a regular file.'
        }
        $lockStream = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate,
            [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
    }
    catch {
        throw 'Another PostgreSQL initialization may be running, or the XACIONA credential-store lock is unavailable. No database changes were made.'
    }

    $bootstrapCredential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'postgres' }
    $bootstrapSecret = [string]$bootstrapCredential.PlainText

    $roleInventoryQuery = @'
SELECT rolname || '|' || rolcanlogin::text || '|' || rolsuper::text || '|' || rolcreatedb::text || '|' || rolcreaterole::text || '|' || rolreplication::text || '|' || rolbypassrls::text || '|' || rolinherit::text
FROM pg_roles
WHERE rolname IN ('xaciona_owner', 'xaciona_migrator', 'xaciona_app')
ORDER BY rolname;
'@
    $roleInventoryOutput = Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $roleInventoryQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets @($bootstrapSecret)
    $existingRoles = Get-XacionaExistingRoleState -Output $roleInventoryOutput
    Assert-XacionaRolePolicy -Roles $existingRoles

    $databaseStateQuery = "SELECT pg_get_userbyid(datdba) || '|' || pg_encoding_to_char(encoding) FROM pg_database WHERE datname = 'xaciona';"
    $databaseStateOutput = Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $databaseStateQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets @($bootstrapSecret)
    $databaseState = ([string]$databaseStateOutput).Trim()
    $databaseExists = -not [string]::IsNullOrWhiteSpace($databaseState)
    if ($databaseExists) {
        $dbParts = $databaseState.Split('|')
        if ($dbParts.Count -ne 2 -or $dbParts[0] -ne 'xaciona_owner' -or $dbParts[1] -ne 'UTF8') {
            throw 'An existing xaciona database has an unexpected owner or encoding. It will not be altered, dropped, or reinitialized.'
        }
    }

    $schemaExists = $false
    if ($databaseExists) {
        $schemaQuery = "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'xaciona';"
        $schemaOutput = Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'xaciona' `
            -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $schemaQuery `
            -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets @($bootstrapSecret)
        $schemaOwner = ([string]$schemaOutput).Trim()
        $schemaExists = -not [string]::IsNullOrWhiteSpace($schemaOwner)
        if ($schemaExists -and $schemaOwner -ne 'xaciona_owner') {
            throw "An existing xaciona schema is owned by '$schemaOwner', not xaciona_owner. It will not be reassigned automatically."
        }
    }

    # Inspect every direct membership touching the three managed roles. This
    # prevents a pre-existing membership in a powerful built-in role from
    # silently broadening app/migrator privileges.
    $membershipQuery = @'
SELECT granted_role.rolname || '|' || member_role.rolname || '|' || m.admin_option::text || '|' || m.inherit_option::text || '|' || m.set_option::text
FROM pg_auth_members m
JOIN pg_roles granted_role ON granted_role.oid = m.roleid
JOIN pg_roles member_role ON member_role.oid = m.member
WHERE granted_role.rolname IN ('xaciona_owner', 'xaciona_migrator', 'xaciona_app')
   OR member_role.rolname IN ('xaciona_owner', 'xaciona_migrator', 'xaciona_app')
ORDER BY granted_role.rolname, member_role.rolname;
'@
    $membershipOutput = Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $membershipQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets @($bootstrapSecret)
    $membership = @(([string]$membershipOutput -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    if ($membership.Count -gt 1 -or ($membership.Count -eq 1 -and $membership[0] -ne 'xaciona_owner|xaciona_migrator|false|false|true')) {
        throw 'Existing membership links involving XACIONA-managed roles are broader or different from the approved owner-to-migrator SET-only relationship. No role memberships were changed.'
    }

    # Protect role credentials before creating their PostgreSQL roles. If the
    # process is interrupted after this point, the next run reuses the same
    # DPAPI files rather than generating a different password or resetting an
    # existing PostgreSQL role password.
    if ($existingRoles.ContainsKey('xaciona_app')) {
        $appCredential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_app' }
        $appCredential | Add-Member -NotePropertyName Reused -NotePropertyValue $true
    }
    else {
        $appCredential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-OrCreate-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_app' }
    }
    if ($existingRoles.ContainsKey('xaciona_migrator')) {
        $migratorCredential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_migrator' }
        $migratorCredential | Add-Member -NotePropertyName Reused -NotePropertyValue $true
    }
    else {
        $migratorCredential = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'Get-OrCreate-XacionaProtectedCredential' -ArgumentTable @{ RoleName = 'xaciona_migrator' }
    }

    $knownSecrets = @($bootstrapSecret, [string]$appCredential.PlainText, [string]$migratorCredential.PlainText)
    $ownerCreate = @'
SELECT 'CREATE ROLE xaciona_owner NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xaciona_owner')
\gexec
'@
    # A PowerShell here-string does not reliably provide the delimiter needed
    # before the next concatenated psql command. Keep psql meta-commands on
    # their own physical line so they cannot merge into e.g. \gexecSELECT.
    $ownerCreate += "`r`n"
    $appCreateSql = "SELECT format('CREATE ROLE xaciona_app LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', " +
        (Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'ConvertTo-XacionaSqlLiteral' -ArgumentTable @{ Value = [string]$appCredential.PlainText }) + ") WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xaciona_app')`r`n\gexec`r`n"
    $migratorCreateSql = "SELECT format('CREATE ROLE xaciona_migrator LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', " +
        (Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule -FunctionName 'ConvertTo-XacionaSqlLiteral' -ArgumentTable @{ Value = [string]$migratorCredential.PlainText }) + ") WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xaciona_migrator')`r`n\gexec`r`n"
    $createDatabase = @'
SELECT 'CREATE DATABASE xaciona OWNER xaciona_owner ENCODING ''UTF8'' TEMPLATE template0'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'xaciona')
\gexec
'@
    $createDatabase += "`r`n"
    $bootstrapSql = "\set ON_ERROR_STOP on`r`nSET client_min_messages = warning;`r`n" +
        $ownerCreate + $appCreateSql + $migratorCreateSql +
        "GRANT xaciona_owner TO xaciona_migrator WITH ADMIN FALSE, INHERIT FALSE, SET TRUE;`r`n" +
        $createDatabase + "\connect xaciona`r`n" +
        "REVOKE CONNECT, TEMPORARY ON DATABASE xaciona FROM PUBLIC;`r`n" +
        "GRANT CONNECT ON DATABASE xaciona TO xaciona_app, xaciona_migrator;`r`n" +
        "CREATE SCHEMA IF NOT EXISTS xaciona AUTHORIZATION xaciona_owner;`r`n" +
        "REVOKE ALL ON SCHEMA xaciona FROM PUBLIC;`r`n" +
        "REVOKE ALL ON SCHEMA public FROM PUBLIC;`r`n"

    [void](Invoke-XacionaPsql -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -SqlText $bootstrapSql `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets)

    # Verify role attributes, database/schema ownership and migrator SET ROLE
    # membership from PostgreSQL itself; do not infer success from installer exit.
    $postRoleOutput = Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $roleInventoryQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets
    $finalRoles = Get-XacionaExistingRoleState -Output $postRoleOutput
    foreach ($requiredRole in @('xaciona_owner', 'xaciona_migrator', 'xaciona_app')) {
        if (-not $finalRoles.ContainsKey($requiredRole)) { throw "PostgreSQL did not create required role '$requiredRole'." }
    }
    Assert-XacionaRolePolicy -Roles $finalRoles

    $finalDatabaseState = ([string](Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $databaseStateQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets)).Trim()
    if ($finalDatabaseState -ne 'xaciona_owner|UTF8') {
        throw 'PostgreSQL database owner/encoding verification failed.'
    }
    $finalSchemaOwner = ([string](Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'xaciona' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString `
        -Query "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'xaciona';" `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets)).Trim()
    if ($finalSchemaOwner -ne 'xaciona_owner') { throw 'PostgreSQL xaciona schema ownership verification failed.' }

    $finalMembership = @(([string](Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'postgres' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $membershipQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets) -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    if ($finalMembership.Count -ne 1 -or $finalMembership[0] -ne 'xaciona_owner|xaciona_migrator|false|false|true') {
        throw 'PostgreSQL managed role membership verification failed; unexpected membership entries were detected.'
    }

    $appAuth = ([string](Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'xaciona_app' -Database 'xaciona' `
        -DatabasePort $Port -SecurePassword $appCredential.SecureString -Query 'SELECT current_user;' `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets)).Trim()
    if ($appAuth -ne 'xaciona_app') { throw 'The stored xaciona_app credential could not authenticate as the expected role.' }

    $migratorAuthQuery = "SELECT current_user;`r`nSET ROLE xaciona_owner;`r`nSELECT current_user;`r`nRESET ROLE;`r`n"
    $migratorAuth = Invoke-XacionaPsql -PsqlPath $psqlPath -User 'xaciona_migrator' -Database 'xaciona' `
        -DatabasePort $Port -SecurePassword $migratorCredential.SecureString -SqlText $migratorAuthQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets
    $authLines = @($migratorAuth -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() })
    if ($authLines -notcontains 'xaciona_migrator' -or $authLines -notcontains 'xaciona_owner') {
        throw 'The stored xaciona_migrator credential could not authenticate and SET ROLE xaciona_owner.'
    }

    $connectPolicyQuery = @'
SELECT has_database_privilege('xaciona_app', 'xaciona', 'CONNECT')::text || '|' ||
       has_database_privilege('xaciona_app', 'xaciona', 'TEMPORARY')::text || '|' ||
       has_schema_privilege('xaciona_app', 'xaciona', 'USAGE')::text || '|' ||
       has_schema_privilege('xaciona_app', 'xaciona', 'CREATE')::text;
'@
    $connectPolicy = ([string](Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'xaciona' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $connectPolicyQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets)).Trim()
    $connectParts = $connectPolicy.Split('|')
    if ($connectParts.Count -ne 4 -or $connectParts[0] -notin @('t', 'true')) {
        throw 'The XACIONA application role does not have CONNECT on its database.'
    }
    $appPrivilegeProfile = if (@($connectParts[1..3] | Where-Object { $_ -notin @('f', 'false') }).Count -eq 0) {
        'CONNECT only at PG-2.6 baseline'
    }
    else {
        'CONNECT plus explicitly granted database/schema privileges; preserved for forward compatibility'
    }
    $migratorPrivilegeQuery = @'
SELECT has_database_privilege('xaciona_migrator', 'xaciona', 'CONNECT')::text || '|' ||
       has_database_privilege('xaciona_migrator', 'xaciona', 'CREATE')::text || '|' ||
       has_schema_privilege('xaciona_migrator', 'xaciona', 'USAGE')::text || '|' ||
       has_schema_privilege('xaciona_migrator', 'xaciona', 'CREATE')::text;
'@
    $migratorPrivilegeProfile = ([string](Invoke-XacionaPsqlPlainQuery -PsqlPath $psqlPath -User 'postgres' -Database 'xaciona' `
        -DatabasePort $Port -SecurePassword $bootstrapCredential.SecureString -Query $migratorPrivilegeQuery `
        -TimeoutSeconds $CommandTimeoutSeconds -KnownSecrets $knownSecrets)).Trim()
    if ($migratorPrivilegeProfile -ne 'true|false|false|false' -and $migratorPrivilegeProfile -ne 't|f|f|f') {
        throw 'The migrator inherits owner/database/schema privileges without SET ROLE; this exceeds the approved PG-2.6 role policy.'
    }

    $credentialIndexPath = Invoke-XacionaModuleFunction -Module $script:XacionaCredentialModule `
        -FunctionName 'Write-XacionaCredentialIndex' -ArgumentTable @{ `
            AppCredentialPath = $appCredential.Path; `
            MigratorCredentialPath = $migratorCredential.Path `
        }

    $result = [pscustomobject]@{
        Status = if ($databaseExists -and $schemaExists -and $existingRoles.Count -eq 3) { 'AlreadyInitialized' } else { 'Initialized' }
        Database = 'xaciona'
        Encoding = 'UTF8'
        DatabaseOwner = 'xaciona_owner'
        Schema = 'xaciona'
        SchemaOwner = 'xaciona_owner'
        Roles = @(
            [pscustomobject]@{ Name = 'xaciona_owner'; Login = $false; Purpose = 'Database/schema ownership' },
            [pscustomobject]@{ Name = 'xaciona_migrator'; Login = $true; Purpose = 'Schema migrations; SET ROLE xaciona_owner' },
            [pscustomobject]@{ Name = 'xaciona_app'; Login = $true; Purpose = 'Normal application connectivity' }
        )
        ApplicationRolePrivileges = $appPrivilegeProfile
        CredentialProvider = 'Windows DPAPI CurrentUser'
        CredentialIndex = $credentialIndexPath
        CredentialFiles = @(
            [System.IO.Path]::GetFileName($appCredential.Path),
            [System.IO.Path]::GetFileName($migratorCredential.Path)
        )
        AppCredentialReused = [bool]$appCredential.Reused
        MigratorCredentialReused = [bool]$migratorCredential.Reused
        ServiceName = $ServiceName
        Port = $Port
        Host = $hostProfile
        NoPasswordsLogged = $true
        SQLiteChanged = $false
    }
    if ($AsJson) { $result | ConvertTo-Json -Depth 7 } else { $result }
}
finally {
    if ($null -ne $lockStream) { $lockStream.Dispose() }
    # Drop managed plaintext strings that contain credentials as soon as the
    # psql work has finished. .NET strings are immutable; nulling references
    # shortens their lifetime but is not a guaranteed memory wipe.
    $knownSecrets = $null
    $bootstrapSql = $null
    $appCreateSql = $null
    $migratorCreateSql = $null
    $bootstrapSecret = $null
    if ($null -ne $bootstrapCredential) { $bootstrapCredential.PlainText = $null; $bootstrapCredential.SecureString.Dispose() }
    if ($null -ne $appCredential) { $appCredential.PlainText = $null; $appCredential.SecureString.Dispose() }
    if ($null -ne $migratorCredential) { $migratorCredential.PlainText = $null; $migratorCredential.SecureString.Dispose() }
}
