[CmdletBinding()]
param(
    [ValidateRange(3, 10)][int]$Passes = 3
)

# Read-only checks. Never call the normal bootstrap or provisioning scripts.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
$engine = Join-Path $PSHOME 'powershell.exe'
$installer = Join-Path $root 'scripts\database\windows\install-postgresql.ps1'
$files = @(
    'start.bat', 'run.py', 'requirements.txt', 'requirements-dev.txt',
    'scripts\bootstrap\windows\bootstrap-xaciona.ps1',
    'scripts\bootstrap\windows\ensure-python.ps1',
    'scripts\bootstrap\windows\Xaciona.PythonBootstrap.psm1',
    'scripts\bootstrap\common\python-installer-manifest.json',
    'scripts\database\common\installer-manifest.json',
    'scripts\database\windows\detect-postgresql.ps1',
    'scripts\database\windows\resolve-installer.ps1',
    'scripts\database\windows\install-postgresql.ps1',
    'scripts\database\windows\ensure-postgresql.ps1',
    'scripts\database\windows\ensure-postgresql-stack.ps1',
    'scripts\database\windows\ensure-postgresql-service.ps1',
    'scripts\database\windows\initialize-xaciona-database.ps1',
    'scripts\database\windows\apply-postgresql-migrations.ps1',
    'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1',
    'scripts\database\windows\Xaciona.PostgreSQLCredentials.psm1',
    'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psd1',
    'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psm1',
    'app\database\backends\postgresql_schema.sql',
    'app\database\backends\postgresql_migrations.py',
    'app\database\backends\postgresql_runtime_check.py'
)
$failed = $false
for ($pass = 1; $pass -le $Passes; $pass++) {
    Write-Host ("Launcher check {0}/{1}" -f $pass, $Passes)
    $issues = @()
    $parsed = 0
    foreach ($relative in $files) {
        $path = Join-Path $root $relative
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            $issues += "Missing $relative"
            continue
        }
        if ([System.IO.Path]::GetExtension($path) -in @('.ps1', '.psm1', '.psd1')) {
            $tokens = $null
            $parseErrors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$parseErrors)
            if ($parseErrors.Count -gt 0) { $issues += "PowerShell syntax error in $relative" }
            else { $parsed++ }
        }
    }
    if ($issues.Count -eq 0) {
        # This switch imports modules, validates the manifest and inspects the
        # local port only. It returns before installer/service/database actions.
        $previousPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $result = @(& $engine -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $installer -ValidateModulesOnly 2>&1)
            $moduleExit = $LASTEXITCODE
        }
        finally { $ErrorActionPreference = $previousPreference }
        $resultText = $result | Out-String
        if ($moduleExit -ne 0 -or $resultText -notmatch 'ModulePreflightPassed') {
            if ($resultText -match 'Could not enumerate active TCP listeners') {
                $issues += 'TCP listener inventory unavailable in this process; PostgreSQL provisioning cannot be verified here.'
            }
            else { $issues += 'PostgreSQL module preflight failed; run install-postgresql.ps1 -ValidateModulesOnly for diagnostics.' }
        }
    }
    $python = Join-Path $root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $python -PathType Leaf) {
        $probe = 'import ast,sys; [ast.parse(open(p, encoding=''utf-8-sig'').read(), filename=p) for p in sys.argv[1:]]'
        $previousPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $null = & $python -I -B -c $probe (Join-Path $root 'run.py') (Join-Path $root 'app\database\backends\postgresql_migrations.py') (Join-Path $root 'app\database\backends\postgresql_runtime_check.py') 2>&1
            if ($LASTEXITCODE -ne 0) { $issues += 'Python syntax check failed.' }
            $imports = 'import fastapi,uvicorn,websockets,argon2,cryptography,zeroconf,qrcode,psutil,psycopg,psycopg_pool; from qrcode.image.svg import SvgPathImage'
            $null = & $python -I -B -c $imports 2>&1
            if ($LASTEXITCODE -ne 0) { $issues += 'Application dependency import check failed.' }
            $null = & $python -I -B -m pip check --disable-pip-version-check 2>&1
            if ($LASTEXITCODE -ne 0) { $issues += 'Python dependency consistency check failed.' }
        }
        finally { $ErrorActionPreference = $previousPreference }
    }
    else { Write-Host '  Python syntax check pending: project virtual environment not present.' }
    if ($env:XACIONA_DB_SSL_MODE -ne 'verify-full' -or
        [string]::IsNullOrWhiteSpace($env:XACIONA_DB_SSL_ROOT_CERT) -or
        -not [System.IO.Path]::IsPathRooted($env:XACIONA_DB_SSL_ROOT_CERT) -or
        -not (Test-Path -LiteralPath $env:XACIONA_DB_SSL_ROOT_CERT -PathType Leaf)) {
        $issues += 'PostgreSQL TLS setup blocked: configure verify-full and an absolute approved CA file in XACIONA_DB_SSL_ROOT_CERT.'
    }
    if ($issues.Count -gt 0) {
        $failed = $true
        foreach ($issue in $issues) { Write-Host "  $issue" -ForegroundColor Yellow }
    }
    Write-Host ("  {0} required files checked; {1} PowerShell files parsed." -f $files.Count, $parsed)
}
Write-Host 'Read-only checks only. Live TLS, database access and application startup were not tested.'
if ($failed) { exit 1 }
exit 0
