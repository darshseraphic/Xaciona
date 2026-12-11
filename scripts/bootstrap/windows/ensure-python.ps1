[CmdletBinding()]
param(
    [string]$ManifestPath = (Join-Path $PSScriptRoot '..\common\python-installer-manifest.json'),
    [switch]$AsJson
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Load the built-in utility module explicitly. Startup is launched with -NoProfile,
# and must not depend on implicit module auto-loading for Get-FileHash.
$utilityModuleManifest = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1'
if (-not (Test-Path -LiteralPath $utilityModuleManifest -PathType Leaf)) {
    throw "The built-in PowerShell utility module was not found: $utilityModuleManifest"
}
Import-Module -Name $utilityModuleManifest -Force -ErrorAction Stop
if (-not (Get-Command -Name Get-FileHash -ErrorAction SilentlyContinue)) {
    throw 'The built-in Microsoft.PowerShell.Utility module did not provide Get-FileHash.'
}

# Load the built-in security module explicitly for Authenticode verification.
$securityModuleManifest = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1'
if (-not (Test-Path -LiteralPath $securityModuleManifest -PathType Leaf)) {
    throw "The built-in PowerShell security module was not found: $securityModuleManifest"
}
Import-Module -Name $securityModuleManifest -Force -ErrorAction Stop
if (-not (Get-Command -Name Get-AuthenticodeSignature -ErrorAction SilentlyContinue)) {
    throw 'The built-in Microsoft.PowerShell.Security module did not provide Get-AuthenticodeSignature.'
}


$modulePath = Join-Path $PSScriptRoot 'Xaciona.PythonBootstrap.psm1'
Import-Module -Name $modulePath -Force -ErrorAction Stop

function Write-XacionaPythonStage {
    param([int]$Number, [string]$Text)
    Write-Host (('[{0}/4] {1}' -f $Number, $Text)) -ForegroundColor Cyan
}

function Get-XacionaPythonCandidate {
    param([string]$CommandPath, [string[]]$PrefixArguments = @())
    try {
        if ([string]::IsNullOrWhiteSpace($CommandPath) -or $CommandPath -match '(?i)\\WindowsApps\\') {
            return $null
        }
        if (-not (Test-Path -LiteralPath $CommandPath -PathType Leaf)) {
            return $null
        }
        $candidateItem = Get-Item -LiteralPath $CommandPath -Force
        if (($candidateItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            return $null
        }
        $info = Get-XacionaPythonInterpreterInfo -CommandPath $CommandPath -PrefixArguments $PrefixArguments
        if ($info.Compatible) { return $info }
    }
    catch { }
    return $null
}

if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
    throw 'The XACIONA managed Python bootstrap currently supports 64-bit Windows only.'
}
$processor = Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1
if ($null -eq $processor -or [int]$processor.Architecture -ne 9) {
    throw 'The XACIONA managed Python bootstrap currently supports AMD64/x64 Windows only.'
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'LOCALAPPDATA is unavailable; XACIONA cannot create a per-user Python runtime.'
}

$manifestFullPath = [System.IO.Path]::GetFullPath($ManifestPath)
if (-not (Test-Path -LiteralPath $manifestFullPath -PathType Leaf)) {
    throw "The pinned CPython installer manifest is missing: $manifestFullPath"
}
$manifest = Get-Content -LiteralPath $manifestFullPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
[void](Assert-XacionaPythonInstallerManifest -Manifest $manifest)

Write-XacionaPythonStage 1 'Checking for an existing compatible 64-bit CPython runtime...'
$candidate = $null
$pyCommand = Get-Command 'py.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($pyCommand) {
    foreach ($tag in @('3.14', '3.13', '3.12', '3.11', '3.10')) {
        $candidate = Get-XacionaPythonCandidate -CommandPath $pyCommand.Source -PrefixArguments @('-' + $tag)
        if ($candidate) { break }
    }
}
if (-not $candidate) {
    $pythonCommands = @(Get-Command 'python.exe' -All -ErrorAction SilentlyContinue)
    foreach ($command in $pythonCommands) {
        $candidate = Get-XacionaPythonCandidate -CommandPath $command.Source
        if ($candidate) { break }
    }
}

# An existing project venv is itself a usable CPython runtime. Reusing it
# avoids reinstalling Python when PATH/launcher discovery is unavailable.
if (-not $candidate) {
    $projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
    $projectVenvPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
    $candidate = Get-XacionaPythonCandidate -CommandPath $projectVenvPython
}

# Also inspect the standard per-user and machine-wide python.org install
# locations. Python may be installed correctly without its directory being
# present on PATH and without the Python Launcher being registered on PATH.
if (-not $candidate) {
    $knownPythonPaths = @()
    $pythonInstallTags = @('Python314', 'Python313', 'Python312', 'Python311', 'Python310')
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        foreach ($tag in $pythonInstallTags) {
            $knownPythonPaths += Join-Path $env:LOCALAPPDATA (Join-Path ('Programs\Python\' + $tag) 'python.exe')
        }
        $knownPythonPaths += Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher\py.exe'
    }
    foreach ($programFilesRoot in @(
        $env:ProgramFiles,
        [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
    )) {
        if (-not [string]::IsNullOrWhiteSpace($programFilesRoot)) {
            foreach ($tag in $pythonInstallTags) {
                $knownPythonPaths += Join-Path $programFilesRoot (Join-Path $tag 'python.exe')
            }
        }
    }
    foreach ($knownPath in ($knownPythonPaths | Select-Object -Unique)) {
        if ((Split-Path -Leaf $knownPath) -ieq 'py.exe') {
            foreach ($tag in @('3.14', '3.13', '3.12', '3.11', '3.10')) {
                $candidate = Get-XacionaPythonCandidate -CommandPath $knownPath -PrefixArguments @('-' + $tag)
                if ($candidate) { break }
            }
        }
        else {
            $candidate = Get-XacionaPythonCandidate -CommandPath $knownPath
        }
        if ($candidate) { break }
    }
}

$managedRoot = Join-Path $env:LOCALAPPDATA 'XACIONA\Runtime\Python\3.14.11'
$managedPython = Join-Path $managedRoot 'python.exe'
if ($candidate) {
    Write-Host ("      Reusing CPython {0} ({1}-bit)." -f $candidate.Version, $candidate.Bits) -ForegroundColor Green
    $result = [pscustomobject]@{
        Status = 'ExistingRuntimeReused'
        PythonPath = $candidate.Executable
        Version = $candidate.Version
        Source = 'ExistingCompatibleRuntime'
        InstalledByXaciona = $false
    }
}
else {
    Write-XacionaPythonStage 2 'No compatible Python was found; preparing the pinned official installer...'
    if (Test-Path -LiteralPath $managedPython -PathType Leaf) {
        $managedRootItem = Get-Item -LiteralPath $managedRoot -Force
        if (($managedRootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'The XACIONA-managed Python target directory must not be a reparse point.'
        }
        $managedPythonItem = Get-Item -LiteralPath $managedPython -Force
        if (($managedPythonItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'The XACIONA-managed Python executable must not be a reparse point.'
        }
        $managedInfo = Get-XacionaPythonInterpreterInfo -CommandPath $managedPython
        if (-not $managedInfo.Compatible -or $managedInfo.Version -ne '3.14.11') {
            throw 'The XACIONA-managed Python directory exists but contains an unexpected runtime. It will not be overwritten automatically.'
        }
        $result = [pscustomobject]@{
            Status = 'ManagedRuntimeReused'
            PythonPath = $managedInfo.Executable
            Version = $managedInfo.Version
            Source = 'XacionaManagedRuntime'
            InstalledByXaciona = $true
        }
    }
    else {
        $cacheRoot = Join-Path $env:LOCALAPPDATA 'XACIONA\InstallerCache'
        New-Item -ItemType Directory -Path $cacheRoot -Force | Out-Null
        $cacheItem = Get-Item -LiteralPath $cacheRoot -Force
        if (($cacheItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'The XACIONA runtime installer cache must not be a reparse point.'
        }
        $installerPath = Join-Path $cacheRoot ([string]$manifest.installer.filename)
        $expectedHash = ([string]$manifest.installer.sha256).ToLowerInvariant()
        $cachedValid = $false
        if (Test-Path -LiteralPath $installerPath -PathType Leaf) {
            $cacheFile = Get-Item -LiteralPath $installerPath -Force
            if (($cacheFile.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'The cached CPython installer must not be a reparse point.'
            }
            if ($cacheFile.Length -gt 0 -and $cacheFile.Length -le [int64]$manifest.installer.maximum_download_bytes -and
                (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant() -eq $expectedHash) {
                $signature = Get-AuthenticodeSignature -LiteralPath $installerPath
                if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Subject -like 'CN=Python Software Foundation,*') {
                    $cachedValid = $true
                }
            }
        }
        if (-not $cachedValid) {
            if (Test-Path -LiteralPath $installerPath) {
                Remove-Item -LiteralPath $installerPath -Force
            }
            $partialPath = Join-Path $cacheRoot ('.' + [string]$manifest.installer.filename + '.' + [guid]::NewGuid().ToString('N') + '.partial')
            try {
                Write-Host '      Downloading CPython from python.org...'
                [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
                Invoke-WebRequest -Uri ([string]$manifest.installer.download_url) -OutFile $partialPath `
                    -UseBasicParsing -MaximumRedirection 0 -ErrorAction Stop
                $downloaded = Get-Item -LiteralPath $partialPath
                if ($downloaded.Length -le 0 -or $downloaded.Length -gt [int64]$manifest.installer.maximum_download_bytes) {
                    throw 'The CPython installer download size is empty or exceeds the approved limit.'
                }
                $actualHash = (Get-FileHash -LiteralPath $partialPath -Algorithm SHA256).Hash.ToLowerInvariant()
                if ($actualHash -ne $expectedHash) {
                    throw 'The downloaded CPython installer SHA-256 does not match the pinned manifest.'
                }
                $signature = Get-AuthenticodeSignature -LiteralPath $partialPath
                if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike 'CN=Python Software Foundation,*') {
                    throw 'The CPython installer Authenticode signature is invalid or is not issued to the Python Software Foundation.'
                }
                Move-Item -LiteralPath $partialPath -Destination $installerPath -Force
            }
            finally {
                if (Test-Path -LiteralPath $partialPath -PathType Leaf) {
                    Remove-Item -LiteralPath $partialPath -Force -ErrorAction SilentlyContinue
                }
            }
        }
        Write-XacionaPythonStage 3 'Verifying and installing the per-user Python runtime...'
        if (Test-Path -LiteralPath $managedRoot) {
            throw 'The XACIONA-managed Python target directory already exists but has no verified interpreter. It will not be overwritten automatically.'
        }
        New-Item -ItemType Directory -Path (Split-Path -Parent $managedRoot) -Force | Out-Null
        $targetPath = $managedRoot
        $logDirectory = Join-Path $env:LOCALAPPDATA 'XACIONA\Logs'
        New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
        $installerLog = Join-Path $logDirectory 'python-3.14.11-install.log'
        $argumentLine = '/quiet /log "{0}" InstallAllUsers=0 TargetDir="{1}" Include_launcher=0 Include_pip=1 Include_test=0 Include_doc=0 Include_tcltk=0 PrependPath=0 Shortcuts=0' -f $installerLog, $targetPath
        $installer = Start-Process -FilePath $installerPath -ArgumentList $argumentLine -Wait -PassThru -ErrorAction Stop
        if ($installer.ExitCode -ne 0) {
            throw ("The Python installer returned exit code {0}. See the Windows installer log for details." -f $installer.ExitCode)
        }
        if (-not (Test-Path -LiteralPath $managedPython -PathType Leaf)) {
            throw 'The Python installer completed but did not create the expected python.exe.'
        }
        $managedInfo = Get-XacionaPythonInterpreterInfo -CommandPath $managedPython
        if (-not $managedInfo.Compatible -or $managedInfo.Version -ne '3.14.11') {
            throw 'The installed CPython runtime did not pass version and architecture verification.'
        }
        $result = [pscustomobject]@{
            Status = 'Installed'
            PythonPath = $managedInfo.Executable
            Version = $managedInfo.Version
            Source = 'OfficialPython.orgInstaller'
            InstalledByXaciona = $true
        }
    }
}

Write-XacionaPythonStage 4 'Python runtime is ready.'
if ($AsJson) { $result | ConvertTo-Json -Depth 4 } else { $result }
