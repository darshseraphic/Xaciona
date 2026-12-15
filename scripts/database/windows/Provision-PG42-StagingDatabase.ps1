[CmdletBinding()]
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [ValidateSet('xaciona_pg42_test')][string]$Database = 'xaciona_pg42_test',
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [string]$PsqlPath = 'C:\Program Files\PostgreSQL\18\bin\psql.exe',
    [switch]$SkipFinalPreflight,
    [switch]$ResumeExisting
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Creates a fresh, isolated PG-4.2 staging database. It never drops or resets an
# existing database, never imports application rows, and never changes SQLite.
# PostgreSQL role passwords are read from the existing CurrentUser DPAPI store.

function ConvertFrom-PgBoolean {
    param([Parameter(Mandatory)][string]$Value)
    switch ($Value.Trim().ToLowerInvariant()) {
        { $_ -in @('t', 'true', '1') } { return $true }
        { $_ -in @('f', 'false', '0') } { return $false }
        default { throw 'PostgreSQL returned an invalid boolean value.' }
    }
}

function ConvertTo-XacionaProvisioningPlainText {
    [CmdletBinding()]
    param([Parameter(Mandatory)][System.Security.SecureString]$SecureValue)

    $pointer = [IntPtr]::Zero
    try {
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        if ($pointer -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        }
    }
}

function Invoke-XacionaPsql {
    param(
        [Parameter(Mandatory)][string]$Psql,
        [Parameter(Mandatory)][ValidateRange(1, 65535)][int]$Port,
        [Parameter(Mandatory)][ValidateSet('postgres', 'xaciona_app', 'xaciona_migrator')][string]$User,
        [Parameter(Mandatory)][ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$DatabaseName,
        [Parameter(Mandatory)][System.Security.SecureString]$Password,
        [Parameter(Mandatory)][string]$Sql,
        [int]$TimeoutSeconds = 60
    )

    $plain = ConvertTo-XacionaProvisioningPlainText -SecureValue $Password
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $Psql
    $start.Arguments = ('-X -q -w -h 127.0.0.1 -p {0} -U {1} -d {2} -A -t -F "|" -v ON_ERROR_STOP=1' -f $Port, $User, $DatabaseName)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables['PGPASSWORD'] = $plain
    $plain = $null
    $start.EnvironmentVariables['PGCONNECT_TIMEOUT'] = '5'
    $start.EnvironmentVariables['PGAPPNAME'] = 'XACIONA-PG42-StagingProvisioner'
    $process = [System.Diagnostics.Process]::new()
    $process.StartInfo = $start
    try {
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $process.StandardInput.Write($Sql)
        $process.StandardInput.Close()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            try { $process.Kill() } catch { }
            throw 'PostgreSQL command timed out. The staging database was not automatically dropped; inspect it before retrying.'
        }
        $process.WaitForExit()
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) {
            $safeError = [string]$stderr
            if (-not [string]::IsNullOrEmpty($plain)) { $safeError = $safeError.Replace($plain, '[REDACTED]') }
            throw ('PostgreSQL command failed (psql exit code {0}). {1}' -f $process.ExitCode, $safeError.Trim())
        }
        return [string]$stdout
    }
    finally {
        $start.EnvironmentVariables.Remove('PGPASSWORD')
        $plain = $null
        $process.Dispose()
    }
}

$root = [System.IO.Path]::GetFullPath($ProjectRoot)
$credentialManifest = Join-Path $root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$schemaFile = Join-Path $root 'app\database\backends\postgresql_schema.sql'
$migrationRunner = Join-Path $root 'scripts\database\windows\apply-postgresql-migrations.ps1'
$preflightRunner = Join-Path $root 'scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1'
$requiredPaths = @($credentialManifest, $schemaFile, $migrationRunner, $PsqlPath)
if (-not $SkipFinalPreflight) { $requiredPaths += $preflightRunner }
foreach ($path in $requiredPaths) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Required XACIONA/PostgreSQL file not found: $path" }
}
if ($env:OS -ne 'Windows_NT' -or [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'PG-4.2 staging provisioning requires Windows and the existing CurrentUser DPAPI credential store.'
}
$service = Get-Service -Name 'postgresql-x64-18' -ErrorAction Stop
if ($service.Status -ne 'Running') { throw 'PostgreSQL 18 service is not running.' }
$versionText = (& $PsqlPath --version 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $versionText -notmatch 'PostgreSQL\) 18\.') {
    throw 'The configured psql client is not PostgreSQL 18.'
}

$credentialModule = $null
$adminCredential = $null
$appCredential = $null
$migratorCredential = $null
$createdDatabase = $false

try {
    $credentialModule = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $adminCredential = Get-XacionaProtectedCredential -RoleName 'postgres'
    $appCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    $migratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'

    Write-Host 'XACIONA PG-4.2 isolated staging database provisioning' -ForegroundColor Cyan
    Write-Host "Project:  $root"
    Write-Host "Database: $Database"
    Write-Host "Endpoint: 127.0.0.1:$Port"
    Write-Host 'Credentials: CurrentUser DPAPI; passwords are not written to disk or command arguments.'
    Write-Host 'SQLite: untouched. Application records: not imported.'
    if ($ResumeExisting) { Write-Host 'Mode: guarded recovery of an existing empty PG-4.2 staging database.' }

    # Verify the administrator DPAPI secret against this exact server and
    # reject any trust-based HBA rule before performing database changes.
    $serverCheck = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName postgres `
        -Password $adminCredential.SecureString -Sql @'
SELECT current_user || '|' || current_setting('server_version_num') || '|' ||
       (SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL) || '|' ||
       (SELECT count(*) FROM pg_hba_file_rules WHERE auth_method = 'trust' AND error IS NULL);
'@
    $serverParts = ([string]$serverCheck).Trim().Split('|')
    if ($serverParts.Count -ne 4 -or $serverParts[0] -ne 'postgres') { throw 'PostgreSQL administrator credential verification failed.' }
    if ([int]$serverParts[1] -lt 180007) { throw 'PostgreSQL server must be version 18.7 or newer within major version 18.' }
    if ([int]$serverParts[2] -ne 0) { throw 'pg_hba.conf contains one or more invalid rules. Correct them before provisioning.' }
    if ([int]$serverParts[3] -ne 0) { throw 'One or more active trust authentication rules remain. Restore SCRAM authentication before provisioning.' }

    # Validate the three managed role attributes and the single approved
    # owner-to-migrator SET-only membership, matching PG-3's role contract.
    $roleOutput = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName postgres `
        -Password $adminCredential.SecureString -Sql @'
SELECT rolname || '|' || rolcanlogin::text || '|' || rolsuper::text || '|' ||
       rolcreatedb::text || '|' || rolcreaterole::text || '|' || rolreplication::text || '|' ||
       rolbypassrls::text || '|' || rolinherit::text
FROM pg_roles
WHERE rolname IN ('xaciona_owner','xaciona_migrator','xaciona_app')
ORDER BY rolname;
'@
    $roleMap = @{}
    foreach ($line in ([string]$roleOutput -split "`r?`n")) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $parts = $line.Trim().Split('|')
        if ($parts.Count -ne 8) { throw 'Unexpected PostgreSQL role-inventory output.' }
        $roleMap[$parts[0]] = [pscustomobject]@{
            Login = ConvertFrom-PgBoolean $parts[1]
            Superuser = ConvertFrom-PgBoolean $parts[2]
            CreateDb = ConvertFrom-PgBoolean $parts[3]
            CreateRole = ConvertFrom-PgBoolean $parts[4]
            Replication = ConvertFrom-PgBoolean $parts[5]
            BypassRls = ConvertFrom-PgBoolean $parts[6]
            Inherit = ConvertFrom-PgBoolean $parts[7]
        }
    }
    if ($roleMap.Count -ne 3) { throw 'One or more required XACIONA PostgreSQL roles are missing.' }
    if ($roleMap.xaciona_owner.Login -or $roleMap.xaciona_owner.Superuser -or $roleMap.xaciona_owner.CreateDb -or $roleMap.xaciona_owner.CreateRole -or $roleMap.xaciona_owner.Replication -or $roleMap.xaciona_owner.BypassRls -or $roleMap.xaciona_owner.Inherit) {
        throw 'xaciona_owner does not match the restricted NOLOGIN/NOINHERIT owner-role policy.'
    }
    foreach ($roleName in @('xaciona_app', 'xaciona_migrator')) {
        $role = $roleMap[$roleName]
        if (-not $role.Login -or $role.Superuser -or $role.CreateDb -or $role.CreateRole -or $role.Replication -or $role.BypassRls -or $role.Inherit) {
            throw "$roleName does not match the restricted LOGIN/NOINHERIT role policy."
        }
    }

    $membershipOutput = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName postgres `
        -Password $adminCredential.SecureString -Sql @'
SELECT granted_role.rolname || '|' || member_role.rolname || '|' ||
       m.admin_option::text || '|' || m.inherit_option::text || '|' || m.set_option::text
FROM pg_auth_members AS m
JOIN pg_roles AS granted_role ON granted_role.oid = m.roleid
JOIN pg_roles AS member_role ON member_role.oid = m.member
WHERE granted_role.rolname IN ('xaciona_owner','xaciona_migrator','xaciona_app')
   OR member_role.rolname IN ('xaciona_owner','xaciona_migrator','xaciona_app')
ORDER BY granted_role.rolname, member_role.rolname;
'@
    $membershipLines = @(([string]$membershipOutput -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim().ToLowerInvariant() })
    if ($membershipLines.Count -ne 1 -or $membershipLines[0] -ne 'xaciona_owner|xaciona_migrator|false|false|true') {
        throw 'XACIONA role memberships differ from the approved owner-to-migrator SET-only relationship.'
    }

    # A first run creates a fresh database. A recovery run may continue only
    # after verifying that the existing target is the exact empty PG-3 staging
    # database left by this provisioner. No existing database is dropped.
    $existing = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName postgres `
        -Password $adminCredential.SecureString -Sql ("SELECT pg_get_userbyid(datdba) || '|' || pg_encoding_to_char(encoding) FROM pg_database WHERE datname = '{0}';`r`n" -f $Database)
    $existingText = ([string]$existing).Trim()
    if (-not [string]::IsNullOrWhiteSpace($existingText)) {
        if (-not $ResumeExisting) {
            throw "Database '$Database' already exists. It was not modified or dropped. Use -ResumeExisting only after inspecting this isolated staging database."
        }

        $databaseParts = $existingText.Split('|')
        if ($databaseParts.Count -ne 2 -or $databaseParts[0] -ne 'xaciona_owner' -or $databaseParts[1] -ne 'UTF8') {
            throw "Existing database '$Database' does not match the required xaciona_owner/UTF8 staging identity. No changes were made."
        }

        $resumeState = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName $Database `
            -Password $adminCredential.SecureString -Sql @'
SELECT current_database() || '|' ||
       COALESCE((SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'xaciona'), 'missing') || '|' ||
       (SELECT count(*)::text FROM information_schema.tables WHERE table_schema = 'xaciona' AND table_type = 'BASE TABLE') || '|' ||
       (SELECT count(*)::text FROM xaciona.xaciona_schema_migrations) || '|' ||
       COALESCE((SELECT version || ':' || name FROM xaciona.xaciona_schema_migrations ORDER BY version DESC LIMIT 1), 'none');
'@
        $resumeParts = ([string]$resumeState).Trim().Split('|')
        if ($resumeParts.Count -ne 5 -or $resumeParts[0] -ne $Database -or
            $resumeParts[1] -ne 'xaciona_owner' -or [int]$resumeParts[2] -ne 34 -or
            [int]$resumeParts[3] -ne 1 -or
            $resumeParts[4] -ne '0001:postgresql_pg33_application_schema_baseline') {
            throw "Existing database '$Database' is not the expected PG-3.3/PG-3.4 staging state. No changes were made."
        }

        # Check every application table, not just users. The migration ledger
        # is excluded; all 33 application tables must still contain zero rows.
        $tableCounts = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName $Database `
            -Password $adminCredential.SecureString -Sql @'
SELECT format('SELECT %L || ''|'' || count(*)::text FROM %I.%I;', table_name, table_schema, table_name)
FROM information_schema.tables
WHERE table_schema = 'xaciona'
  AND table_type = 'BASE TABLE'
  AND table_name <> 'xaciona_schema_migrations'
ORDER BY table_name
\gexec
'@
        $countLines = @(([string]$tableCounts -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
        if ($countLines.Count -ne 33) {
            throw "Existing staging database contains an unexpected number of application tables ($($countLines.Count)); expected 33. No changes were made."
        }
        foreach ($countLine in $countLines) {
            $countParts = $countLine.Trim().Split('|')
            if ($countParts.Count -ne 2 -or $countParts[0] -notmatch '^[a-z_][a-z0-9_]*$' -or
                $countParts[1] -notmatch '^0$') {
                throw 'Existing staging database contains application rows or an unrecognized table-count result. No changes were made.'
            }
        }

        Write-Host 'Verified existing isolated staging database; all 33 application tables are empty.' -ForegroundColor Green
        $databaseSecuritySql = @"
REVOKE CONNECT, TEMPORARY ON DATABASE $Database FROM PUBLIC;
GRANT CONNECT ON DATABASE $Database TO xaciona_app, xaciona_migrator;
REVOKE CREATE, TEMPORARY ON DATABASE $Database FROM xaciona_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA xaciona FROM PUBLIC;
"@
        Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName $Database `
            -Password $adminCredential.SecureString -Sql ($databaseSecuritySql + "`r`n") | Out-Null
        Write-Host 'Reasserted staging database and schema access controls.' -ForegroundColor Green
    }
    else {
        if ($ResumeExisting) {
            throw "-ResumeExisting was supplied, but database '$Database' does not exist. No database was created."
        }

        Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName postgres -Password $adminCredential.SecureString `
            -Sql ("CREATE DATABASE {0} OWNER xaciona_owner ENCODING 'UTF8' TEMPLATE template0;`r`n" -f $Database) | Out-Null
        $createdDatabase = $true
        Write-Host 'Created isolated PostgreSQL database.' -ForegroundColor Green

        $databaseSecuritySql = @"
REVOKE CONNECT, TEMPORARY ON DATABASE $Database FROM PUBLIC;
GRANT CONNECT ON DATABASE $Database TO xaciona_app, xaciona_migrator;
REVOKE CREATE, TEMPORARY ON DATABASE $Database FROM xaciona_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA xaciona AUTHORIZATION xaciona_owner;
REVOKE ALL ON SCHEMA xaciona FROM PUBLIC;
"@
        Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName $Database `
            -Password $adminCredential.SecureString -Sql ($databaseSecuritySql + "`r`n") | Out-Null
        Write-Host 'Applied database, public-schema, and managed-schema access controls.' -ForegroundColor Green

        # Deploy the checked-in PG-3.3 DDL as xaciona_migrator. The SQL script
        # itself performs BEGIN / SET ROLE xaciona_owner / COMMIT.
        $schemaSql = [System.IO.File]::ReadAllText($schemaFile, [System.Text.Encoding]::UTF8)
        Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User xaciona_migrator -DatabaseName $Database `
            -Password $migratorCredential.SecureString -Sql $schemaSql -TimeoutSeconds 180 | Out-Null
        Write-Host 'Deployed PG-3.3 application schema.' -ForegroundColor Green
    }

    # Run the existing PG-3.4 migration engine in both paths. On recovery it
    # validates the already-applied checksum and performs no schema changes.
    Push-Location $root
    try {
        & $migrationRunner -ProjectRoot $root -Database $Database -Port $Port
        if ($LASTEXITCODE -ne 0) { throw "PG-3.4 migration runner exited with code $LASTEXITCODE." }
    }
    finally { Pop-Location }
    Write-Host 'Applied and validated PG-3.4 migration baseline.' -ForegroundColor Green

    $appGrantsSql = @"
GRANT CONNECT ON DATABASE $Database TO xaciona_app;
GRANT USAGE ON SCHEMA xaciona TO xaciona_app;
REVOKE CREATE ON SCHEMA xaciona FROM xaciona_app;
GRANT SELECT ON TABLE
    xaciona.users,
    xaciona.join_requests,
    xaciona.sessions,
    xaciona.login_challenges,
    xaciona.user_settings,
    xaciona.privacy_exceptions
TO xaciona_app;
REVOKE ALL PRIVILEGES ON TABLE xaciona.xaciona_schema_migrations FROM xaciona_app;
REVOKE CREATE, TEMPORARY ON DATABASE $Database FROM xaciona_app;
"@
    Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName $Database `
        -Password $adminCredential.SecureString -Sql ($appGrantsSql + "`r`n") | Out-Null
    Write-Host 'Granted PG-4.1 read-only account-table inspection privileges to xaciona_app.' -ForegroundColor Green

    # Verify effective runtime privileges while connected as the real runtime
    # role in a server-enforced read-only transaction.
    $runtimeCheck = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User xaciona_app -DatabaseName $Database `
        -Password $appCredential.SecureString -Sql @'
BEGIN READ ONLY;
SET LOCAL search_path TO xaciona;
SELECT current_database() || '|' || current_user || '|' || current_setting('transaction_read_only') || '|' ||
       has_database_privilege(current_user, current_database(), 'CONNECT')::text || '|' ||
       has_schema_privilege(current_user, 'xaciona', 'USAGE')::text || '|' ||
       has_schema_privilege(current_user, 'xaciona', 'CREATE')::text || '|' ||
       has_database_privilege(current_user, current_database(), 'CREATE')::text || '|' ||
       has_database_privilege(current_user, current_database(), 'TEMP')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.users', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.join_requests', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.sessions', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.login_challenges', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.user_settings', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.privacy_exceptions', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.xaciona_schema_migrations', 'SELECT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.users', 'INSERT')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.users', 'UPDATE')::text || '|' ||
       has_table_privilege(current_user, 'xaciona.users', 'DELETE')::text;
ROLLBACK;
'@
    $runtimeLine = [string](@(([string]$runtimeCheck -split "`r?`n") | Where-Object { $_ -match '^xaciona_pg42_test\|' } | Select-Object -Last 1))
    if (-not $runtimeLine) { throw 'The xaciona_app read-only verification returned no identity row.' }
    $runtimeParts = $runtimeLine.Trim().Split('|')
    if ($runtimeParts.Count -ne 18 -or $runtimeParts[0] -ne $Database -or $runtimeParts[1] -ne 'xaciona_app' -or $runtimeParts[2] -ne 'on') {
        throw 'The xaciona_app identity or read-only transaction verification failed.'
    }
    $expectedBooleans = @('true','true','false','false','false','true','true','true','true','true','true','false','false','false','false')
    for ($i = 0; $i -lt $expectedBooleans.Count; $i++) {
        if ($runtimeParts[$i + 3].ToLowerInvariant() -ne $expectedBooleans[$i]) {
            throw "The xaciona_app permission profile failed at verification field $($i + 1)."
        }
    }

    $schemaState = Invoke-XacionaPsql -Psql $PsqlPath -Port $Port -User postgres -DatabaseName $Database `
        -Password $adminCredential.SecureString -Sql @'
SELECT pg_get_userbyid(datdba) || '|' || pg_encoding_to_char(encoding) || '|' ||
       (SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'xaciona') || '|' ||
       (SELECT count(*) FROM xaciona.users)::text || '|' ||
       (SELECT count(*) FROM xaciona.xaciona_schema_migrations)::text || '|' ||
       COALESCE((SELECT version || ':' || name FROM xaciona.xaciona_schema_migrations ORDER BY version DESC LIMIT 1), 'none')
FROM pg_database WHERE datname = current_database();
'@
    $schemaStateParts = ([string]$schemaState).Trim().Split('|')
    if ($schemaStateParts.Count -ne 6 -or $schemaStateParts[0] -ne 'xaciona_owner' -or
        $schemaStateParts[1] -ne 'UTF8' -or $schemaStateParts[2] -ne 'xaciona_owner' -or
        [int]$schemaStateParts[3] -ne 0 -or [int]$schemaStateParts[4] -ne 1 -or
        $schemaStateParts[5] -ne '0001:postgresql_pg33_application_schema_baseline') {
        throw 'The staging database/schema owner, encoding, empty users table, or PG-3.4 baseline verification failed.'
    }

    if (-not $SkipFinalPreflight) {
        Write-Host 'Running the read-only PG-4.1 preflight against the new staging database...' -ForegroundColor Cyan
        Push-Location $root
        try {
            & $preflightRunner -PostgreSQLDatabase $Database
        }
        finally { Pop-Location }
    }

    Write-Host ''
    Write-Host 'PG-4.2 STAGING DATABASE: PROVISIONING COMPLETE' -ForegroundColor Green
    Write-Host "Database: $Database"
    Write-Host 'Schema: PG-3.3 deployed and validated'
    Write-Host 'Migration baseline: 0001 applied'
    Write-Host 'Application permissions: restricted to SELECT on six PG-4.1 account tables'
    Write-Host 'Application rows imported: 0'
    if ($ResumeExisting) {
        Write-Host 'Provisioning mode: guarded recovery'
    }
    else {
        Write-Host 'Provisioning mode: fresh create'
    }
    Write-Host 'SQLite modified: no'
    Write-Host 'Production cutover authorized: no'
}
catch {
    if ($createdDatabase) {
        Write-Warning "The staging database '$Database' was created but a later provisioning step failed. It was NOT dropped. Inspect its schema/permissions before retrying."
    }
    throw
}
finally {
    foreach ($credential in @($adminCredential, $appCredential, $migratorCredential)) {
        if ($null -ne $credential) {
            $credential.PlainText = $null
            if ($credential.SecureString) { $credential.SecureString.Dispose() }
        }
    }
    if ($credentialModule) { Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue }
    Write-Host 'Credential references cleared.' -ForegroundColor DarkGray
}
