Set-StrictMode -Version Latest

function Test-XacionaSupportedWindowsHost {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Caption,
        [Parameter(Mandatory)][int]$ProductType,
        [Parameter(Mandatory)][version]$OperatingSystemVersion,
        [Parameter(Mandatory)][int]$ProcessorArchitecture
    )

    if ($ProcessorArchitecture -ne 9) { return $false } # Win32_Processor: 9 = AMD64
    if ($ProductType -eq 1) {
        return ($Caption -match '(?i)Windows 11' -and $OperatingSystemVersion.Build -ge 22000)
    }
    if ($ProductType -eq 3) {
        $isSupportedServerCaption = $Caption -match '(?i)Windows Server 2022|Windows Server 2025'
        return ($isSupportedServerCaption -and $OperatingSystemVersion.Build -ge 20348)
    }
    return $false
}

function Get-XacionaSupportedWindowsHostProfile {
    [CmdletBinding()]
    param()

    if ($env:OS -ne 'Windows_NT') {
        throw 'XACIONA PostgreSQL provisioning currently requires supported 64-bit Windows.'
    }
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    $processor = Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1
    if ($null -eq $processor) {
        throw 'Could not determine the Windows processor architecture safely.'
    }
    $osVersion = [version]$os.Version
    $architecture = [int]$processor.Architecture
    if (-not (Test-XacionaSupportedWindowsHost -Caption ([string]$os.Caption) `
        -ProductType ([int]$os.ProductType) -OperatingSystemVersion $osVersion `
        -ProcessorArchitecture $architecture)) {
        $message = ("Unsupported PostgreSQL provisioning host: '{0}', version {1}, processor architecture {2}. " -f `
            [string]$os.Caption, $osVersion.ToString(), $architecture) + `
            'XACIONA currently targets Windows 11 x64, Windows Server 2022 x64, and Windows Server 2025 x64.'
        throw $message
    }

    $edition = if ([int]$os.ProductType -eq 1) { 'Windows 11 x64' } `
        elseif ($os.Caption -match '(?i)Windows Server 2025') { 'Windows Server 2025 x64' } `
        else { 'Windows Server 2022 x64' }
    return [pscustomobject]@{
        Caption = [string]$os.Caption
        Version = $osVersion.ToString()
        Build = $osVersion.Build
        ProcessorArchitecture = 'AMD64'
        ProductType = [int]$os.ProductType
        PolicyPlatform = $edition
    }
}

function ConvertTo-XacionaPostgreSQLVersion {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$VersionText)

    $match = [regex]::Match($VersionText, '(?<!\d)(?<version>\d+\.\d+(?:\.\d+)?)(?!\d)')
    if (-not $match.Success) {
        throw "Could not parse a PostgreSQL major.minor version from '$VersionText'."
    }
    $parts = $match.Groups['version'].Value.Split('.') | ForEach-Object { [int]$_ }
    if ($parts.Count -eq 2) {
        return [version]::new($parts[0], $parts[1], 0)
    }
    return [version]::new($parts[0], $parts[1], $parts[2])
}

function Test-XacionaPostgreSQLVersion {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$VersionText,
        [int]$RequiredMajor = 18,
        [string]$MinimumVersion = '18.7'
    )

    try {
        $candidate = ConvertTo-XacionaPostgreSQLVersion -VersionText $VersionText
        $minimum = ConvertTo-XacionaPostgreSQLVersion -VersionText $MinimumVersion
    }
    catch {
        return $false
    }
    return ($candidate.Major -eq $RequiredMajor -and $candidate -ge $minimum)
}

function Get-XacionaPostgreSQLPortFromDataDirectory {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$DataDirectory,
        [ValidateRange(1, 65535)][int]$DefaultPort = 5432
    )

    $port = $DefaultPort
    foreach ($fileName in @('postgresql.conf', 'postgresql.auto.conf')) {
        $configPath = Join-Path $DataDirectory $fileName
        if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) { continue }
        foreach ($line in (Get-Content -LiteralPath $configPath -ErrorAction SilentlyContinue)) {
            if ($line -match '^\s*#') { continue }
            if ($line -match '^\s*port\s*=\s*["'']?(?<port>\d+)["'']?\s*(?:#.*)?$') {
                $candidate = [int]$Matches['port']
                if ($candidate -ge 1 -and $candidate -le 65535) { $port = $candidate }
            }
        }
    }
    return $port
}

function Get-XacionaTcpPortListeners {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [ValidateRange(1, 65535)]
        [int]$Port
    )

    # Use the .NET IPGlobalProperties API rather than a PowerShell cmdlet that
    # depends on NetTCPIP module auto-loading. This remains available in
    # -NoProfile child sessions under Windows PowerShell 5.1 and PowerShell 7.
    # GetActiveTcpListeners returns IPv4 and IPv6 listening endpoints for the
    # local computer. An empty array means the inventory succeeded and no
    # listeners were found; an exception means the inventory is inconclusive.
    try {
        $ipProperties = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
        if ($null -eq $ipProperties) {
            throw 'System.Net.NetworkInformation.IPGlobalProperties returned no local network inventory.'
        }

        $allListeners = $ipProperties.GetActiveTcpListeners()
        if ($null -eq $allListeners) {
            throw 'GetActiveTcpListeners returned null instead of an endpoint array.'
        }

        $matchingListeners = @()
        foreach ($endpoint in $allListeners) {
            if ($null -eq $endpoint -or $endpoint -isnot [System.Net.IPEndPoint]) {
                throw 'The TCP listener inventory contained an invalid endpoint object.'
            }

            if ([int]$endpoint.Port -eq $Port) {
                $matchingListeners += $endpoint
            }
        }

        return $matchingListeners
    }
    catch {
        $rootException = $_.Exception.GetBaseException()
        $detail = '{0}: {1}' -f $rootException.GetType().FullName, $rootException.Message
        throw [System.InvalidOperationException]::new(
            ("Could not enumerate active TCP listeners on local port {0} using .NET IPGlobalProperties. {1}" -f $Port, $detail),
            $_.Exception
        )
    }
}

function Test-XacionaTcpPortListener {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ComputerName,
        [ValidateRange(1, 65535)][int]$Port,
        [ValidateRange(100, 10000)][int]$TimeoutMilliseconds = 750
    )

    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $async = $client.BeginConnect($ComputerName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMilliseconds, $false)) {
            return $false
        }
        $client.EndConnect($async)
        return $client.Connected
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

function Assert-XacionaInstallerManifest {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Manifest)

    if ($Manifest.schema_version -ne 1 -or $Manifest.product -ne 'PostgreSQL' -or
        $Manifest.vendor -ne 'EnterpriseDB' -or $Manifest.platform -ne 'windows-x64') {
        throw 'Installer manifest has an unsupported schema, product, vendor, or platform.'
    }
    $installer = $Manifest.installer
    $release = $Manifest.release
    if ([string]$installer.filename -notmatch '^postgresql-\d+\.\d+-\d+-windows-x64\.exe$') {
        throw 'Installer manifest filename is not an approved EDB Windows x64 installer filename.'
    }
    $expectedFilename = "postgresql-$($Manifest.release.version)-$($Manifest.release.packaging_revision)-windows-x64.exe"
    if ([string]$installer.filename -ne $expectedFilename) {
        throw 'Installer filename does not match the pinned PostgreSQL version and packaging revision.'
    }
    $download = [uri]$installer.download_url
    $checksum = [uri]$installer.checksum_url
    if ($download.Scheme -ne 'https' -or $checksum.Scheme -ne 'https' -or
        $download.Host -ne 'get.enterprisedb.com' -or $checksum.Host -ne 'get.enterprisedb.com' -or
        $download.Port -ne 443 -or $checksum.Port -ne 443 -or
        $download.UserInfo -or $checksum.UserInfo -or $download.Query -or $checksum.Query -or
        $download.Fragment -or $checksum.Fragment) {
        throw 'Installer URLs must be fixed HTTPS URLs on get.enterprisedb.com.'
    }
    if ($download.AbsolutePath -ne "/postgresql/$($installer.filename)" -or
        $checksum.AbsoluteUri -ne ($download.AbsoluteUri + '.sha256')) {
        throw 'Installer URL paths do not match the pinned installer filename.'
    }
    if ([string]$installer.sha256 -notmatch '^[A-Fa-f0-9]{64}$') {
        throw 'Installer manifest SHA-256 must contain exactly 64 hexadecimal characters.'
    }
    if ([int64]$installer.maximum_download_bytes -le 0) {
        throw 'Installer maximum_download_bytes must be positive.'
    }
    if ($installer.authenticode.required -ne $true -or
        [string]$installer.authenticode.expected_signer_simple_name -ne 'EnterpriseDB Corporation') {
        throw 'A valid Authenticode signature from the exact EnterpriseDB Corporation signer is mandatory.'
    }
    if ([int]$release.major -ne 18 -or [int]$release.minor -lt 7 -or
        [string]$release.version -ne "$($release.major).$($release.minor)" -or
        [string]$release.minimum_compatible_server_version -ne [string]$release.version) {
        throw 'The pinned PostgreSQL version does not meet the approved PG-2 baseline.'
    }
    if (@($Manifest.policy.allowed_major_versions | ForEach-Object { [int]$_ }) -notcontains 18 -or
        $Manifest.policy.allow_older_minor -ne $false -or
        $Manifest.policy.allow_newer_minor_within_same_major -ne $true -or
        $Manifest.policy.automatic_upgrade -ne $false -or
        $Manifest.policy.automatic_reinitialization -ne $false) {
        throw 'The PostgreSQL version and upgrade safety policy differs from the approved PG-2 policy.'
    }
}

function Get-XacionaSidecarChecksum {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$ChecksumText,
        [Parameter(Mandatory)][string]$ExpectedFilename
    )

    $match = [regex]::Match($ChecksumText.Trim(), '^\s*(?<hash>[A-Fa-f0-9]{64})\s+\*?(?<filename>\S+)\s*$')
    if (-not $match.Success -or $match.Groups['filename'].Value -ne $ExpectedFilename) {
        throw 'The EDB checksum sidecar is malformed or names a different installer.'
    }
    return $match.Groups['hash'].Value.ToLowerInvariant()
}

function Test-XacionaAuthenticodeSignature {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$LiteralPath,
        [Parameter(Mandatory)][string]$ExpectedSignerSimpleName
    )

    $signature = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -FilePath $LiteralPath
    if ($signature.Status -ne [System.Management.Automation.SignatureStatus]::Valid) {
        throw "Installer Authenticode signature is not valid (status: $($signature.Status))."
    }
    if ($null -eq $signature.SignerCertificate) {
        throw 'Installer Authenticode signature has no signer certificate.'
    }
    $simpleName = $signature.SignerCertificate.GetNameInfo(
        [System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false
    )
    if ($simpleName -ne $ExpectedSignerSimpleName) {
        throw 'Installer Authenticode signer does not match the approved EnterpriseDB publisher.'
    }
    return $signature.SignerCertificate.Subject
}

function Set-XacionaFileSystemDaclOnly {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$LiteralPath,
        [Parameter(Mandatory)][ValidateSet('File', 'Directory')][string]$ItemType,
        [Parameter(Mandatory)][System.Security.AccessControl.ObjectSecurity]$AclObject
    )

    # XACIONA credential storage changes the DACL only. Do not use PowerShell's
    # Set-Acl FileSystem provider: it may initially request AccessControlSections.All,
    # including the SACL, and its fallback behavior has varied across PowerShell
    # versions and Windows privilege contexts.
    #
    # ObjectSecurity.AccessRulesModified, AuditRulesModified, OwnerModified, and
    # GroupModified are PROTECTED .NET properties, not public PowerShell properties.
    # Reading them here throws PropertyNotFoundException; do not inspect them or use
    # reflection to bypass their access modifiers.
    #
    # The DACL-only invariant is enforced structurally: this private helper accepts
    # only FileSecurity/DirectorySecurity objects created fresh by the two private
    # builders below. Those builders call SetAccessRuleProtection/AddAccessRule only;
    # they never set owner/group or add/modify audit rules. FileInfo/DirectoryInfo's
    # SetAccessControl methods persist only the sections marked modified by .NET.
    # Therefore the freshly-created descriptors mark only the DACL for persistence.
    if ($AclObject -isnot [System.Security.AccessControl.FileSecurity] -and
        $AclObject -isnot [System.Security.AccessControl.DirectorySecurity]) {
        throw 'The supplied ACL object must be a FileSecurity or DirectorySecurity descriptor.'
    }
    if (-not $AclObject.AreAccessRulesProtected) {
        throw 'The supplied credential DACL must be protected from parent inheritance.'
    }
    if (-not $AclObject.AreAccessRulesCanonical) {
        throw 'The supplied credential DACL is not in canonical ACE order.'
    }

    $fullPath = [System.IO.Path]::GetFullPath($LiteralPath)

    if ($ItemType -eq 'File') {
        if (-not [System.IO.File]::Exists($fullPath)) {
            throw "Cannot apply a private file DACL because the file does not exist: $fullPath"
        }

        $item = [System.IO.FileInfo]::new($fullPath)
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to apply a private credential DACL to a reparse-point file: $fullPath"
        }
        if ($AclObject -isnot [System.Security.AccessControl.FileSecurity]) {
            throw 'The supplied ACL object is not a FileSecurity descriptor.'
        }

        if ($PSVersionTable.PSEdition -eq 'Desktop') {
            # Windows PowerShell 5.1 / .NET Framework. FileInfo.SetAccessControl
            # persists only the security sections marked modified on FileSecurity.
            $item.SetAccessControl([System.Security.AccessControl.FileSecurity]$AclObject)
            return
        }

        # PowerShell 7+ / .NET. These are the supported extension APIs replacing the
        # .NET Framework FileInfo.SetAccessControl instance method.
        Add-Type -AssemblyName 'System.IO.FileSystem.AccessControl' -ErrorAction Stop
        $extensionsType = [System.Type]::GetType(
            'System.IO.FileSystemAclExtensions, System.IO.FileSystem.AccessControl',
            $true
        )
        $method = $extensionsType.GetMethod(
            'SetAccessControl',
            ([System.Reflection.BindingFlags]::Public -bor [System.Reflection.BindingFlags]::Static),
            $null,
            [type[]]@([System.IO.FileInfo], [System.Security.AccessControl.FileSecurity]),
            $null
        )
        if ($null -eq $method) {
            throw 'The .NET FileSystemAclExtensions.SetAccessControl(FileInfo, FileSecurity) API is unavailable.'
        }
        try {
            $method.Invoke($null, [object[]]@($item, [System.Security.AccessControl.FileSecurity]$AclObject)) | Out-Null
        }
        catch [System.Reflection.TargetInvocationException] {
            if ($null -ne $_.Exception.InnerException) {
                throw $_.Exception.InnerException
            }
            throw
        }
        return
    }

    if (-not [System.IO.Directory]::Exists($fullPath)) {
        throw "Cannot apply a private directory DACL because the directory does not exist: $fullPath"
    }

    $directory = [System.IO.DirectoryInfo]::new($fullPath)
    if (($directory.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "Refusing to apply a private credential DACL to a reparse-point directory: $fullPath"
    }
    if ($AclObject -isnot [System.Security.AccessControl.DirectorySecurity]) {
        throw 'The supplied ACL object is not a DirectorySecurity descriptor.'
    }

    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        $directory.SetAccessControl([System.Security.AccessControl.DirectorySecurity]$AclObject)
        return
    }

    Add-Type -AssemblyName 'System.IO.FileSystem.AccessControl' -ErrorAction Stop
    $extensionsType = [System.Type]::GetType(
        'System.IO.FileSystemAclExtensions, System.IO.FileSystem.AccessControl',
        $true
    )
    $method = $extensionsType.GetMethod(
        'SetAccessControl',
        ([System.Reflection.BindingFlags]::Public -bor [System.Reflection.BindingFlags]::Static),
        $null,
        [type[]]@([System.IO.DirectoryInfo], [System.Security.AccessControl.DirectorySecurity]),
        $null
    )
    if ($null -eq $method) {
        throw 'The .NET FileSystemAclExtensions.SetAccessControl(DirectoryInfo, DirectorySecurity) API is unavailable.'
    }
    try {
        $method.Invoke($null, [object[]]@($directory, [System.Security.AccessControl.DirectorySecurity]$AclObject)) | Out-Null
    }
    catch [System.Reflection.TargetInvocationException] {
        if ($null -ne $_.Exception.InnerException) {
            throw $_.Exception.InnerException
        }
        throw
    }
}

function Set-XacionaPrivateDirectoryAcl {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$LiteralPath)

    $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $systemSid = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $acl = [System.Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
        [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    $propagation = [System.Security.AccessControl.PropagationFlags]::None
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $userRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $currentSid, [System.Security.AccessControl.FileSystemRights]::FullControl,
        $inheritance, $propagation, $allow
    )
    $acl.AddAccessRule($userRule)
    if ($currentSid.Value -ne $systemSid.Value) {
        $systemRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $systemSid, [System.Security.AccessControl.FileSystemRights]::FullControl,
            $inheritance, $propagation, $allow
        )
        $acl.AddAccessRule($systemRule)
    }

    Set-XacionaFileSystemDaclOnly -LiteralPath $LiteralPath -ItemType Directory -AclObject $acl
}

function Get-XacionaPostgreSQLServiceCommandDetails {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$PathName)

    $binaryMatch = [regex]::Match($PathName, '(?i)(?:"(?<binary>[^"]*\\pg_ctl\.exe)"|(?<binary>[A-Z]:\\[^\s"]*\\pg_ctl\.exe))')
    $dataMatch = [regex]::Match($PathName, '(?i)(?:^|\s)-D\s+(?:"(?<quoted>[^"]+)"|(?<plain>[^\s]+))')
    $serviceMatch = [regex]::Match($PathName, '(?i)(?:^|\s)-N\s+(?:"(?<quoted>[^"]+)"|(?<plain>[^\s]+))')
    if (-not $binaryMatch.Success -or -not $dataMatch.Success) {
        throw 'PostgreSQL service command line does not contain a recognizable pg_ctl.exe path and -D data directory.'
    }
    $binaryPath = if ($binaryMatch.Groups['binary'].Success) { $binaryMatch.Groups['binary'].Value } else { $null }
    $dataPath = if ($dataMatch.Groups['quoted'].Success) { $dataMatch.Groups['quoted'].Value } else { $dataMatch.Groups['plain'].Value }
    $serviceInCommand = $null
    if ($serviceMatch.Success) {
        $serviceInCommand = if ($serviceMatch.Groups['quoted'].Success) { $serviceMatch.Groups['quoted'].Value } else { $serviceMatch.Groups['plain'].Value }
    }
    return [pscustomobject]@{
        PgCtlPath = [System.IO.Path]::GetFullPath($binaryPath)
        BinaryDirectory = [System.IO.Path]::GetDirectoryName([System.IO.Path]::GetFullPath($binaryPath))
        DataDirectory = [System.IO.Path]::GetFullPath($dataPath)
        ServiceName = $serviceInCommand
    }
}

function New-XacionaRandomPassword {
    [CmdletBinding()]
    param([ValidateRange(24, 128)][int]$RandomBytes = 48)

    $bytes = New-Object byte[] $RandomBytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $randomPart = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '!').Replace('/', '_')
    return ('Xa9!' + $randomPart)
}

function Set-XacionaPrivateFileAcl {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$LiteralPath)

    $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $systemSid = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $acl = [System.Security.AccessControl.FileSecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $userRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $currentSid, [System.Security.AccessControl.FileSystemRights]::FullControl, $allow
    )
    $acl.AddAccessRule($userRule)
    if ($currentSid.Value -ne $systemSid.Value) {
        $systemRule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $systemSid, [System.Security.AccessControl.FileSystemRights]::FullControl, $allow
        )
        $acl.AddAccessRule($systemRule)
    }

    Set-XacionaFileSystemDaclOnly -LiteralPath $LiteralPath -ItemType File -AclObject $acl
}

Export-ModuleMember -Function @(
    'Test-XacionaSupportedWindowsHost',
    'Get-XacionaSupportedWindowsHostProfile',
    'ConvertTo-XacionaPostgreSQLVersion',
    'Test-XacionaPostgreSQLVersion',
    'Get-XacionaPostgreSQLPortFromDataDirectory',
    'Get-XacionaTcpPortListeners',
    'Test-XacionaTcpPortListener',
    'Assert-XacionaInstallerManifest',
    'Get-XacionaSidecarChecksum',
    'Test-XacionaAuthenticodeSignature',
    'Set-XacionaPrivateDirectoryAcl',
    'Get-XacionaPostgreSQLServiceCommandDetails',
    'New-XacionaRandomPassword',
    'Set-XacionaPrivateFileAcl'
)
