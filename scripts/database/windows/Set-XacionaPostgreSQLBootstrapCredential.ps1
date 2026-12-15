[CmdletBinding()]
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string]$PsqlPath = 'C:\Program Files\PostgreSQL\18\bin\psql.exe',
    [ValidateRange(1, 65535)][int]$Port = 5432
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Updates only the current Windows user's DPAPI-protected copy of the postgres
# bootstrap password. It does not change PostgreSQL itself. The supplied value
# must be the password already set on the PostgreSQL postgres role.

$root = [System.IO.Path]::GetFullPath($ProjectRoot)
$credentialManifest = Join-Path $root 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'
$provisioningModulePath = Join-Path $root 'scripts\database\windows\Xaciona.PostgreSQLProvisioning.psm1'
foreach ($path in @($credentialManifest, $provisioningModulePath, $PsqlPath)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required XACIONA/PostgreSQL file not found: $path"
    }
}
if ($env:OS -ne 'Windows_NT') {
    throw 'This operation requires Windows DPAPI CurrentUser protection.'
}

$credentialModule = $null
$provisioningModule = $null
$newSecret = $null
$oldCredential = $null
$verifiedCredential = $null
$plain = $null
$tempPath = $null
$bytes = $null
$backupPath = $null
$targetPath = $null
$replaced = $false

function Invoke-SecurePostgreSQLProbe {
    param(
        [Parameter(Mandatory)][string]$Executable,
        [Parameter(Mandatory)][int]$DatabasePort,
        [Parameter(Mandatory)][System.Security.SecureString]$Password,
        [Parameter(Mandatory)][string]$Sql
    )
    $probePlain = ConvertTo-XacionaSecretPlainText -SecureValue $Password
    $probeStart = [System.Diagnostics.ProcessStartInfo]::new()
    $probeStart.FileName = $Executable
    $probeStart.Arguments = ('-X -q -w -h 127.0.0.1 -p {0} -U postgres -d postgres -A -t -v ON_ERROR_STOP=1' -f $DatabasePort)
    $probeStart.UseShellExecute = $false
    $probeStart.CreateNoWindow = $true
    $probeStart.RedirectStandardInput = $true
    $probeStart.RedirectStandardOutput = $true
    $probeStart.RedirectStandardError = $true
    $probeStart.EnvironmentVariables['PGPASSWORD'] = $probePlain
    $probeStart.EnvironmentVariables['PGCONNECT_TIMEOUT'] = '5'
    $probeProcess = [System.Diagnostics.Process]::new()
    $probeProcess.StartInfo = $probeStart
    try {
        [void]$probeProcess.Start()
        $outTask = $probeProcess.StandardOutput.ReadToEndAsync()
        $errTask = $probeProcess.StandardError.ReadToEndAsync()
        $probeProcess.StandardInput.Write($Sql)
        $probeProcess.StandardInput.Close()
        if (-not $probeProcess.WaitForExit(15000)) {
            try { $probeProcess.Kill() } catch { }
            throw 'PostgreSQL credential verification timed out.'
        }
        $probeProcess.WaitForExit()
        $outText = $outTask.GetAwaiter().GetResult()
        $errText = $errTask.GetAwaiter().GetResult()
        if ($probeProcess.ExitCode -ne 0) {
            throw 'The stored password did not authenticate as PostgreSQL postgres.'
        }
        return [string]$outText
    }
    finally {
        $probeStart.EnvironmentVariables.Remove('PGPASSWORD')
        $probePlain = $null
        $probeProcess.Dispose()
    }
}

try {
    $credentialModule = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $provisioningModule = Import-Module -Name $provisioningModulePath -Force -DisableNameChecking -PassThru -ErrorAction Stop

    $secretsDirectory = Get-XacionaSecretsDirectory
    $targetPath = Join-Path $secretsDirectory 'postgresql-superuser-bootstrap.dpapi'
    if (Test-Path -LiteralPath $targetPath) {
        $targetItem = Get-Item -LiteralPath $targetPath -Force
        if ($targetItem.PSIsContainer -or (($targetItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw 'The existing PostgreSQL bootstrap credential path is not a regular file.'
        }
        $backupPath = $targetPath + '.before-password-sync-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.bak'
        Copy-Item -LiteralPath $targetPath -Destination $backupPath -ErrorAction Stop
        Set-XacionaPrivateFileAcl -LiteralPath $backupPath
    }

    $newSecret = Read-Host 'Enter the CURRENT PostgreSQL postgres-role password (the password set with \password postgres)' -AsSecureString
    if ($null -eq $newSecret -or $newSecret.Length -lt 32) {
        throw 'The XACIONA credential store requires a password of at least 32 characters.'
    }

    $protectedText = ConvertFrom-SecureString -SecureString $newSecret -ErrorAction Stop
    if ($protectedText -notmatch '^01000000[0-9A-Fa-f]+$') {
        throw 'Windows DPAPI did not return the expected CurrentUser-protected representation.'
    }

    $tempPath = Join-Path $secretsDirectory ('.postgresql-superuser-bootstrap.' + [guid]::NewGuid().ToString('N') + '.tmp')
    $stream = [System.IO.File]::Open($tempPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    try {
        $bytes = [System.Text.Encoding]::ASCII.GetBytes($protectedText)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    }
    finally {
        $stream.Dispose()
        if ($null -ne $bytes) { [Array]::Clear($bytes, 0, $bytes.Length) }
        $bytes = $null
    }
    Set-XacionaPrivateFileAcl -LiteralPath $tempPath
    Move-Item -LiteralPath $tempPath -Destination $targetPath -Force -ErrorAction Stop
    $tempPath = $null
    $replaced = $true
    Set-XacionaPrivateFileAcl -LiteralPath $targetPath
    $protectedText = $null

    # Verify the restored HBA configuration is loaded, then make a NEW
    # connection so the password is tested under the reloaded SCRAM rules.
    $verifiedCredential = Get-XacionaProtectedCredential -RoleName 'postgres'
    $reloadOutput = Invoke-SecurePostgreSQLProbe -Executable $PsqlPath -DatabasePort $Port `
        -Password $verifiedCredential.SecureString -Sql "SELECT pg_reload_conf();`r`n"
    $reloadLine = [string](@(([string]$reloadOutput -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Last 1))
    if (-not $reloadLine -or $reloadLine.Trim().ToLowerInvariant() -notin @('t', 'true')) {
        throw 'PostgreSQL did not confirm that authentication configuration was reloaded.'
    }

    $verifyOutput = Invoke-SecurePostgreSQLProbe -Executable $PsqlPath -DatabasePort $Port `
        -Password $verifiedCredential.SecureString -Sql @'
SELECT current_user || '|' ||
       (SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL) || '|' ||
       (SELECT count(*) FROM pg_hba_file_rules WHERE auth_method = 'trust' AND error IS NULL);
'@
    $verifyLine = [string](@(([string]$verifyOutput -split "`r?`n") | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Last 1))
    if (-not $verifyLine) { throw 'PostgreSQL returned no bootstrap credential verification row.' }
    $verifyParts = $verifyLine.Trim().Split('|')
    if ($verifyParts.Count -ne 3 -or $verifyParts[0] -ne 'postgres' -or
        [int]$verifyParts[1] -ne 0 -or [int]$verifyParts[2] -ne 0) {
        throw 'PostgreSQL authentication verification failed or an active trust/invalid HBA rule remains.'
    }

    Write-Host 'PostgreSQL bootstrap DPAPI credential synchronized and verified.' -ForegroundColor Green
    if ($backupPath) { Write-Host "Previous DPAPI credential backup: $backupPath" -ForegroundColor DarkGray }
    Write-Host 'The PostgreSQL password itself was not changed by this script.' -ForegroundColor Cyan
}
catch {
    if ($replaced -and $backupPath -and (Test-Path -LiteralPath $backupPath)) {
        Copy-Item -LiteralPath $backupPath -Destination $targetPath -Force -ErrorAction SilentlyContinue
        if (Get-Command Set-XacionaPrivateFileAcl -ErrorAction SilentlyContinue) {
            Set-XacionaPrivateFileAcl -LiteralPath $targetPath
        }
        Write-Warning 'The previous DPAPI credential file was restored because verification failed.'
    }
    elseif ($replaced -and -not $backupPath) {
        Remove-Item -LiteralPath $targetPath -Force -ErrorAction SilentlyContinue
    }
    throw
}
finally {
    if ($tempPath -and (Test-Path -LiteralPath $tempPath)) {
        Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
    }
    $plain = $null
    if ($newSecret) { $newSecret.Dispose() }
    if ($verifiedCredential) {
        $verifiedCredential.PlainText = $null
        if ($verifiedCredential.SecureString) { $verifiedCredential.SecureString.Dispose() }
    }
    if ($credentialModule) { Remove-Module -ModuleInfo $credentialModule -Force -ErrorAction SilentlyContinue }
    if ($provisioningModule) { Remove-Module -ModuleInfo $provisioningModule -Force -ErrorAction SilentlyContinue }
}
