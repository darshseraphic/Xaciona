Set-StrictMode -Version Latest

$script:ExpectedPythonVersion = '3.14.11'
$script:ExpectedPythonFilename = 'python-3.14.11-amd64.exe'
$script:ExpectedPythonUrl = 'https://www.python.org/ftp/python/3.14.11/python-3.14.11-amd64.exe'
$script:ExpectedPythonSha256 = '6151191bc5710e215e92edd214056313415330105e563c8028b78054539dabae'
$script:ExpectedPythonSigner = 'Python Software Foundation'

function Assert-XacionaPythonInstallerManifest {
    [CmdletBinding()]
    param([Parameter(Mandatory)][object]$Manifest)

    if ([int]$Manifest.schema_version -ne 1 -or
        [string]$Manifest.product -ne 'CPython' -or
        [string]$Manifest.platform -ne 'windows-x64' -or
        [string]$Manifest.release.version -ne $script:ExpectedPythonVersion) {
        throw 'The CPython installer manifest does not match the approved XACIONA runtime policy.'
    }
    if ([string]$Manifest.installer.filename -ne $script:ExpectedPythonFilename -or
        [string]$Manifest.installer.download_url -cne $script:ExpectedPythonUrl -or
        [string]$Manifest.installer.sha256 -ine $script:ExpectedPythonSha256 -or
        [string]$Manifest.installer.authenticode.expected_signer_simple_name -cne $script:ExpectedPythonSigner -or
        -not [bool]$Manifest.installer.authenticode.required) {
        throw 'The CPython installer URL, filename, SHA-256, or Authenticode publisher differs from the pinned XACIONA values.'
    }
    $uri = [uri][string]$Manifest.installer.download_url
    if ($uri.Scheme -ne 'https' -or $uri.Host -cne 'www.python.org' -or $uri.Port -ne 443 -or
        $uri.AbsolutePath -cne '/ftp/python/3.14.11/python-3.14.11-amd64.exe') {
        throw 'The CPython installer must be retrieved from the exact approved python.org HTTPS endpoint.'
    }
    if ([string]$Manifest.installer.sha256 -notmatch '^[A-Fa-f0-9]{64}$') {
        throw 'The CPython installer SHA-256 value is malformed.'
    }
    if ([int64]$Manifest.installer.maximum_download_bytes -lt 20000000 -or
        [int64]$Manifest.installer.maximum_download_bytes -gt 104857600) {
        throw 'The CPython installer download-size limit is outside the approved range.'
    }
    return $true
}

function Get-XacionaPythonVersionFromText {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$VersionText)

    $match = [regex]::Match($VersionText, '(?<!\d)(?<version>\d+\.\d+\.\d+)(?!\d)')
    if (-not $match.Success) {
        throw "Could not parse a CPython version from '$VersionText'."
    }
    return [version]$match.Groups['version'].Value
}

function Test-XacionaPythonVersionSupported {
    [CmdletBinding()]
    param([Parameter(Mandatory)][version]$Version)
    return ($Version -ge [version]'3.10.0' -and $Version -lt [version]'3.15.0')
}

function Get-XacionaPythonInterpreterInfo {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$CommandPath,
        [string[]]$PrefixArguments = @()
    )

    if (-not (Test-Path -LiteralPath $CommandPath -PathType Leaf)) {
        throw "Python executable was not found: $CommandPath"
    }
    # Windows PowerShell 5.1 uses legacy native-argument quoting. Passing a
    # Python -c expression containing embedded double quotes can strip those
    # quotes before Python receives the code, producing a SyntaxError and
    # falsely making a working interpreter look incompatible. Execute a
    # short, uniquely named script file instead; only the file path crosses
    # the native-command boundary.
    $probe = @'
import json
import struct
import sys
import pip
import venv

info = {
    "executable": sys.executable,
    "version": ".".join(str(part) for part in sys.version_info[:3]),
    "bits": struct.calcsize("P") * 8,
    "implementation": sys.implementation.name,
}
print(json.dumps(info, separators=(",", ":")))
'@
    $probePath = Join-Path ([System.IO.Path]::GetTempPath()) (
        'xaciona-python-probe-' + [guid]::NewGuid().ToString('N') + '.py'
    )
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    try {
        [System.IO.File]::WriteAllText($probePath, $probe, $utf8NoBom)
        $output = @(& $CommandPath @PrefixArguments -I $probePath 2>$null)
        $exitCode = $LASTEXITCODE
    }
    finally {
        if (Test-Path -LiteralPath $probePath -PathType Leaf) {
            Remove-Item -LiteralPath $probePath -Force -ErrorAction SilentlyContinue
        }
    }
    if ($exitCode -ne 0 -or $output.Count -eq 0) {
        throw "The Python executable could not run the XACIONA compatibility probe: $CommandPath"
    }
    $jsonLine = [string]($output | Select-Object -Last 1)
    try {
        $info = $jsonLine | ConvertFrom-Json -ErrorAction Stop
        $version = Get-XacionaPythonVersionFromText -VersionText ([string]$info.version)
        $reportedExecutable = [System.IO.Path]::GetFullPath([string]$info.executable)
        if ($reportedExecutable -match '(?i)\\WindowsApps\\' -or
            -not (Test-Path -LiteralPath $reportedExecutable -PathType Leaf)) {
            throw 'The discovered Python interpreter resolves to a Windows Store alias or a missing executable.'
        }
        $reportedItem = Get-Item -LiteralPath $reportedExecutable -Force
        if (($reportedItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'The discovered Python interpreter executable must not be a reparse point.'
        }
    }
    catch {
        throw "The Python executable returned invalid compatibility metadata: $CommandPath"
    }
    return [pscustomobject]@{
        Executable = $reportedExecutable
        Version = $version.ToString()
        VersionObject = $version
        Bits = [int]$info.bits
        Implementation = [string]$info.implementation
        Compatible = ($info.implementation -eq 'cpython' -and [int]$info.bits -eq 64 -and (Test-XacionaPythonVersionSupported -Version $version))
    }
}

Export-ModuleMember -Function @(
    'Assert-XacionaPythonInstallerManifest',
    'Get-XacionaPythonVersionFromText',
    'Test-XacionaPythonVersionSupported',
    'Get-XacionaPythonInterpreterInfo'
)
