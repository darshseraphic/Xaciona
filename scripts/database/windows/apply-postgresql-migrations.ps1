[CmdletBinding()]
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string]$PythonPath = "",
    [ValidateSet('127.0.0.1', '::1')][string]$HostName = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$Database = 'xaciona'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$resolvedRoot = [System.IO.Path]::GetFullPath($ProjectRoot)
$credentialManifest = Join-Path $resolvedRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
if (-not (Test-Path -LiteralPath $credentialManifest -PathType Leaf)) {
    throw "XACIONA credential module not found: $credentialManifest"
}
if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    $PythonPath = Join-Path $resolvedRoot '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw "Project virtual-environment Python was not found: $PythonPath"
}

$credentialModule = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
$migratorCredential = $null
$envNames = @(
    'XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT',
    'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD', 'PYTHONPATH'
)
$previousValues = @{}
foreach ($name in $envNames) {
    $previousValues[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

try {
    $migratorCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $env:XACIONA_DB_BACKEND = 'postgresql'
    $env:XACIONA_DB_HOST = $HostName
    $env:XACIONA_DB_PORT = [string]$Port
    $env:XACIONA_DB_NAME = $Database
    $env:XACIONA_DB_USER = 'xaciona_migrator'
    $env:XACIONA_DB_PASSWORD = $migratorCredential.PlainText
    $env:PYTHONPATH = $resolvedRoot

    Write-Host 'XACIONA PostgreSQL migration runner (PG-3.4)' -ForegroundColor Cyan
    Write-Host "Project:  $resolvedRoot"
    Write-Host "Database: $Database"
    Write-Host "Endpoint: $HostName`:$Port"
    Write-Host 'Credential source: Windows DPAPI CurrentUser'
    Write-Host 'The application role is not used; no application rows are imported.'

    Push-Location $resolvedRoot
    try {
        & $PythonPath -m app.database.backends.postgresql_migrations --json
        $exitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }

    if ($exitCode -ne 0) {
        throw "PG-3.4 migration runner failed with exit code $exitCode."
    }
}
finally {
    foreach ($name in $envNames) {
        [Environment]::SetEnvironmentVariable($name, $previousValues[$name], 'Process')
    }
    if ($migratorCredential) {
        $migratorCredential.PlainText = $null
        if ($migratorCredential.SecureString) {
            $migratorCredential.SecureString.Dispose()
        }
    }
    if ($credentialModule) {
        Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue
    }
}
