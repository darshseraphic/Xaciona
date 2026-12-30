[CmdletBinding()]
param(
    [string]$ProjectRoot = (Join-Path $PSScriptRoot '..\..\..'),
    [string]$OutputDirectory = $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'XACIONA\PG94-Reports\OA1' } else { Join-Path $env:TEMP 'XACIONA\PG94-Reports\OA1' }),
    [string]$PostgreSQLServiceName = 'XacionaPostgreSQL18',
    [string]$ExpectedPostgreSQLServiceAccount = 'xaciona_pgsvc18'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-CurrentIdentityEvidence {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [System.Security.Principal.WindowsPrincipal]::new($identity)
    $isAdmin = $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    $processor = Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1
    [pscustomobject]@{
        UserName = [string]$identity.Name
        UserSid = [string]$identity.User.Value
        IsElevatedAdministrator = [bool]$isAdmin
        Is64BitOperatingSystem = [bool][Environment]::Is64BitOperatingSystem
        Is64BitPowerShellProcess = [bool][Environment]::Is64BitProcess
        OperatingSystem = [string]$os.Caption
        OperatingSystemVersion = [string]$os.Version
        ProcessorArchitectureCode = if ($null -ne $processor) { [int]$processor.Architecture } else { $null }
        LocalAppDataAvailable = -not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)
        MachineName = [Environment]::MachineName
    }
}

function Resolve-AccountSid {
    param([AllowNull()][string]$AccountName)
    if ([string]::IsNullOrWhiteSpace($AccountName)) { return $null }
    try {
        $account = [System.Security.Principal.NTAccount]::new($AccountName)
        return $account.Translate([System.Security.Principal.SecurityIdentifier]).Value
    }
    catch {
        return $null
    }
}

function Get-AclEvidence {
    param(
        [Parameter(Mandatory)][string]$LiteralPath,
        [string]$Purpose = 'Inventory',
        [string[]]$ExpectedAllowedSids = @(),
        [switch]$RequirePrivateCurrentUserSystemAcl
    )

    if (-not (Test-Path -LiteralPath $LiteralPath)) {
        return [pscustomobject]@{
            Path = $LiteralPath
            Purpose = $Purpose
            Exists = $false
            Status = 'MISSING'
            Message = 'Path does not exist; no ACL was inspected.'
            Owner = $null
            DaclProtected = $null
            AccessRules = @()
        }
    }

    $item = Get-Item -LiteralPath $LiteralPath -Force -ErrorAction Stop
    $acl = Get-Acl -LiteralPath $LiteralPath -ErrorAction Stop
    $isDirectory = [bool]$item.PSIsContainer
    $isReparsePoint = [bool](($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    $rules = @()
    foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
        $sid = [string]$rule.IdentityReference.Value
        $identityName = $sid
        try { $identityName = $rule.IdentityReference.Translate([System.Security.Principal.NTAccount]).Value } catch { }
        $rules += [pscustomobject]@{
            Sid = $sid
            Identity = $identityName
            AccessType = [string]$rule.AccessControlType
            Rights = [string]$rule.FileSystemRights
            IsInherited = [bool]$rule.IsInherited
            InheritanceFlags = [string]$rule.InheritanceFlags
            PropagationFlags = [string]$rule.PropagationFlags
        }
    }

    $status = 'REVIEW_REQUIRED'
    $message = 'ACL was collected for operator review; effective access also depends on group membership and Windows token privileges.'
    if ($RequirePrivateCurrentUserSystemAcl) {
        $expected = @($ExpectedAllowedSids | Where-Object { $_ } | Select-Object -Unique)
        $unexpected = @($rules | Where-Object {
            $_.AccessType -eq 'Allow' -and $expected -notcontains $_.Sid
        })
        $denies = @($rules | Where-Object { $_.AccessType -eq 'Deny' })
        $notFullControl = @($rules | Where-Object {
            $_.AccessType -eq 'Allow' -and $_.Rights -notmatch 'FullControl'
        })
        $identitiesPresent = @($rules | Where-Object { $_.AccessType -eq 'Allow' } | ForEach-Object { $_.Sid } | Select-Object -Unique)
        $missingExpected = @($expected | Where-Object { $identitiesPresent -notcontains $_ })
        $badInheritance = @($rules | Where-Object { $_.IsInherited })
        if (-not $isReparsePoint -and $acl.AreAccessRulesProtected -and $unexpected.Count -eq 0 -and $denies.Count -eq 0 -and
            $notFullControl.Count -eq 0 -and $missingExpected.Count -eq 0 -and $badInheritance.Count -eq 0 -and
            $rules.Count -eq $expected.Count) {
            $status = 'PASS'
            $message = 'Protected DACL contains exactly the expected FullControl allow entries for the current user and SYSTEM, with no inherited, deny, or unexpected allow entries.'
        }
        else {
            $status = 'FAIL'
            $message = 'Private DACL policy mismatch. Review the recorded ACEs; the collector did not modify permissions.'
        }
    }

    [pscustomobject]@{
        Path = $LiteralPath
        Purpose = $Purpose
        Exists = $true
        IsDirectory = $isDirectory
        IsReparsePoint = $isReparsePoint
        LengthBytes = if ($isDirectory) { $null } else { [int64]$item.Length }
        LastWriteTimeUtc = $item.LastWriteTimeUtc.ToString('o')
        Owner = [string]$acl.Owner
        DaclProtected = [bool]$acl.AreAccessRulesProtected
        Status = $status
        Message = $message
        AccessRules = $rules
    }
}

function Get-PostgreSQLServiceDataDirectory {
    param([AllowNull()][string]$ServicePathName)
    if ([string]::IsNullOrWhiteSpace($ServicePathName)) { return $null }
    $match = [regex]::Match($ServicePathName, '(?i)(?:^|\s)-D\s+(?:"(?<quoted>[^"]+)"|(?<plain>[^\s]+))')
    if (-not $match.Success) { return $null }
    $path = if ($match.Groups['quoted'].Success) { $match.Groups['quoted'].Value } else { $match.Groups['plain'].Value }
    try { return [System.IO.Path]::GetFullPath($path) } catch { return $null }
}

function Test-DpapiCredentialFile {
    param([Parameter(Mandatory)][string]$LiteralPath)
    if (-not (Test-Path -LiteralPath $LiteralPath -PathType Leaf)) {
        return [pscustomobject]@{ Path = $LiteralPath; Exists = $false; Status = 'MISSING'; LengthBytes = $null; DecryptableForCurrentUser = $false; MinimumLengthSatisfied = $false; Message = 'Credential file is absent; no attempt was made to create or replace it.' }
    }

    $item = Get-Item -LiteralPath $LiteralPath -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        return [pscustomobject]@{ Path = $LiteralPath; Exists = $true; Status = 'FAIL'; LengthBytes = [int64]$item.Length; DecryptableForCurrentUser = $false; MinimumLengthSatisfied = $false; Message = 'Credential path is a reparse point; decryption was not attempted.' }
    }

    $secure = $null
    try {
        $protectedText = [System.IO.File]::ReadAllText($LiteralPath).Trim()
        if ($protectedText -notmatch '^01000000[0-9A-Fa-f]+$') {
            throw 'Unexpected DPAPI SecureString blob format.'
        }
        $secure = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $protectedText -ErrorAction Stop
        $minimumLengthSatisfied = ($secure.Length -ge 32)
        if (-not $minimumLengthSatisfied) {
            return [pscustomobject]@{ Path = $LiteralPath; Exists = $true; Status = 'FAIL'; LengthBytes = [int64]$item.Length; DecryptableForCurrentUser = $true; MinimumLengthSatisfied = $false; Message = 'DPAPI decryption succeeded for the current user, but the credential is shorter than the documented 32-character minimum.' }
        }
        return [pscustomobject]@{ Path = $LiteralPath; Exists = $true; Status = 'PASS'; LengthBytes = [int64]$item.Length; DecryptableForCurrentUser = $true; MinimumLengthSatisfied = $true; Message = 'DPAPI decryption succeeded for the invoking Windows user; plaintext was not read, converted, logged, or returned.' }
    }
    catch {
        return [pscustomobject]@{ Path = $LiteralPath; Exists = $true; Status = 'FAIL'; LengthBytes = [int64]$item.Length; DecryptableForCurrentUser = $false; MinimumLengthSatisfied = $false; Message = 'DPAPI blob format/decryption check failed for the invoking user. Error details suppressed to avoid leaking credential content.' }
    }
    finally {
        if ($null -ne $secure) { $secure.Dispose() }
        $protectedText = $null
    }
}

function Test-CredentialIndexMetadata {
    param([Parameter(Mandatory)][string]$LiteralPath)
    if (-not (Test-Path -LiteralPath $LiteralPath -PathType Leaf)) {
        return [pscustomobject]@{ Path = $LiteralPath; Exists = $false; Status = 'MISSING'; Provider = $null; ProtectionScope = $null; Message = 'Credential metadata index is absent.' }
    }
    try {
        $index = Get-Content -LiteralPath $LiteralPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        $rolesValid = ($null -ne $index.credentials -and
            $index.credentials.postgres_bootstrap.role -eq 'postgres' -and
            $index.credentials.xaciona_app.role -eq 'xaciona_app' -and
            $index.credentials.xaciona_migrator.role -eq 'xaciona_migrator')
        $valid = ($index.schema_version -eq 1 -and $index.provider -eq 'windows-dpapi' -and
            $index.protection_scope -eq 'CurrentUser' -and $rolesValid)
        [pscustomobject]@{
            Path = $LiteralPath
            Exists = $true
            Status = if ($valid) { 'PASS' } else { 'FAIL' }
            Provider = [string]$index.provider
            ProtectionScope = [string]$index.protection_scope
            Message = if ($valid) { 'Index schema, DPAPI provider, CurrentUser scope and role identities match the documented provisioning contract.' } else { 'Credential index metadata does not match the documented DPAPI CurrentUser contract.' }
        }
    }
    catch {
        [pscustomobject]@{ Path = $LiteralPath; Exists = $true; Status = 'FAIL'; Provider = $null; ProtectionScope = $null; Message = 'Credential index is not valid readable JSON or is missing required metadata; content omitted.' }
    }
}

function Get-EnvironmentDataPathEvidence {
    param([Parameter(Mandatory)][string]$ProjectRoot)
    $candidates = @()
    foreach ($name in @('XACIONACHAT_DATA', 'XACIONA_DATA', 'OFFICECHAT_DATA')) {
        $value = [Environment]::GetEnvironmentVariable($name, 'Process')
        if (-not [string]::IsNullOrWhiteSpace($value)) {
            try { $full = [System.IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($value)) }
            catch { $full = $null }
            if ($full) { $candidates += [pscustomobject]@{ Source = "ProcessEnvironment:$name"; Path = $full } }
        }
    }
    $projectData = Join-Path $ProjectRoot 'data'
    if (Test-Path -LiteralPath $projectData -PathType Container) {
        $candidates += [pscustomobject]@{ Source = 'ProjectDefaultDataDirectory'; Path = [System.IO.Path]::GetFullPath($projectData) }
    }
    return @($candidates | Sort-Object Path -Unique)
}

function Format-ReportMarkdown {
    param([Parameter(Mandatory)]$Report)
    $lines = @(
        '# PG-9.4 OA-1 — Windows Identity, DPAPI and ACL Inspection',
        '',
        ('- Generated UTC: `{0}`' -f $Report.GeneratedUtc),
        ('- Host: `{0}`' -f $Report.Host.MachineName),
        ('- Invoking identity: `{0}` (`{1}`)' -f $Report.Host.UserName, $Report.Host.UserSid),
        ('- Overall status: **{0}**' -f $Report.OverallStatus),
        '',
        '## Results',
        '',
        '| Check | Status | Detail |',
        '|---|---|---|'
    )
    foreach ($check in $Report.Checks) {
        $detail = ([string]$check.Detail).Replace('|', '\|').Replace("`r", ' ').Replace("`n", ' ')
        $lines += ('| {0} | **{1}** | {2} |' -f $check.Name, $check.Status, $detail)
    }
    $lines += @('', '## PostgreSQL services', '', '| Service | State | Start mode | Start account | Data directory |', '|---|---|---|---|---|')
    foreach ($service in $Report.PostgreSQLServices) {
        $lines += ('| `{0}` | {1} | {2} | `{3}` | `{4}` |' -f $service.Name, $service.State, $service.StartMode, $service.StartName, $service.DataDirectory)
    }
    $lines += @('', '## DPAPI credential files', '', '| File | Status | Decryptable for current user |', '|---|---|---|')
    foreach ($credential in $Report.DpapiCredentials) {
        $lines += ('| `{0}` | **{1}** | {2} |' -f [System.IO.Path]::GetFileName($credential.Path), $credential.Status, $credential.DecryptableForCurrentUser)
    }
    $lines += @('', '## ACL inventory', '', '| Path | Purpose | Status | DACL protected | Owner |', '|---|---|---|---|---|')
    foreach ($entry in $Report.AclEvidence) {
        $lines += ('| `{0}` | {1} | **{2}** | {3} | `{4}` |' -f $entry.Path, $entry.Purpose, $entry.Status, $entry.DaclProtected, $entry.Owner)
    }
    $lines += @(
        '',
        '## Interpretation and safety boundary',
        '',
        '- This is a read-only inspection. It does not start, stop, restart, install or reconfigure services.',
        '- It does not modify ACLs, create/rotate credentials, modify databases, or switch the application backend.',
        '- DPAPI success proves decryption only for the Windows identity that ran this collector. It does not prove that a different service identity can decrypt the same CurrentUser-protected blob.',
        '- PostgreSQL data-directory ACLs are inventory evidence, not a complete Windows effective-access calculation. Group membership, privileges and service logon context still require review.',
        '- Missing files/services and unresolved paths remain findings; they are not counted as passing checks.',
        ''
    )
    return ($lines -join "`r`n")
}

if ($env:OS -ne 'Windows_NT') {
    throw 'OA-1 must be run on the Windows host being assessed. This script does not emulate Windows identity, DPAPI, services or NTFS ACLs.'
}
if (-not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
    throw 'OA-1 requires 64-bit Windows and a 64-bit PowerShell process.'
}

$resolvedProjectRoot = [System.IO.Path]::GetFullPath($ProjectRoot)
$resolvedOutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
if (-not (Test-Path -LiteralPath $resolvedProjectRoot -PathType Container)) {
    throw "Project root does not exist: $resolvedProjectRoot"
}

# The only writes performed by this collector are its two evidence files in
# OutputDirectory. No project, service, database, ACL, or credential files are changed.
New-Item -ItemType Directory -Path $resolvedOutputDirectory -Force | Out-Null

$hostEvidence = Get-CurrentIdentityEvidence
$currentSid = [string]$hostEvidence.UserSid
$systemSid = 'S-1-5-18'
$xacionaRootPath = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'XACIONA' } else { $null }
$secretsDirectory = if ($xacionaRootPath) { Join-Path $xacionaRootPath 'Secrets' } else { $null }
$profileRootEvidence = $null
if ($xacionaRootPath -and (Test-Path -LiteralPath $xacionaRootPath -PathType Container)) {
    $rootItem = Get-Item -LiteralPath $xacionaRootPath -Force
    $profileRootEvidence = [pscustomobject]@{ Path = $xacionaRootPath; Exists = $true; IsReparsePoint = [bool](($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) }
}
elseif ($xacionaRootPath) {
    $profileRootEvidence = [pscustomobject]@{ Path = $xacionaRootPath; Exists = $false; IsReparsePoint = $false }
}
$expectedPrivateSids = @($currentSid, $systemSid)
if ($currentSid -eq $systemSid) { $expectedPrivateSids = @($currentSid) }

# Inventory only XACIONA/PostgreSQL-related services. PathName is parsed locally;
# the raw command line is never written to the report.
$allServices = @(Get-CimInstance -ClassName Win32_Service -ErrorAction Stop)
$matchedServices = @($allServices | Where-Object {
    $_.Name -match '(?i)xaciona|postgresql' -or $_.DisplayName -match '(?i)xaciona|postgresql' -or $_.PathName -match '(?i)postgres|xaciona'
})
$postgresServices = @()
foreach ($service in $matchedServices) {
    $dataDirectory = Get-PostgreSQLServiceDataDirectory -ServicePathName ([string]$service.PathName)
    $isPostgres = ($service.Name -match '(?i)postgresql' -or $service.DisplayName -match '(?i)postgresql' -or $service.PathName -match '(?i)pg_ctl\.exe')
    if ($isPostgres) {
        $postgresServices += [pscustomobject]@{
            Name = [string]$service.Name
            DisplayName = [string]$service.DisplayName
            State = [string]$service.State
            StartMode = [string]$service.StartMode
            StartName = [string]$service.StartName
            ProcessId = [int]$service.ProcessId
            DataDirectory = $dataDirectory
            ServiceAccountSid = Resolve-AccountSid -AccountName ([string]$service.StartName)
        }
    }
}
$expectedService = @($postgresServices | Where-Object { $_.Name -eq $PostgreSQLServiceName }) | Select-Object -First 1

$dpapiCredentials = @()
if ($secretsDirectory) {
    foreach ($fileName in @(
        'postgresql-superuser-bootstrap.dpapi',
        'postgresql-xaciona-app.dpapi',
        'postgresql-xaciona-migrator.dpapi'
    )) {
        $dpapiCredentials += Test-DpapiCredentialFile -LiteralPath (Join-Path $secretsDirectory $fileName)
    }
}

$aclEvidence = @()
if ($secretsDirectory) {
    $aclEvidence += Get-AclEvidence -LiteralPath $secretsDirectory -Purpose 'DPAPI secrets directory' -ExpectedAllowedSids $expectedPrivateSids -RequirePrivateCurrentUserSystemAcl
    foreach ($credential in $dpapiCredentials) {
        if ($credential.Exists) {
            $aclEvidence += Get-AclEvidence -LiteralPath $credential.Path -Purpose 'DPAPI credential file' -ExpectedAllowedSids $expectedPrivateSids -RequirePrivateCurrentUserSystemAcl
        }
    }
    $indexPath = Join-Path $secretsDirectory 'postgresql-credential-index.json'
    if (Test-Path -LiteralPath $indexPath -PathType Leaf) {
        $aclEvidence += Get-AclEvidence -LiteralPath $indexPath -Purpose 'Credential metadata index' -ExpectedAllowedSids $expectedPrivateSids -RequirePrivateCurrentUserSystemAcl
    }
}
$credentialIndexEvidence = if ($secretsDirectory) { Test-CredentialIndexMetadata -LiteralPath (Join-Path $secretsDirectory 'postgresql-credential-index.json') } else { $null }

$dataDirectoryPaths = @()
if ($expectedService -and $expectedService.DataDirectory) {
    $dataDirectoryPaths += [pscustomobject]@{ Source = "WindowsService:$PostgreSQLServiceName"; Path = $expectedService.DataDirectory; ServiceAccount = $expectedService.StartName; ServiceAccountSid = $expectedService.ServiceAccountSid }
}
$documentedDataDirectory = if ($env:PROGRAMDATA) { Join-Path $env:PROGRAMDATA 'XACIONA\PostgreSQL\18\data' } else { $null }
if ($documentedDataDirectory -and (Test-Path -LiteralPath $documentedDataDirectory -PathType Container) -and
    -not ($dataDirectoryPaths | Where-Object { $_.Path -eq $documentedDataDirectory })) {
    $dataDirectoryPaths += [pscustomobject]@{ Source = 'DocumentedDefault'; Path = $documentedDataDirectory; ServiceAccount = $ExpectedPostgreSQLServiceAccount; ServiceAccountSid = Resolve-AccountSid -AccountName ("{0}\{1}" -f $env:COMPUTERNAME, $ExpectedPostgreSQLServiceAccount) }
}
foreach ($dataPath in $dataDirectoryPaths) {
    $aclEvidence += Get-AclEvidence -LiteralPath $dataPath.Path -Purpose ("PostgreSQL data directory ({0}; service account {1})" -f $dataPath.Source, $dataPath.ServiceAccount)
}

$appDataCandidates = @(Get-EnvironmentDataPathEvidence -ProjectRoot $resolvedProjectRoot)
foreach ($candidate in $appDataCandidates) {
    if (Test-Path -LiteralPath $candidate.Path -PathType Container) {
        $aclEvidence += Get-AclEvidence -LiteralPath $candidate.Path -Purpose ("Application data directory ({0}; process environment only)" -f $candidate.Source)
        foreach ($child in @('files', 'uploads_tmp')) {
            $childPath = Join-Path $candidate.Path $child
            if (Test-Path -LiteralPath $childPath -PathType Container) {
                $aclEvidence += Get-AclEvidence -LiteralPath $childPath -Purpose ("Application storage subdirectory ({0})" -f $child)
            }
        }
    }
}

$checks = @()
if ($null -eq $profileRootEvidence -or -not $profileRootEvidence.Exists) {
    $checks += [pscustomobject]@{ Name = 'DPAPI profile root'; Status = 'BLOCKED'; Detail = 'The per-user %LOCALAPPDATA%\XACIONA directory was not found.' }
}
elseif ($profileRootEvidence.IsReparsePoint) {
    $checks += [pscustomobject]@{ Name = 'DPAPI profile root'; Status = 'FAIL'; Detail = 'The per-user XACIONA root is a reparse point; documented provisioning rejects this condition.' }
}
else {
    $checks += [pscustomobject]@{ Name = 'DPAPI profile root'; Status = 'PASS'; Detail = 'The per-user XACIONA root exists and is not a reparse point.' }
}
if ($null -ne $credentialIndexEvidence) {
    $indexCheckStatus = if ($credentialIndexEvidence.Status -eq 'MISSING') { 'BLOCKED' } else { $credentialIndexEvidence.Status }
    $checks += [pscustomobject]@{ Name = 'DPAPI credential index'; Status = $indexCheckStatus; Detail = $credentialIndexEvidence.Message }
}
$checks += [pscustomobject]@{
    Name = 'Windows identity and host';
    Status = if ($hostEvidence.Is64BitOperatingSystem -and $hostEvidence.Is64BitPowerShellProcess -and $hostEvidence.UserSid -and $hostEvidence.ProcessorArchitectureCode -eq 9 -and $hostEvidence.OperatingSystem -match '(?i)Windows 11|Windows Server 2022|Windows Server 2025') { 'PASS' } else { 'FAIL' };
    Detail = ("Running as {0}; elevated={1}; OS={2} {3}; processor architecture code={4}; 64-bit process={5}. Supported policy requires Windows 11/Server 2022/Server 2025 x64." -f $hostEvidence.UserName, $hostEvidence.IsElevatedAdministrator, $hostEvidence.OperatingSystem, $hostEvidence.OperatingSystemVersion, $hostEvidence.ProcessorArchitectureCode, $hostEvidence.Is64BitPowerShellProcess)
}
if ($null -eq $expectedService) {
    $checks += [pscustomobject]@{ Name = 'XACIONA PostgreSQL service identity'; Status = 'BLOCKED'; Detail = "Expected service '$PostgreSQLServiceName' was not found. Other discovered PostgreSQL services are listed for review." }
}
else {
    $accountLeaf = ([string]$expectedService.StartName -split '\\')[-1].TrimStart('.')
    $accountMatches = ($accountLeaf -ieq $ExpectedPostgreSQLServiceAccount)
    $serviceStateStatus = if ($expectedService.State -eq 'Running') { 'PASS' } else { 'REVIEW_REQUIRED' }
    $checks += [pscustomobject]@{ Name = 'XACIONA PostgreSQL service identity'; Status = if ($accountMatches) { $serviceStateStatus } else { 'FAIL' }; Detail = ("Service={0}; state={1}; configured account={2}; expected account={3}; account match={4}." -f $expectedService.Name, $expectedService.State, $expectedService.StartName, $ExpectedPostgreSQLServiceAccount, $accountMatches) }
}

$existingDpapi = @($dpapiCredentials | Where-Object { $_.Exists })
$missingDpapiCount = @($dpapiCredentials | Where-Object { -not $_.Exists }).Count
$failedDpapi = @($existingDpapi | Where-Object { $_.Status -ne 'PASS' })
if ($failedDpapi.Count -gt 0) {
    $dpapiSummaryStatus = 'FAIL'
}
elseif ($missingDpapiCount -gt 0) {
    $dpapiSummaryStatus = 'BLOCKED'
}
else {
    $dpapiSummaryStatus = 'PASS'
}
$checks += [pscustomobject]@{ Name = 'DPAPI credentials'; Status = $dpapiSummaryStatus; Detail = ("Expected 3 credential files; found {0}; {1} decryptable and at least 32 characters for the invoking user; {2} absent; {3} failed." -f $existingDpapi.Count, (@($existingDpapi | Where-Object Status -eq 'PASS').Count), $missingDpapiCount, $failedDpapi.Count) }

$secretAcl = @($aclEvidence | Where-Object { $_.Purpose -match 'DPAPI' -or $_.Purpose -eq 'Credential metadata index' })
$badSecretAcl = @($secretAcl | Where-Object { $_.Status -eq 'FAIL' })
$missingSecretAcl = @($secretAcl | Where-Object { $_.Status -eq 'MISSING' })
$reviewSecretAcl = @($secretAcl | Where-Object { $_.Status -eq 'REVIEW_REQUIRED' })
if ($badSecretAcl.Count -gt 0) {
    $secretAclSummaryStatus = 'FAIL'
}
elseif ($secretAcl.Count -eq 0 -or $missingSecretAcl.Count -gt 0) {
    $secretAclSummaryStatus = 'BLOCKED'
}
elseif ($reviewSecretAcl.Count -gt 0) {
    $secretAclSummaryStatus = 'REVIEW_REQUIRED'
}
else {
    $secretAclSummaryStatus = 'PASS'
}
$checks += [pscustomobject]@{ Name = 'DPAPI secrets ACL'; Status = $secretAclSummaryStatus; Detail = ("Inspected {0} secrets/index ACL(s); {1} matched the exact current-user + SYSTEM private DACL policy; {2} failed; {3} missing." -f $secretAcl.Count, (@($secretAcl | Where-Object Status -eq 'PASS').Count), $badSecretAcl.Count, $missingSecretAcl.Count) }

$dataAclCount = @($aclEvidence | Where-Object { $_.Purpose -like 'PostgreSQL data directory*' -or $_.Purpose -like 'Application data directory*' -or $_.Purpose -like 'Application storage subdirectory*' }).Count
$checks += [pscustomobject]@{ Name = 'Database/application data ACL inventory'; Status = if ($dataAclCount -gt 0) { 'REVIEW_REQUIRED' } else { 'BLOCKED' }; Detail = if ($dataAclCount -gt 0) { "$dataAclCount data/storage directory ACL snapshot(s) collected. Review service-account and application access, including group-derived permissions." } else { 'No PostgreSQL or application data directories were located from the discovered service and current process environment.' } }

$overallStatus = 'PASS'
if (@($checks | Where-Object Status -in @('FAIL')).Count -gt 0) { $overallStatus = 'FAIL' }
elseif (@($checks | Where-Object Status -in @('BLOCKED', 'REVIEW_REQUIRED')).Count -gt 0) { $overallStatus = 'INCOMPLETE' }

$report = [pscustomobject]@{
    SchemaVersion = 1
    Workstream = 'PG-9.4-OA-1'
    GeneratedUtc = [DateTime]::UtcNow.ToString('o')
    OverallStatus = $overallStatus
    Host = $hostEvidence
    Expected = [pscustomobject]@{
        PostgreSQLServiceName = $PostgreSQLServiceName
        PostgreSQLServiceAccount = $ExpectedPostgreSQLServiceAccount
        DpapiProtectionScope = 'CurrentUser'
        PrivateAclPrincipals = @($currentSid, $systemSid)
    }
    Checks = $checks
    RelatedServices = @($matchedServices | ForEach-Object {
        [pscustomobject]@{ Name = [string]$_.Name; DisplayName = [string]$_.DisplayName; State = [string]$_.State; StartMode = [string]$_.StartMode; StartName = [string]$_.StartName }
    })
    PostgreSQLServices = $postgresServices
    DpapiProfileRoot = $profileRootEvidence
    CredentialIndex = $credentialIndexEvidence
    DpapiCredentials = $dpapiCredentials
    AclEvidence = $aclEvidence
    DataPathCandidates = $dataDirectoryPaths
    ApplicationDataPathCandidates = $appDataCandidates
    Safety = [pscustomobject]@{
        ReadOnlyInspection = $true
        ServicesChanged = $false
        AclsChanged = $false
        CredentialsCreatedOrRotated = $false
        DatabaseChanged = $false
        ApplicationBackendChanged = $false
        SecretsPlaintextIncluded = $false
        Notes = @(
            'Only the JSON and Markdown evidence files in the selected output directory are written.',
            'DPAPI was tested only under the identity executing this collector.',
            'NTFS ACL snapshots are not a complete effective-access calculation.',
            'The PostgreSQL data directory is derived from the matching Windows service -D argument when available.'
        )
    }
}

$stamp = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-fff')
$jsonPath = Join-Path $resolvedOutputDirectory "PG94-OA1-$stamp.json"
$markdownPath = Join-Path $resolvedOutputDirectory "PG94-OA1-$stamp.md"
$json = $report | ConvertTo-Json -Depth 12
[System.IO.File]::WriteAllText($jsonPath, $json, [System.Text.UTF8Encoding]::new($false))
$markdown = Format-ReportMarkdown -Report $report
[System.IO.File]::WriteAllText($markdownPath, $markdown, [System.Text.UTF8Encoding]::new($false))

Write-Host ''
Write-Host 'PG-9.4 OA-1 inspection complete.'
Write-Host ("Overall status : {0}" -f $overallStatus)
Write-Host ("JSON report    : {0}" -f $jsonPath)
Write-Host ("Markdown report: {0}" -f $markdownPath)
Write-Host 'No services, ACLs, credentials, databases, or application backend settings were changed.'
