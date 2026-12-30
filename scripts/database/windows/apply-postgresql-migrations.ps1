[CmdletBinding()]
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string]$PythonPath = '',
    [ValidateSet('127.0.0.1', '::1')][string]$HostName = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 5432,
    [ValidatePattern('^[a-z_][a-z0-9_]*$')][string]$Database = 'xaciona'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath($ProjectRoot)
if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    $PythonPath = Join-Path $root '.venv\Scripts\python.exe'
}
$manifest = Join-Path $root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
foreach ($path in @($PythonPath, $manifest)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required migration component not found: $path"
    }
}

# Require the operator's verified TLS configuration before resolving credentials.
if ($env:XACIONA_DB_SSL_MODE -ne 'verify-full' -or
    [string]::IsNullOrWhiteSpace($env:XACIONA_DB_SSL_ROOT_CERT) -or
    -not [System.IO.Path]::IsPathRooted($env:XACIONA_DB_SSL_ROOT_CERT) -or
    -not (Test-Path -LiteralPath $env:XACIONA_DB_SSL_ROOT_CERT -PathType Leaf)) {
    throw 'Migration requires XACIONA_DB_SSL_MODE=verify-full and XACIONA_DB_SSL_ROOT_CERT pointing to the trusted CA file.'
}

$names = @('XACIONA_DB_BACKEND', 'XACIONA_DB_HOST', 'XACIONA_DB_PORT',
    'XACIONA_DB_NAME', 'XACIONA_DB_USER', 'XACIONA_DB_PASSWORD',
    'XACIONA_DB_PASSWORD_FILE', 'PYTHONPATH')
$previous = @{}
foreach ($name in $names) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$credential = $null
$module = $null
try {
    $module = Import-Module -Name $manifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $credential = Get-XacionaProtectedCredential -RoleName 'xaciona_migrator'
    $env:XACIONA_DB_BACKEND = 'postgresql'
    $env:XACIONA_DB_HOST = $HostName
    $env:XACIONA_DB_PORT = [string]$Port
    $env:XACIONA_DB_NAME = $Database
    $env:XACIONA_DB_USER = 'xaciona_migrator'
    $env:XACIONA_DB_PASSWORD = $credential.PlainText
    [Environment]::SetEnvironmentVariable('XACIONA_DB_PASSWORD_FILE', $null, 'Process')
    $env:PYTHONPATH = $root
    Push-Location $root
    try {
        & $PythonPath -m app.database.backends.postgresql_migrations --json
        if ($LASTEXITCODE -ne 0) {
            throw "PostgreSQL migration runner failed with exit code $LASTEXITCODE."
        }
    }
    finally { Pop-Location }
}
finally {
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
    if ($null -ne $credential) {
        $credential.PlainText = $null
        if ($credential.SecureString) { $credential.SecureString.Dispose() }
    }
    if ($null -ne $module) { Remove-Module -ModuleInfo $module -Force -ErrorAction SilentlyContinue }
}
