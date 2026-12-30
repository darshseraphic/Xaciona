[CmdletBinding()]
param(
    [string]$RepositoryRoot = 'C:\Users\Darshvici\StudioProjects\Xaciona',
    [string]$ExpectedPostgreSQLServiceName = 'XacionaPostgreSQL18',
    [string]$ExpectedPostgreSQLServiceAccount = 'xaciona_pgsvc18',
    [string]$ExpectedPostgreSQLDataDirectory = (Join-Path $env:ProgramData 'XACIONA\PostgreSQL\18\data'),
    [string]$OutputDirectory = (Join-Path $env:LOCALAPPDATA 'XACIONA\PG94-Reports\OA1')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Convert-AccountToSid {
    param([AllowNull()][string]$Identity)
    if ([string]::IsNullOrWhiteSpace($Identity)) { return $null }
    switch -Regex ($Identity.Trim()) {
        '(?i)^NT AUTHORITY\\NETWORK SERVICE$' { return 'S-1-5-20' }
        '(?i)^NT AUTHORITY\\LOCAL SERVICE$' { return 'S-1-5-19' }
        '(?i)^NT AUTHORITY\\SYSTEM$' { return 'S-1-5-18' }
        '(?i)^BUILTIN\\Administrators$' { return 'S-1-5-32-544' }
    }
    try {
        return ([System.Security.Principal.NTAccount]::new($Identity)).Translate(
            [System.Security.Principal.SecurityIdentifier]
        ).Value
    }
    catch { return $null }
}

function Get-DirectoryAclEvidence {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$Purpose
    )
    $full = [System.IO.Path]::GetFullPath($Path)
    if (-not (Test-Path -LiteralPath $full)) {
        return [pscustomobject]@{
            Path = $full; Purpose = $Purpose; Exists = $false; Status = 'MISSING'
            Owner = $null; DaclProtected = $null; AccessRules = @(); Error = $null
        }
    }
    try {
        $item = Get-Item -LiteralPath $full -Force
        $acl = Get-Acl -LiteralPath $full -ErrorAction Stop
        $rules = @(
            foreach ($rule in $acl.Access) {
                $identity = [string]$rule.IdentityReference.Value
                [pscustomobject]@{
                    Identity = $identity
                    Sid = Convert-AccountToSid -Identity $identity
                    AccessType = [string]$rule.AccessControlType
                    Rights = [string]$rule.FileSystemRights
                    IsInherited = [bool]$rule.IsInherited
                    InheritanceFlags = [string]$rule.InheritanceFlags
                    PropagationFlags = [string]$rule.PropagationFlags
                }
            }
        )
        return [pscustomobject]@{
            Path = $full; Purpose = $Purpose; Exists = $true
            IsDirectory = [bool]$item.PSIsContainer
            IsReparsePoint = (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
            Owner = [string]$acl.Owner
            DaclProtected = [bool]$acl.AreAccessRulesProtected
            Status = 'COLLECTED'; AccessRules = $rules; Error = $null
        }
    }
    catch {
        return [pscustomobject]@{
            Path = $full; Purpose = $Purpose; Exists = $true; Status = 'ERROR'
            Owner = $null; DaclProtected = $null; AccessRules = @(); Error = $_.Exception.Message
        }
    }
}

function Get-PostgreSQLDataDirectory {
    param([AllowNull()][string]$ServicePath)
    if ([string]::IsNullOrWhiteSpace($ServicePath)) { return $null }
    $m = [regex]::Match($ServicePath, '(?i)(?:^|\s)-D\s+(?:"(?<quoted>[^"]+)"|(?<plain>[^\s]+))')
    if (-not $m.Success) { return $null }
    $value = if ($m.Groups['quoted'].Success) { $m.Groups['quoted'].Value } else { $m.Groups['plain'].Value }
    try { return [System.IO.Path]::GetFullPath($value) } catch { return $null }
}

function Get-LocalGroupEvidence {
    param([Parameter(Mandatory)][string]$GroupName)
    try {
        if (-not (Get-Command Get-LocalGroupMember -ErrorAction SilentlyContinue)) {
            return [pscustomobject]@{ Group = $GroupName; Status = 'BLOCKED'; Members = @(); Detail = 'Get-LocalGroupMember is unavailable in this PowerShell session.' }
        }
        $members = @(Get-LocalGroupMember -Group $GroupName -ErrorAction Stop | ForEach-Object {
            [pscustomobject]@{
                Name = [string]$_.Name
                ObjectClass = [string]$_.ObjectClass
                PrincipalSource = [string]$_.PrincipalSource
                Sid = if ($_.SID) { [string]$_.SID.Value } else { $null }
            }
        })
        return [pscustomobject]@{ Group = $GroupName; Status = 'PASS'; Members = $members; Detail = 'Local group membership enumerated.' }
    }
    catch {
        return [pscustomobject]@{ Group = $GroupName; Status = 'BLOCKED'; Members = @(); Detail = $_.Exception.Message }
    }
}

if ($env:OS -ne 'Windows_NT') { throw 'This OA-1 follow-up collector requires Windows.' }
if (-not (Test-Path -LiteralPath $RepositoryRoot -PathType Container)) {
    throw "Repository root does not exist: $RepositoryRoot"
}
$RepositoryRoot = [System.IO.Path]::GetFullPath($RepositoryRoot)

# Read service inventory only. No service-control cmdlets are invoked.
$pgServices = @(
    Get-CimInstance -ClassName Win32_Service -ErrorAction Stop |
        Where-Object { ($_.Name + ' ' + $_.DisplayName + ' ' + $_.PathName) -match '(?i)postgres' } |
        ForEach-Object {
            $dataPath = Get-PostgreSQLDataDirectory -ServicePath ([string]$_.PathName)
            [pscustomobject]@{
                Name = [string]$_.Name
                DisplayName = [string]$_.DisplayName
                State = [string]$_.State
                StartMode = [string]$_.StartMode
                StartName = [string]$_.StartName
                StartAccountSid = Convert-AccountToSid -Identity ([string]$_.StartName)
                ProcessId = [uint32]$_.ProcessId
                PathName = [string]$_.PathName
                DataDirectory = $dataPath
            }
        }
)
$expectedService = @($pgServices | Where-Object { $_.Name -ieq $ExpectedPostgreSQLServiceName })
$serviceFinding = if ($expectedService.Count -eq 1) {
    [pscustomobject]@{ Status = 'FOUND'; Detail = 'The expected XACIONA service name is present.' }
} elseif ($expectedService.Count -gt 1) {
    [pscustomobject]@{ Status = 'AMBIGUOUS'; Detail = 'More than one matching service record was returned.' }
} else {
    [pscustomobject]@{ Status = 'NOT_FOUND'; Detail = 'Expected XACIONA service name is absent; discovered PostgreSQL services are listed separately.' }
}

# Resolve the data directory from the actual service -D argument, not a documented default.
$actualPgPaths = @($pgServices | Where-Object { -not [string]::IsNullOrWhiteSpace($_.DataDirectory) } |
    Select-Object -ExpandProperty DataDirectory -Unique)
$pgAcl = @(
    foreach ($path in $actualPgPaths) {
        Get-DirectoryAclEvidence -Path $path -Purpose 'Actual PostgreSQL data directory parsed from installed service command line'
    }
)

# app.database.config reads the process environment, in this precedence order.
$processEnv = [ordered]@{
    XACIONACHAT_DATA = [string]$env:XACIONACHAT_DATA
    XACIONA_DATA = [string]$env:XACIONA_DATA
    OFFICECHAT_DATA = [string]$env:OFFICECHAT_DATA
}
$selectedAppData = if (-not [string]::IsNullOrWhiteSpace($processEnv.XACIONACHAT_DATA)) {
    [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($processEnv.XACIONACHAT_DATA))
} elseif (-not [string]::IsNullOrWhiteSpace($processEnv.XACIONA_DATA)) {
    [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($processEnv.XACIONA_DATA))
} elseif (-not [string]::IsNullOrWhiteSpace($processEnv.OFFICECHAT_DATA)) {
    [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($processEnv.OFFICECHAT_DATA))
} else {
    Join-Path $RepositoryRoot 'data'
}
$appPaths = @(
    [pscustomobject]@{ Path = $selectedAppData; Purpose = 'Resolved application data directory using app config precedence' }
    [pscustomobject]@{ Path = (Join-Path $selectedAppData 'files'); Purpose = 'Application durable file storage' }
    [pscustomobject]@{ Path = (Join-Path $selectedAppData 'uploads_tmp'); Purpose = 'Application temporary upload storage' }
)
$appAcl = @(
    foreach ($entry in $appPaths) {
        Get-DirectoryAclEvidence -Path $entry.Path -Purpose $entry.Purpose
    }
)

# Inspect membership for groups that receive access to the app directories.
$localGroupNames = @()
try {
    if (Get-Command Get-LocalGroup -ErrorAction SilentlyContinue) {
        $localGroupNames = @(Get-LocalGroup -ErrorAction Stop | Select-Object -ExpandProperty Name)
    }
}
catch { $localGroupNames = @() }
$groupNames = @(
    $appAcl | ForEach-Object { $_.AccessRules } |
        Where-Object { $_.Identity -match '^[^\\]+\\[^\\]+$' } |
        ForEach-Object { ($_.Identity -split '\\')[-1] } |
        Where-Object { $localGroupNames -contains $_ } |
        Sort-Object -Unique
)
$groupEvidence = @(
    foreach ($name in $groupNames) {
        Get-LocalGroupEvidence -GroupName $name
    }
)

# Compare the actual service logon account with the documented XACIONA account.
$accountComparisons = @(
    foreach ($service in $pgServices) {
        [pscustomobject]@{
            Service = $service.Name
            ActualStartName = $service.StartName
            ActualSid = $service.StartAccountSid
            ExpectedServiceAccount = $ExpectedPostgreSQLServiceAccount
            MatchesExpectedAccount = ($service.StartName -ieq $ExpectedPostgreSQLServiceAccount -or
                $service.StartName -ieq (".\" + $ExpectedPostgreSQLServiceAccount) -or
                $service.StartName -ieq ("$env:COMPUTERNAME\" + $ExpectedPostgreSQLServiceAccount))
        }
    }
)

$report = [ordered]@{
    SchemaVersion = 1
    Workstream = 'PG-9.4-OA-1-FollowUp'
    GeneratedUtc = [DateTime]::UtcNow.ToString('o')
    Host = [ordered]@{
        MachineName = $env:COMPUTERNAME
        UserName = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        UserSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        IsElevatedAdministrator = ([System.Security.Principal.WindowsPrincipal]::new([System.Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    Expected = [ordered]@{
        PostgreSQLServiceName = $ExpectedPostgreSQLServiceName
        PostgreSQLServiceAccount = $ExpectedPostgreSQLServiceAccount
        PostgreSQLDataDirectory = [System.IO.Path]::GetFullPath($ExpectedPostgreSQLDataDirectory)
    }
    ExpectedServiceFinding = $serviceFinding
    PostgreSQLServices = $pgServices
    ServiceAccountComparisons = $accountComparisons
    ActualPostgreSQLDataDirectoryAcl = $pgAcl
    ApplicationDataResolution = [ordered]@{
        RepositoryRoot = $RepositoryRoot
        ProcessEnvironment = $processEnv
        SelectedDataDirectory = $selectedAppData
        ResolutionRule = 'XACIONACHAT_DATA, then XACIONA_DATA, then OFFICECHAT_DATA, otherwise RepositoryRoot\data'
    }
    ApplicationDataAcl = $appAcl
    AppAclGroupMembership = $groupEvidence
    Safety = [ordered]@{
        ReadOnlyInspection = $true
        ServicesChanged = $false
        AclsChanged = $false
        CredentialsAccessed = $false
        DatabasesAccessed = $false
        ApplicationBackendChanged = $false
        Notes = @(
            'Only timestamped JSON and Markdown evidence files in the output directory are written.'
            'The actual PostgreSQL data directory is derived from the installed Windows service -D argument.'
            'Group membership is enumerated for non-built-in named groups found in application directory ACLs.'
            'This is an ACL and group-membership inventory, not a complete Windows effective-access calculation.'
        )
    }
}

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$stamp = [DateTime]::Now.ToString('yyyyMMdd-HHmmss-fff')
$jsonPath = Join-Path $OutputDirectory "PG94-OA1-FollowUp-$stamp.json"
$mdPath = Join-Path $OutputDirectory "PG94-OA1-FollowUp-$stamp.md"
$report | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $jsonPath -Encoding UTF8

$md = New-Object System.Collections.Generic.List[string]
$md.Add('# PG-9.4 OA-1 Follow-up — Service and Effective ACL Inventory')
$md.Add('')
$md.Add("- Generated UTC: ``$($report.GeneratedUtc)``")
$md.Add("- Host: ``$env:COMPUTERNAME``")
$md.Add("- Invoking identity: ``$($report.Host.UserName)``")
$md.Add("- Expected service: ``$ExpectedPostgreSQLServiceName`` — ``$($serviceFinding.Status)``")
$md.Add('')
$md.Add('## PostgreSQL services discovered')
$md.Add('')
$md.Add('| Service | State | Start account | PID | Actual data directory |')
$md.Add('|---|---|---|---:|---|')
foreach ($s in $pgServices) {
    $md.Add("| ``$($s.Name)`` | ``$($s.State)`` | ``$($s.StartName)`` | $($s.ProcessId) | ``$($s.DataDirectory)`` |")
}
if ($pgServices.Count -eq 0) { $md.Add('| (none) | — | — | — | — |') }
$md.Add('')
$md.Add('## Actual PostgreSQL data-directory ACLs')
$md.Add('')
foreach ($a in $pgAcl) {
    $md.Add("### ``$($a.Path)``")
    $md.Add("- Exists: ``$($a.Exists)``; Owner: ``$($a.Owner)``; DACL protected: ``$($a.DaclProtected)``")
    $md.Add('| Principal | SID | Type | Rights | Inherited |')
    $md.Add('|---|---|---|---|---|')
    foreach ($r in $a.AccessRules) { $md.Add("| ``$($r.Identity)`` | ``$($r.Sid)`` | ``$($r.AccessType)`` | ``$($r.Rights)`` | ``$($r.IsInherited)`` |") }
    $md.Add('')
}
$md.Add('## Application data path and ACLs')
$md.Add('')
$md.Add("- Selected data directory: ``$selectedAppData``")
$md.Add("- Process XACIONACHAT_DATA: ``$($processEnv.XACIONACHAT_DATA)``")
$md.Add("- Process XACIONA_DATA: ``$($processEnv.XACIONA_DATA)``")
$md.Add("- Process OFFICECHAT_DATA: ``$($processEnv.OFFICECHAT_DATA)``")
$md.Add('')
foreach ($a in $appAcl) {
    $md.Add("### ``$($a.Path)`` — $($a.Purpose)")
    $md.Add("- Exists: ``$($a.Exists)``; Owner: ``$($a.Owner)``; DACL protected: ``$($a.DaclProtected)``")
    $md.Add('| Principal | SID | Type | Rights | Inherited |')
    $md.Add('|---|---|---|---|---|')
    foreach ($r in $a.AccessRules) { $md.Add("| ``$($r.Identity)`` | ``$($r.Sid)`` | ``$($r.AccessType)`` | ``$($r.Rights)`` | ``$($r.IsInherited)`` |") }
    $md.Add('')
}
$md.Add('## Local group membership')
$md.Add('')
foreach ($g in $groupEvidence) {
    $md.Add("### ``$($g.Group)`` — ``$($g.Status)``")
    $md.Add("$($g.Detail)")
    foreach ($m in $g.Members) { $md.Add("- ``$($m.Name)`` (``$($m.ObjectClass)``, SID ``$($m.Sid)``)") }
    if ($g.Members.Count -eq 0) { $md.Add('- No members returned.') }
}
$md.Add('')
$md.Add('## Safety boundary')
$md.Add('')
$md.Add('- Read-only inventory. No service controls, ACL modifications, credential reads, database connections or backend changes were performed.')
$md.Add('- JSON contains service command paths, local group membership and ACL entries. Review before sharing outside the administrator/operator group.')
$md | Set-Content -LiteralPath $mdPath -Encoding UTF8

Write-Host 'PG-9.4 OA-1 follow-up inspection complete.'
Write-Host "JSON report    : $jsonPath"
Write-Host "Markdown report: $mdPath"
Write-Host 'No services, ACLs, credentials, databases, or application backend settings were changed.'
