[CmdletBinding()]
param(
    [switch]$InstallDevDependencies,
    [switch]$RuntimeOnly,
    [switch]$AsJson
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


function Write-XacionaBootstrapStage {
    param([string]$Message)
    Write-Host $Message -ForegroundColor Cyan
}

function Test-XacionaDependencyHealth {
    param(
        [Parameter(Mandatory)][string]$PythonPath,
        [switch]$IncludeDevDependencies
    )

    $importProbe = @'
import fastapi, uvicorn, websockets, argon2, cryptography, zeroconf, qrcode, psutil, psycopg, psycopg_pool
from qrcode.image.svg import SvgPathImage
'@
    if ($IncludeDevDependencies) { $importProbe += "`nimport httpx, pytest`n" }
    & $PythonPath -c $importProbe 2>$null
    if ($LASTEXITCODE -ne 0) { return $false }
    & $PythonPath -m pip check --disable-pip-version-check 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$requirementsPath = Join-Path $projectRoot 'requirements.txt'
$devRequirementsPath = Join-Path $projectRoot 'requirements-dev.txt'
$venvPath = Join-Path $projectRoot '.venv'
$venvPython = Join-Path $venvPath 'Scripts\python.exe'
$pythonResolver = Join-Path $PSScriptRoot 'ensure-python.ps1'
$pythonModule = Join-Path $PSScriptRoot 'Xaciona.PythonBootstrap.psm1'

if ($env:OS -ne 'Windows_NT') {
    throw 'bootstrap-xaciona.ps1 is the Windows launcher bootstrap. Use start.sh on Linux/macOS.'
}

# Fail before installing dependencies or requesting elevation when the required
# PostgreSQL transport configuration is absent. Do not change the shared server.
if (-not $RuntimeOnly -and $env:XACIONA_SKIP_POSTGRESQL_SETUP -ne '1' -and (
    $env:XACIONA_DB_SSL_MODE -ne 'verify-full' -or
    [string]::IsNullOrWhiteSpace($env:XACIONA_DB_SSL_ROOT_CERT) -or
    -not [System.IO.Path]::IsPathRooted($env:XACIONA_DB_SSL_ROOT_CERT) -or
    -not (Test-Path -LiteralPath $env:XACIONA_DB_SSL_ROOT_CERT -PathType Leaf)
)) {
    Write-Host 'PostgreSQL setup cannot continue. Configure XACIONA_DB_SSL_MODE=verify-full and XACIONA_DB_SSL_ROOT_CERT with the absolute path to the approved CA.' -ForegroundColor Red
    Write-Host 'The server certificate must be valid for 127.0.0.1. No PostgreSQL service or database changes were made.'
    exit 1
}
if (-not (Test-Path -LiteralPath $requirementsPath -PathType Leaf)) {
    throw "The XACIONA runtime requirements file is missing: $requirementsPath"
}
if ($InstallDevDependencies -and -not (Test-Path -LiteralPath $devRequirementsPath -PathType Leaf)) {
    throw "The XACIONA development requirements file is missing: $devRequirementsPath"
}
Import-Module -Name $pythonModule -Force -ErrorAction Stop

Write-Host ''
Write-Host '============================================' -ForegroundColor DarkCyan
Write-Host '          XACIONA ONE-CLICK SETUP' -ForegroundColor Cyan
Write-Host '============================================' -ForegroundColor DarkCyan

Write-XacionaBootstrapStage 'Checking the Python runtime...'
$pythonResult = & $pythonResolver
if ($null -eq $pythonResult -or -not $pythonResult.PythonPath) {
    throw 'The Python runtime manager returned no verified interpreter path.'
}
$basePython = [string]$pythonResult.PythonPath
$baseInfo = Get-XacionaPythonInterpreterInfo -CommandPath $basePython
if (-not $baseInfo.Compatible) {
    throw 'The selected base Python runtime is not a supported 64-bit CPython version.'
}
Write-Host ("      CPython {0} ready." -f $baseInfo.Version) -ForegroundColor Green

Write-XacionaBootstrapStage 'Checking the isolated XACIONA virtual environment...'
if (Test-Path -LiteralPath $venvPath) {
    $venvItem = Get-Item -LiteralPath $venvPath -Force
    if (-not $venvItem.PSIsContainer -or (($venvItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw 'The existing .venv path is not a normal directory. XACIONA will not replace it.'
    }
}
$venvReady = $false
$venvInfo = $null
if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
    try {
        $existingVenvInfo = Get-XacionaPythonInterpreterInfo -CommandPath $venvPython
        if ($existingVenvInfo.Compatible) {
            $venvReady = $true
            $venvInfo = $existingVenvInfo
            Write-Host ("      Existing virtual environment CPython {0} is compatible." -f $existingVenvInfo.Version) -ForegroundColor Green
        }
    }
    catch { $venvReady = $false }
}
if (-not $venvReady) {
    if (Test-Path -LiteralPath $venvPath) {
        $backupRoot = Join-Path $env:LOCALAPPDATA 'XACIONA\Backups'
        New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null
        $backupPath = Join-Path $backupRoot ('.venv-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N'))
        Move-Item -LiteralPath $venvPath -Destination $backupPath
        Write-Host ("      Previous incompatible virtual environment preserved at: {0}" -f $backupPath) -ForegroundColor Yellow
    }
    & $basePython -m venv $venvPath
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        throw 'Could not create the isolated XACIONA virtual environment.'
    }
    $venvInfo = Get-XacionaPythonInterpreterInfo -CommandPath $venvPython
    if (-not $venvInfo.Compatible) {
        throw 'The newly created XACIONA virtual environment failed its Python compatibility check.'
    }
    Write-Host '      Virtual environment created.' -ForegroundColor Green
}

Write-XacionaBootstrapStage 'Checking application dependencies...'
$requirementsHash = (Get-FileHash -LiteralPath $requirementsPath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($InstallDevDependencies) {
    $devHash = (Get-FileHash -LiteralPath $devRequirementsPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hashBytes = $sha256.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($requirementsHash + ':' + $devHash))
        $requirementsHash = [BitConverter]::ToString($hashBytes).Replace('-', '').ToLowerInvariant()
    }
    finally { $sha256.Dispose() }
}
$markerPath = Join-Path $venvPath '.xaciona-dependencies.json'
$markerMatches = $false
if (Test-Path -LiteralPath $markerPath -PathType Leaf) {
    $markerItem = Get-Item -LiteralPath $markerPath -Force
    if (($markerItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'The XACIONA dependency marker must not be a reparse point.'
    }
    try {
        $marker = Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        $markerMatches = ([string]$marker.requirements_sha256 -eq $requirementsHash -and
            [string]$marker.python_minor -eq $venvInfo.Version.Substring(0, 4))
    }
    catch { $markerMatches = $false }
}
$dependenciesHealthy = $false
if ($markerMatches) {
    $dependenciesHealthy = Test-XacionaDependencyHealth -PythonPath $venvPython -IncludeDevDependencies:$InstallDevDependencies
}
if (-not $markerMatches -or -not $dependenciesHealthy) {
    if ($InstallDevDependencies) {
        Write-Host '      Installing runtime and development dependencies...' -ForegroundColor Yellow
        & $venvPython -m pip install --disable-pip-version-check --no-input -r $devRequirementsPath
    }
    else {
        Write-Host '      Installing missing or changed runtime dependencies...' -ForegroundColor Yellow
        & $venvPython -m pip install --disable-pip-version-check --no-input -r $requirementsPath
    }
    if ($LASTEXITCODE -ne 0) {
        throw 'Python dependency installation failed. Check the network connection and rerun start.bat; the incomplete dependency marker was not written.'
    }
    if (-not (Test-XacionaDependencyHealth -PythonPath $venvPython -IncludeDevDependencies:$InstallDevDependencies)) {
        throw 'Python dependencies were installed but failed import or pip consistency checks.'
    }
    $markerObject = [pscustomobject]@{
        schema_version = 1
        requirements_sha256 = $requirementsHash
        python_minor = $venvInfo.Version.Substring(0, 4)
        verified_at_utc = [DateTime]::UtcNow.ToString('o')
        development_dependencies = [bool]$InstallDevDependencies
    }
    $markerTemp = $markerPath + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $markerObject | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $markerTemp -Encoding UTF8
        Move-Item -LiteralPath $markerTemp -Destination $markerPath -Force
    }
    finally {
        if (Test-Path -LiteralPath $markerTemp) { Remove-Item -LiteralPath $markerTemp -Force -ErrorAction SilentlyContinue }
    }
    Write-Host '      Application dependencies installed and verified.' -ForegroundColor Green
}
else {
    Write-Host '      Dependencies are current; installation skipped.' -ForegroundColor Green
}

if ($RuntimeOnly) {
    # Native provisioning is performed by the private-cluster manager. Never
    # invoke the legacy system-service installer from this path.
    $result = [pscustomobject]@{ Status = 'RuntimeReady'; PythonPath = $venvPython }
    if ($AsJson) { $result | ConvertTo-Json } else { $result }
    exit 0
}

if ($env:XACIONA_SKIP_POSTGRESQL_SETUP -ne '1' -or $env:XACIONA_DB_BACKEND -ne 'sqlite') {
    throw 'Use start.bat to provision private PostgreSQL, or start.bat --sqlite-only for legacy mode.'
}
Write-XacionaBootstrapStage 'Legacy SQLite mode explicitly selected.'
$result = [pscustomobject]@{
    Status = 'Ready'
    ProjectRoot = $projectRoot
    PythonPath = $venvPython
    PythonVersion = $venvInfo.Version
    Dependencies = 'Verified'
    ActiveDatabaseBackend = 'sqlite'
}
if ($AsJson) { $result | ConvertTo-Json -Depth 4 } else { $result }
