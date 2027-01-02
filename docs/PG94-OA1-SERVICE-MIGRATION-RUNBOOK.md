# PG-9.4 OA-1 – PostgreSQL service identity migration

**Status** Preparation only. Execution requires separate host-specific approval.

This runbook moves the existing PostgreSQL 18 cluster from
`postgresql-x64-18` (NetworkService) to `XacionaPostgreSQL18` under the local
account `xaciona_pgsvc18`. It follows option B in the
[OA-1 register](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md) and the path and identity
checks in [the service manager](../scripts/database/windows/ensure-postgresql-service.ps1).
The expected databases are `postgres`, `template0`, `template1`, `xaciona`,
`xaciona_pg39_test` and `xaciona_pg42_test`. Synthetic data still requires
protected backups and credential handling.

## Authorization and boundaries

An authorized Windows administrator must approve the exact host, service,
cluster, maintenance window, downtime, account, ACL changes and rollback
operator. Record the approval reference in protected operational evidence.
Quiesce application, backup, monitoring and scheduled consumers. Prevent
concurrent service and ACL changes during the window. An absence of Windows
service dependencies does not establish an absence of database clients.

These blocks are for that operator in 64-bit elevated PowerShell **after**
approval. No host operations were executed when preparing this document.
Do not run `start.bat`, the installer, the provisioning stack or
`ensure-postgresql-service.ps1` for this move. They can change configuration
and do not adopt the existing service. Do not run `initdb`, change database
roles or authentication rules, switch application backends, or delete services
or data.

Stop on any failed assertion. Never start two servers against the same data
directory. Keep the original service registered for rollback. Do not use
`pg_ctl -U/-P`, `sc.exe ... password=`, installer option files, password-bearing
connection strings or password environment variables. Do not enable transcripts
or debug tracing that could capture credentials. Follow organizational auditing
requirements. If policy cannot accommodate the in-memory service configuration
call, stop and use the approved secure credential-entry mechanism.

## 1. Establish the target

Use one session for these blocks. Confirm the paths against approved host
inventory. The defaults reflect the recorded OA-1 host. The evidence root must
already exist on approved encrypted, access-controlled storage outside the
cluster. Keep evidence outside Git.

```powershell
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
function Assert-Runbook([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
$Old = 'postgresql-x64-18'
$New = 'XacionaPostgreSQL18'
$Account = 'xaciona_pgsvc18'
$PgHome = 'C:\Program Files\PostgreSQL\18'
$Data = Join-Path $PgHome 'data'
$Bin = Join-Path $PgHome 'bin'
$Ctl = Join-Path $Bin 'pg_ctl.exe'
$Port = 5432
$EvidenceRoot = Read-Host 'Approved protected evidence root'
Assert-Runbook ([Environment]::Is64BitProcess) 'Use 64-bit PowerShell'
Assert-Runbook (Test-Path -LiteralPath $EvidenceRoot -PathType Container) 'Missing evidence root'
$EvidenceRoot = [IO.Path]::GetFullPath($EvidenceRoot).TrimEnd('\')
Assert-Runbook ($EvidenceRoot -ine $Data -and -not $EvidenceRoot.StartsWith($Data + '\', [StringComparison]::OrdinalIgnoreCase)) 'Evidence must be outside the cluster'
Assert-Runbook ((Get-Content -LiteralPath (Join-Path $Data 'PG_VERSION') -Raw).Trim() -eq '18') 'Wrong cluster major version'
foreach ($file in @('pg_ctl.exe','postgres.exe','psql.exe','pg_basebackup.exe','pg_verifybackup.exe','pg_waldump.exe','pg_isready.exe')) {
    Assert-Runbook (Test-Path -LiteralPath (Join-Path $Bin $file) -PathType Leaf) "Missing $file"
}
foreach ($path in @($PgHome, $Bin, $Data, $Ctl)) {
    $item = Get-Item -LiteralPath $path -Force
    Assert-Runbook (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -eq 0) 'Unexpected reparse point'
}
$oldInfo = Get-CimInstance Win32_Service -Filter "Name='$Old'"
Assert-Runbook ($null -ne $oldInfo) 'Original service missing'
Assert-Runbook ($oldInfo.State -eq 'Running' -and $oldInfo.StartName -eq 'NT AUTHORITY\NetworkService') 'Unexpected original state or identity'
Assert-Runbook ($oldInfo.StartMode -in @('Auto','Manual')) 'Unexpected original startup mode'
Assert-Runbook ($null -eq (Get-CimInstance Win32_Service -Filter "Name='$New'")) 'New service already exists'
# Accept only the standard service command. Review any different command separately.
$expected = '^(?i:"' + [regex]::Escape($Ctl) + '"|' + [regex]::Escape($Ctl) +
    ')\s+runservice\s+-N\s+(?:"' + [regex]::Escape($Old) + '"|' +
    [regex]::Escape($Old) + ')\s+-D\s+"' + [regex]::Escape($Data) + '"(?:\s+-w)?\s*$'
Assert-Runbook ([regex]::IsMatch([string]$oldInfo.PathName, $expected)) 'Nonstandard service command; review before proceeding'
$oldService = Get-Service -Name $Old
Assert-Runbook (@($oldService.DependentServices).Count -eq 0) 'Dependent services require a separate plan'
Assert-Runbook (@(Get-ChildItem -LiteralPath $Data -Force -Recurse -Attributes ReparsePoint).Count -eq 0) 'Cluster contains links or junctions'
& $Ctl status -D $Data *> $null
Assert-Runbook ($LASTEXITCODE -eq 0) 'Cluster status does not match the running service'
& (Join-Path $Bin 'pg_isready.exe') -h 127.0.0.1 -p $Port -t 5 -q
Assert-Runbook ($LASTEXITCODE -eq 0) 'Expected listener is not ready'
```

```powershell
function Test-ProcessDescendsFrom([uint32]$ProcessId, [uint32]$AncestorId) {
    for ($i = 0; $i -lt 16 -and $ProcessId -ne 0; $i++) {
        if ($ProcessId -eq $AncestorId) { return $true }
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId"
        if ($null -eq $p) { return $false }
        $ProcessId = [uint32]$p.ParentProcessId
    }
    return $false
}
function Assert-ClusterListener([uint32]$ServicePid) {
    $postmaster = [uint32](Get-Content -LiteralPath (Join-Path $Data 'postmaster.pid') -TotalCount 1)
    Assert-Runbook (Test-ProcessDescendsFrom $postmaster $ServicePid) 'Postmaster is outside the service tree'
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop)
    Assert-Runbook ($listeners.Count -gt 0) 'No listener found'
    foreach ($listener in $listeners) {
        Assert-Runbook ($listener.LocalAddress -in @('127.0.0.1','::1')) 'Unexpected non-loopback listener'
        Assert-Runbook (Test-ProcessDescendsFrom $listener.OwningProcess $postmaster) 'Unexpected listener process'
    }
}
Assert-ClusterListener $oldInfo.ProcessId
```

Stop for unexpected listeners, custom recovery commands, external
tablespaces, external configuration or shared directories. Securely review
`postgresql.conf`, included files, TLS key paths and archive settings without
copying secrets into evidence. Confirm the intended account can read the
binaries and required external files and write the configured log destinations.
Do not grant broad access to Program Files or other clusters.

## 2. Verify database identity and take a full backup

Use an authorized database administrator and a replication-capable backup role.
Do not grant privileges or alter `pg_hba.conf` to make this work. Use the
certificate-matching hostname and approved public CA. Commands prompt for
passwords without echoing them. Stop if TLS or replication access fails.

```powershell
foreach ($name in @('PGPASSWORD','PGSERVICE','PGSERVICEFILE','PGOPTIONS')) {
    Assert-Runbook ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable($name, 'Process'))) "Remove unexpected $name from this session"
}
$TlsHost = Read-Host 'Certificate-matching PostgreSQL hostname'
$Ca = Read-Host 'Approved public CA certificate path'
$DbRole = Read-Host 'Authorized database verification role'
$BackupRole = Read-Host 'Authorized replication backup role'
Assert-Runbook ($TlsHost -match '^[A-Za-z0-9.-]+$') 'Invalid TLS hostname'
Assert-Runbook ($DbRole -match '^[A-Za-z_][A-Za-z0-9_]*$' -and $BackupRole -match '^[A-Za-z_][A-Za-z0-9_]*$') 'Invalid role name'
Assert-Runbook (Test-Path -LiteralPath $Ca -PathType Leaf) 'CA certificate missing'
$env:PGSSLMODE = 'verify-full'
$env:PGSSLROOTCERT = $Ca
$env:PGGSSENCMODE = 'disable'
$Psql = Join-Path $Bin 'psql.exe'
function Invoke-ClusterRead([string]$Sql) {
    $result = @(& $Psql -X -W -h $TlsHost -p $Port -U $DbRole -d postgres -A -t -v ON_ERROR_STOP=1 -c $Sql)
    if ($LASTEXITCODE -ne 0) { throw 'Verified PostgreSQL query failed' }
    return $result
}
$beforeId = @(Invoke-ClusterRead 'SELECT system_identifier FROM pg_control_system()')[0]
$actualDbs = @(Invoke-ClusterRead 'SELECT datname FROM pg_database ORDER BY datname')
$expectedDbs = @('postgres','template0','template1','xaciona','xaciona_pg39_test','xaciona_pg42_test')
Assert-Runbook (@(Compare-Object $expectedDbs $actualDbs).Count -eq 0) 'Unexpected database inventory'
$actualData = @(Invoke-ClusterRead "SELECT current_setting('data_directory')")[0]
Assert-Runbook ([IO.Path]::GetFullPath($actualData).TrimEnd('\') -ieq $Data.TrimEnd('\')) 'Connected to a different data directory'
$external = @(Invoke-ClusterRead "SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global')")[0]
Assert-Runbook ($external -eq '0') 'External tablespaces need a separate backup plan'
Assert-Runbook (@(Invoke-ClusterRead 'SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()')[0] -eq 't') 'TLS not in use'
```

Confirm the cluster and configuration contain no plaintext passwords before
copying them. Physical backups contain sensitive data and password verifiers,
and may contain private TLS keys. Use protected encrypted storage and approved
retention. If plaintext credentials exist in cluster configuration, stop for an
approved secret-safe backup procedure. Verify the paired application files,
security keys and protected configuration recovery set described in
[PG-9.3](PG-9.3-DISASTER-RECOVERY.md) separately.

```powershell
$Stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [guid]::NewGuid().ToString('N')
$Evidence = Join-Path $EvidenceRoot $Stamp
Assert-Runbook (-not (Test-Path -LiteralPath $Evidence)) 'Evidence path already exists'
New-Item -ItemType Directory -Path $Evidence | Out-Null
$Backup = Join-Path $Evidence 'cluster-backup'
$backupArgs = @('-h', $TlsHost, '-p', "$Port", '-U', $BackupRole, '-W',
    '-D', $Backup, '-F', 'p', '-X', 'stream', '--checkpoint=fast', '--manifest-checksums=SHA256')
& (Join-Path $Bin 'pg_basebackup.exe') @backupArgs
Assert-Runbook ($LASTEXITCODE -eq 0) 'Base backup failed; preserve evidence and stop'
& (Join-Path $Bin 'pg_verifybackup.exe') $Backup
Assert-Runbook ($LASTEXITCODE -eq 0) 'Backup verification failed'
```

Record verification and the system identifier in protected evidence. A
manifest check does not prove recovery. Before the maintenance window, restore
a copy to an isolated disposable host or directory with an independent port
and verified isolation. Verify database inventory and application recovery using
the PG-9.3 procedure. Never start the backup against the live data directory.
Stop if this recovery rehearsal is unavailable.

## 3. Save service settings and ACLs

Record only allowlisted nonsecret settings. Windows SCM retains the service
password and it is never exported. Review original recovery actions and
dependencies in the Services console. Stop if a custom recovery action could
start a second server or contains secrets.

```powershell
$deps = @($oldService.ServicesDependedOn | ForEach-Object { $_.Name })
$reg = "HKLM:\SYSTEM\CurrentControlSet\Services\$Old"
$delay = Get-ItemPropertyValue -LiteralPath $reg -Name DelayedAutoStart -ErrorAction SilentlyContinue
$sddlOutput = @(& sc.exe sdshow $Old)
Assert-Runbook ($LASTEXITCODE -eq 0) 'Cannot read original service security descriptor'
$sddl = @($sddlOutput | Where-Object { $_ -match '^(D:|O:|G:)' })
Assert-Runbook ($sddl.Count -eq 1) 'Unexpected service security descriptor'
$settings = [ordered]@{
    Name = $Old; StartName = [string]$oldInfo.StartName
    StartMode = [string]$oldInfo.StartMode; DelayedAutoStart = [bool]$delay
    PathName = [string]$oldInfo.PathName; Dependencies = $deps
    ServiceSddl = $sddl[0]; DataDirectory = $Data
    DataOwner = (Get-Acl -LiteralPath $Data).Owner
    SystemIdentifier = [string]$beforeId
}
$settings | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $Evidence 'service-settings.json') -Encoding UTF8
$AclFile = Join-Path $Evidence 'cluster-dacl.txt'
Push-Location (Split-Path -Parent $Data)
try {
    & icacls.exe (Split-Path -Leaf $Data) /save $AclFile /t /q *> $null
    Assert-Runbook ($LASTEXITCODE -eq 0) 'DACL export failed'
} finally { Pop-Location }
Assert-Runbook ((Get-Item -LiteralPath $AclFile).Length -gt 0) 'Empty DACL export'
$checks = @{}
foreach ($relative in @('service-settings.json','cluster-dacl.txt','cluster-backup\backup_manifest')) {
    $checks[$relative] = (Get-FileHash -LiteralPath (Join-Path $Evidence $relative) -Algorithm SHA256).Hash
}
$checks | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Evidence 'checksums.json') -Encoding UTF8
```

`icacls /save` saves DACLs, not ownership or SACLs. Ownership is left
unchanged. Stop for a separately approved procedure if owner or audit policy
changes are needed. Preserve these files with the verified backup and record
checksums in the evidence register.

## 4. Prepare the dedicated identity

The account must be local, non-administrative, enabled and dedicated to this
service. Verify ownership if it exists. If absent, creation requires explicit
approval. Run the optional creation block only after confirming it is absent.

```powershell
Get-LocalUser -Name $Account -ErrorAction SilentlyContinue | Select-Object Name, Enabled, SID
# Only when approved and confirmed absent:
Assert-Runbook ($null -eq (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue)) 'Account already exists'
$localPassword = Read-Host 'New dedicated account password' -AsSecureString
try {
    New-LocalUser -Name $Account -Password $localPassword -Description 'XACIONA PostgreSQL service' | Out-Null
} finally {
    $localPassword.Dispose()
    Remove-Variable localPassword -ErrorAction SilentlyContinue
}
```

Through approved local security policy or domain policy, grant **Log on as a
service** to the exact local account and verify **Deny log on as a service**
does not apply. Verify effective policy and group membership with the Windows
security administrator. Do not add the account to Administrators. Stop if
policy cannot be verified or would be overwritten by domain policy.

## 5. Apply the narrow data DACL

After verifying the saved DACL and approval, grant only the dedicated account
modify access to the cluster. Keep NetworkService access intact during the
rollback window. Review effective access and deny entries first. The recursive
operation includes protected child DACLs.

```powershell
$Principal = "$env:COMPUTERNAME\$Account"
$localUser = Get-LocalUser -Name $Account
Assert-Runbook $localUser.Enabled 'Local account is disabled'
$accountSid = $localUser.SID.Value
Assert-Runbook (-not [string]::IsNullOrWhiteSpace($accountSid)) 'Local account missing'
$admins = @(Get-LocalGroup -SID 'S-1-5-32-544' | Get-LocalGroupMember)
Assert-Runbook (@($admins | Where-Object { $_.SID.Value -eq $accountSid }).Count -eq 0) 'Account is an administrator'
$grant = $Principal + ':(OI)(CI)M'
& icacls.exe $Data /grant $grant /t /q *> $null
Assert-Runbook ($LASTEXITCODE -eq 0) 'ACL grant failed; use rollback'
& icacls.exe $Data /verify /t /q *> $null
Assert-Runbook ($LASTEXITCODE -eq 0) 'ACL verification failed'
$rules = (Get-Acl -LiteralPath $Data).Access
Assert-Runbook (@($rules | Where-Object {
    $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -eq $accountSid -and
    $_.AccessControlType -eq 'Allow' -and
    ($_.FileSystemRights -band [Security.AccessControl.FileSystemRights]::Modify) -eq [Security.AccessControl.FileSystemRights]::Modify
}).Count -gt 0) 'Expected root DACL grant missing'
```

Verify effective access to required files, external TLS keys and log
destinations under the intended identity using the approved Windows access
review. A root ACE alone does not prove effective access. Do not broaden private
key ACLs automatically. If a partial grant fails, preserve the maintenance freeze.
Before using section 9, stop the original service and verify the cluster is
stopped under the approved window. Otherwise pause for operator review.

## 6. Stop the original service

```powershell
function Assert-ClusterStopped {
    & $Ctl status -D $Data *> $null
    $code = $LASTEXITCODE
    Assert-Runbook ($code -eq 3) 'Cluster is running or status could not be established'
}
Stop-Service -Name $Old -ErrorAction Stop
(Get-Service -Name $Old).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(90))
Assert-ClusterStopped
Set-Service -Name $Old -StartupType Disabled
Assert-Runbook ((Get-Service -Name $Old).StartType -eq 'Disabled') 'Original service not disabled'
```

If stop or status verification fails, investigate without starting anything
else. Do not remove `postmaster.pid` or force-kill PostgreSQL. Verify the
listener is gone and the original service remains stopped before continuing.

## 7. Register the new service and configure its identity

Create the new service disabled. The initial default SCM identity is never
started. Configure the approved local identity through the Windows service API
using an interactive credential prompt. The password is passed in process
memory and stored by SCM as required for a local service account. Do not
print the credential, method arguments or exception details.

```powershell
Assert-ClusterStopped
Assert-Runbook ($null -eq (Get-CimInstance Win32_Service -Filter "Name='$New'")) 'New service exists'
$image = '"{0}" runservice -N "{1}" -D "{2}" -w' -f $Ctl, $New, $Data
$serviceArgs = @{ Name = $New; BinaryPathName = $image; StartupType = 'Disabled'; DisplayName = $New }
if ($deps.Count -gt 0) { $serviceArgs.DependsOn = $deps }
New-Service @serviceArgs | Out-Null
Assert-Runbook ((Get-Service -Name $New).StartType -eq 'Disabled') 'New service must remain disabled'
$cred = Get-Credential -UserName $Principal -Message 'Dedicated PostgreSQL Windows service account'
Assert-Runbook ($null -ne $cred -and $cred.UserName -ieq $Principal) 'Unexpected service account'
$plain = $null
try {
    $plain = $cred.GetNetworkCredential().Password
    $change = Invoke-CimMethod -MethodName Change -Query "SELECT * FROM Win32_Service WHERE Name='$New'" -Arguments @{ StartName = $Principal; StartPassword = $plain } -ErrorAction Stop
    Assert-Runbook ($change.ReturnValue -eq 0) 'SCM rejected the service identity'
} catch {
    throw 'Service identity configuration failed. Keep the new service disabled and use rollback.'
} finally {
    $plain = $null
    if ($null -ne $cred) { $cred.Password.Dispose() }
    Remove-Variable cred,plain,change -ErrorAction SilentlyContinue
}
$newInfo = Get-CimInstance Win32_Service -Filter "Name='$New'"
function Resolve-ServiceAccountSid([string]$Name) {
    if ($Name.StartsWith('.\')) { $Name = $env:COMPUTERNAME + $Name.Substring(1) }
    return ([Security.Principal.NTAccount]::new($Name)).Translate([Security.Principal.SecurityIdentifier]).Value
}
Assert-Runbook ((Resolve-ServiceAccountSid $newInfo.StartName) -eq $accountSid -and $newInfo.State -eq 'Stopped') 'New identity or state mismatch'
```

If the prompt is cancelled or SCM rejects the identity, leave the new service
disabled and follow rollback.

## 8. Start and verify

```powershell
Assert-Runbook ((Get-Service -Name $Old).Status -eq 'Stopped') 'Original service still running'
Assert-Runbook ((Get-Service -Name $Old).StartType -eq 'Disabled') 'Original service not disabled'
Assert-ClusterStopped
Set-Service -Name $New -StartupType Manual
Start-Service -Name $New
(Get-Service -Name $New).WaitForStatus('Running', [TimeSpan]::FromSeconds(90))
& (Join-Path $Bin 'pg_isready.exe') -h 127.0.0.1 -p $Port -t 5 -q
Assert-Runbook ($LASTEXITCODE -eq 0) 'New listener not ready'
$afterId = @(Invoke-ClusterRead 'SELECT system_identifier FROM pg_control_system()')[0]
Assert-Runbook ($afterId -eq $beforeId) 'Cluster identity changed'
$afterDbs = @(Invoke-ClusterRead 'SELECT datname FROM pg_database ORDER BY datname')
Assert-Runbook (@(Compare-Object $expectedDbs $afterDbs).Count -eq 0) 'Database inventory changed'
Assert-Runbook (@(Invoke-ClusterRead 'SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()')[0] -eq 't') 'TLS verification failed'
$newInfo = Get-CimInstance Win32_Service -Filter "Name='$New'"
Assert-Runbook ((Resolve-ServiceAccountSid $newInfo.StartName) -eq $accountSid -and $newInfo.State -eq 'Running') 'Service identity mismatch'
Assert-ClusterListener $newInfo.ProcessId
Assert-Runbook ((Get-Service -Name $Old).StartType -eq 'Disabled') 'Old service could start'
```

Verify application health, least-privileged application and migration connections,
audit continuity, backup access and actual process identity. Review PostgreSQL
logs securely for errors. Use the [OA-1 read-only follow-up](PG94-OA1-FOLLOWUP-RUNBOOK.md)
for fresh service and ACL evidence. Record results and approval reference.
After these checks pass, enable automatic startup.

```powershell
Set-Service -Name $New -StartupType Automatic
Assert-Runbook ((Get-Service -Name $New).StartType -eq 'Automatic') 'New startup mode not saved'
```

Keep the old service disabled and registered throughout the rollback window.
Removing old NetworkService grants or the old service requires separate approval.

## 9. Rollback

Use this if startup, identity, TLS, health or recovery checks fail. Quiesce
consumers again. Never restore a backup over a live cluster. Normal rollback
starts the original service against the same cluster. If the cluster is damaged,
stop and invoke separately approved recovery using an isolated restore target.

This pure helper maps the saved startup mode without accessing the host.

```powershell
function Get-OriginalStartArgument([string]$Mode, [bool]$Delayed) {
    if ($Mode -eq 'Auto' -and $Delayed) { return 'delayed-auto' }
    if ($Mode -eq 'Auto') { return 'auto' }
    if ($Mode -eq 'Manual') { return 'demand' }
    throw 'Unexpected original startup mode'
}
```

If the original session was lost, re-establish the variables and helper functions
from the pre-checks without repeating write steps. Revalidate the host and paths.
The original service must retain its saved identity, image path and security
descriptor.

```powershell
$checks = Get-Content -LiteralPath (Join-Path $Evidence 'checksums.json') -Raw | ConvertFrom-Json
foreach ($relative in @('service-settings.json','cluster-dacl.txt','cluster-backup\backup_manifest')) {
    $hash = (Get-FileHash -LiteralPath (Join-Path $Evidence $relative) -Algorithm SHA256).Hash
    Assert-Runbook ($hash -eq $checks.$relative) 'Rollback evidence checksum mismatch'
}
$saved = Get-Content -LiteralPath (Join-Path $Evidence 'service-settings.json') -Raw | ConvertFrom-Json
Assert-Runbook ($saved.Name -eq $Old -and $saved.DataDirectory -ieq $Data) 'Wrong rollback evidence'
$startArg = Get-OriginalStartArgument $saved.StartMode $saved.DelayedAutoStart
$checkOld = Get-CimInstance Win32_Service -Filter "Name='$Old'"
Assert-Runbook ($checkOld.StartName -eq $saved.StartName -and $checkOld.PathName -eq $saved.PathName) 'Original service settings changed'
$currentSddl = @(& sc.exe sdshow $Old | Where-Object { $_ -match '^(D:|O:|G:)' })
Assert-Runbook ($LASTEXITCODE -eq 0 -and $currentSddl.Count -eq 1 -and $currentSddl[0] -eq $saved.ServiceSddl) 'Original service security changed'
$newService = Get-Service -Name $New -ErrorAction SilentlyContinue
if ($null -ne $newService) {
    Set-Service -Name $New -StartupType Disabled
    if ($newService.Status -ne 'Stopped') {
        Stop-Service -Name $New
        (Get-Service -Name $New).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(90))
    }
}
Assert-ClusterStopped
```

If the new grant must be reversed, and the maintenance freeze still holds,
restore the saved DACL before starting the old service. This replaces DACLs
throughout the saved tree. Stop for any intervening ACL changes or new files
requiring review. PostgreSQL may have created new WAL or other files. Verify
the original identity can access those files before starting it. Never apply
the file to a different directory.

```powershell
$AclFile = Join-Path $Evidence 'cluster-dacl.txt'
Push-Location (Split-Path -Parent $Data)
try {
    & icacls.exe . /restore $AclFile /q *> $null
    Assert-Runbook ($LASTEXITCODE -eq 0) 'DACL restore failed; do not start'
} finally { Pop-Location }
Assert-ClusterStopped
& sc.exe config $Old start= $startArg *> $null
Assert-Runbook ($LASTEXITCODE -eq 0) 'Original startup mode could not be restored'
Start-Service -Name $Old
(Get-Service -Name $Old).WaitForStatus('Running', [TimeSpan]::FromSeconds(90))
& (Join-Path $Bin 'pg_isready.exe') -h 127.0.0.1 -p $Port -t 5 -q
Assert-Runbook ($LASTEXITCODE -eq 0) 'Rollback listener not ready'
Assert-Runbook (@(Invoke-ClusterRead 'SELECT system_identifier FROM pg_control_system()')[0] -eq $saved.SystemIdentifier) 'Rollback cluster identity mismatch'
Assert-ClusterListener (Get-CimInstance Win32_Service -Filter "Name='$Old'").ProcessId
```

Verify original identity, database inventory, TLS, application health and backup
access again. Keep the new service disabled. Account or service removal requires
separate approval. If the original service cannot start, preserve logs, keep
both services from repeatedly starting, and escalate. Do not switch back and
forth or restore over the source.

## Verification limits

This runbook was prepared through source inspection and non-executing
PowerShell syntax checks. The startup-mode mapping was checked with synthetic
inputs. Service creation, credential entry, ACL changes, effective access,
backup/restore and real rollback remain untested on the target host. No
operational acceptance or authorization is implied. Retain protected evidence
and the verified backup through the approved retention and rollback period.

## References

- [PostgreSQL 18 pg_ctl](https://www.postgresql.org/docs/18/app-pg-ctl.html)
- [PostgreSQL 18 pg_basebackup](https://www.postgresql.org/docs/18/app-pgbasebackup.html)
- [PostgreSQL 18 pg_verifybackup](https://www.postgresql.org/docs/18/app-pgverifybackup.html)
- [Windows service account configuration](https://learn.microsoft.com/en-us/windows/win32/services/service-user-accounts)
