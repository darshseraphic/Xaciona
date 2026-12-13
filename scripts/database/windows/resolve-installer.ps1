[CmdletBinding()]
param(
    [string]$ManifestPath = '',
    [switch]$AsJson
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

function Invoke-VerifiedEdBRequest {
    param(
        [Parameter(Mandatory)][uri]$Uri,
        [string]$OutFile,
        [ValidateRange(1, 1073741824)][int64]$MaximumBytes = 4096
    )
    if ($Uri.Scheme -ne 'https' -or $Uri.Host -ne 'get.enterprisedb.com') {
        throw 'Refusing a download URL outside the approved EDB HTTPS host.'
    }
    if ($PSVersionTable.PSVersion.Major -le 5) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    }

    $request = [System.Net.HttpWebRequest]::Create($Uri)
    $request.Method = 'GET'
    $request.UserAgent = 'XACIONA-PostgreSQL-Provisioner/1.0'
    $request.Accept = 'application/octet-stream, text/plain'
    $request.AllowAutoRedirect = $false
    $request.Timeout = 600000
    $request.ReadWriteTimeout = 600000
    $response = $null
    $sourceStream = $null
    $destinationStream = $null
    $memoryStream = $null
    $totalBytes = [int64]0
    try {
        $response = $request.GetResponse()
        if ([int]$response.StatusCode -lt 200 -or [int]$response.StatusCode -ge 300) {
            throw "EDB returned an unexpected HTTP status: $([int]$response.StatusCode)."
        }
        $finalUri = [uri]$response.ResponseUri
        if ($finalUri.Scheme -ne 'https' -or $finalUri.Host -ne 'get.enterprisedb.com') {
            throw "EDB download redirected to an unapproved host: $($finalUri.Host)."
        }
        if ($response.ContentLength -gt $MaximumBytes) {
            throw 'EDB response Content-Length exceeds the configured download limit.'
        }

        $sourceStream = $response.GetResponseStream()
        if ($OutFile) {
            $destinationStream = [System.IO.File]::Open(
                $OutFile,
                [System.IO.FileMode]::CreateNew,
                [System.IO.FileAccess]::Write,
                [System.IO.FileShare]::None
            )
        }
        else {
            $memoryStream = [System.IO.MemoryStream]::new()
            $destinationStream = $memoryStream
        }

        $buffer = New-Object byte[] 65536
        while (($read = $sourceStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
            $totalBytes += $read
            if ($totalBytes -gt $MaximumBytes) {
                throw 'EDB response exceeded the configured download limit while streaming.'
            }
            $destinationStream.Write($buffer, 0, $read)
        }
        $destinationStream.Flush()

        $content = $null
        if (-not $OutFile) {
            $content = [System.Text.Encoding]::UTF8.GetString($memoryStream.ToArray()).TrimStart([char]0xFEFF)
        }
        return [pscustomobject]@{
            Content = $content
            FinalUri = $finalUri.AbsoluteUri
            BytesReceived = $totalBytes
        }
    }
    finally {
        if ($sourceStream) { $sourceStream.Dispose() }
        if ($destinationStream -and -not $memoryStream) { $destinationStream.Dispose() }
        if ($memoryStream) { $memoryStream.Dispose() }
        if ($response) { $response.Close() }
    }
}

if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
    throw 'The pinned PostgreSQL installer is available only for 64-bit Windows.'
}
$hostProfile = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaSupportedWindowsHostProfile'
$manifestFullPath = [System.IO.Path]::GetFullPath($ManifestPath)
if (-not (Test-Path -LiteralPath $manifestFullPath -PathType Leaf)) {
    throw "PostgreSQL installer manifest was not found: $manifestFullPath"
}
$manifest = Get-Content -LiteralPath $manifestFullPath -Raw -Encoding UTF8 | ConvertFrom-Json
Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Assert-XacionaInstallerManifest' -ArgumentTable @{ Manifest = $manifest } | Out-Null

$installer = $manifest.installer
$expectedHash = ([string]$installer.sha256).ToLowerInvariant()
$filename = [string]$installer.filename
$maximumBytes = [int64]$installer.maximum_download_bytes
$downloadUri = [uri]$installer.download_url
$checksumUri = [uri]$installer.checksum_url

if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'LOCALAPPDATA is not available; cannot create a per-user protected installer cache.'
}
$cacheFullPath = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'XACIONA\InstallerCache'))
New-Item -ItemType Directory -Path $cacheFullPath -Force | Out-Null
$cacheDirectoryItem = Get-Item -LiteralPath $cacheFullPath -Force
if (($cacheDirectoryItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
    throw 'The installer cache directory must not be a junction, symlink, or other reparse point.'
}
Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Set-XacionaPrivateDirectoryAcl' -ArgumentTable @{ LiteralPath = $cacheFullPath } | Out-Null
$targetPath = [System.IO.Path]::GetFullPath((Join-Path $cacheFullPath $filename))
if (-not $targetPath.StartsWith($cacheFullPath.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Resolved installer cache path escaped the configured cache directory.'
}

Write-Host 'Checking the official EDB checksum sidecar...'
$checksumResponse = Invoke-VerifiedEdBRequest -Uri $checksumUri -MaximumBytes 4096
$publisherHash = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Get-XacionaSidecarChecksum' -ArgumentTable @{ ChecksumText = [string]$checksumResponse.Content; ExpectedFilename = $filename }
if ($publisherHash -ne $expectedHash) {
    throw 'The publisher checksum sidecar differs from the checksum pinned in XACIONA. Update the reviewed installer manifest before continuing.'
}

$signerSubject = $null
$alreadyCached = $false
if (Test-Path -LiteralPath $targetPath) {
    $existing = Get-Item -LiteralPath $targetPath -Force
    $isReparsePoint = (($existing.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    if ($existing.PSIsContainer -or $isReparsePoint) {
        Remove-Item -LiteralPath $targetPath -Force
    }
    elseif ($existing.Length -le $maximumBytes) {
        $existingHash = (Get-FileHash -LiteralPath $targetPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($existingHash -eq $expectedHash) {
            try {
                $signerSubject = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Test-XacionaAuthenticodeSignature' -ArgumentTable @{ `
                    LiteralPath = $targetPath; `
                    ExpectedSignerSimpleName = [string]$installer.authenticode.expected_signer_simple_name `
                }
                $alreadyCached = $true
            }
            catch {
                $alreadyCached = $false
            }
        }
    }
    if (-not $alreadyCached) {
        Remove-Item -LiteralPath $targetPath -Force
    }
}

if (-not $alreadyCached) {
    $partialPath = Join-Path $cacheFullPath ('.' + $filename + '.' + [guid]::NewGuid().ToString('N') + '.partial')
    try {
        Write-Host 'Downloading the pinned EDB PostgreSQL installer...'
        $downloadResponse = Invoke-VerifiedEdBRequest -Uri $downloadUri -OutFile $partialPath -MaximumBytes $maximumBytes
        $downloadedFile = Get-Item -LiteralPath $partialPath
        if ($downloadedFile.Length -le 0 -or $downloadedFile.Length -gt $maximumBytes) {
            throw 'Downloaded installer size is empty or exceeds the manifest safety limit.'
        }

        $actualHash = (Get-FileHash -LiteralPath $partialPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw 'Downloaded installer SHA-256 does not match the pinned XACIONA manifest.'
        }
        $signerSubject = Invoke-XacionaModuleFunction -Module $script:XacionaProvisioningModule -FunctionName 'Test-XacionaAuthenticodeSignature' -ArgumentTable @{ `
            LiteralPath = $partialPath; `
            ExpectedSignerSimpleName = [string]$installer.authenticode.expected_signer_simple_name `
        }
        Move-Item -LiteralPath $partialPath -Destination $targetPath -Force
    }
    finally {
        if (Test-Path -LiteralPath $partialPath -PathType Leaf) {
            Remove-Item -LiteralPath $partialPath -Force -ErrorAction SilentlyContinue
        }
    }
}

$result = [pscustomobject]@{
    Status = 'Verified'
    Product = 'PostgreSQL'
    Version = [string]$manifest.release.version
    PackagingRevision = [int]$manifest.release.packaging_revision
    Platform = [string]$manifest.platform
    Host = $hostProfile
    InstallerPath = $targetPath
    Sha256 = $expectedHash
    AuthenticodeSigner = $signerSubject
    AlreadyCached = $alreadyCached
    Executed = $false
    VerifiedAtUtc = [DateTime]::UtcNow.ToString('o')
}
if ($AsJson) {
    $result | ConvertTo-Json -Depth 5
}
else {
    Write-Host 'SHA-256 and Authenticode signature verified. The installer has NOT been executed.'
    $result
}
