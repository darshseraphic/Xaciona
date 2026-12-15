[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ============================================================
# XACIONA PG-3.9.8 / 3.9.9 / 3.9.10 backend runtime acceptance
# Windows PowerShell 5.1
#
# PostgreSQL target: xaciona_pg39_test / xaciona_app
# Frontend: no frontend files are read or written by this runner.
# Recovery: if the known-lost one-time admin recovery-code backup is
# absent, the Python harness regenerates codes only after fresh password
# + TOTP step-up. This wrapper immediately protects them with CurrentUser
# DPAPI, validates the encrypted backup, and deletes the plaintext handoff.
# ============================================================

$resolvedRoot = [System.IO.Path]::GetFullPath((Get-Location).Path)
$pythonPath = Join-Path $resolvedRoot '.venv\Scripts\python.exe'
$harnessPath = Join-Path $resolvedRoot 'scripts\database\pg39_runtime_8910.py'
$credentialManifest = Join-Path $resolvedRoot 'scripts\database\windows\Xaciona.PostgreSQLCredentials.psd1'

if ($env:OS -ne 'Windows_NT') {
    throw 'This acceptance runner requires Windows PowerShell and the existing CurrentUser DPAPI credential store.'
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    throw 'LOCALAPPDATA is unavailable.'
}

$requiredPaths = @(
    (Join-Path $resolvedRoot 'app\main.py'),
    (Join-Path $resolvedRoot 'app\database\config.py'),
    (Join-Path $resolvedRoot 'tests\helpers.py'),
    $pythonPath,
    $harnessPath,
    $credentialManifest
)
foreach ($requiredPath in $requiredPaths) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required XACIONA file not found: $requiredPath"
    }
}

$testData = [System.IO.Path]::GetFullPath(
    (Join-Path $env:LOCALAPPDATA 'XACIONA\PG39-TestData')
)
$adminCredentialPath = Join-Path $testData 'pg39-admin-credential.json'
$reportDirectory = Join-Path $testData 'reports'
$reportName = 'PG39-runtime-8910-acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8)) + '.json'
$reportPath = Join-Path $reportDirectory $reportName
# Canonicalize the temporary handoff paths immediately. The recovery
# directory is created as a unique direct child of the current user's TEMP.
$fullTemp = [System.IO.Path]::GetFullPath($env:TEMP).TrimEnd('\')
$recoveryDirectory = [System.IO.Path]::GetFullPath(
    (Join-Path $fullTemp ('xaciona_pg39_recovery_' + [guid]::NewGuid().ToString('N')))
)
$recoveryExport = [System.IO.Path]::GetFullPath(
    (Join-Path $recoveryDirectory 'recovery-codes.txt')
)
$pgIsReady = 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe'

if (-not (Test-Path -LiteralPath $testData -PathType Container)) {
    throw "The isolated PG-3.9 data directory does not exist: $testData"
}
if (-not (Test-Path -LiteralPath $adminCredentialPath -PathType Leaf)) {
    throw "The existing DPAPI administrator credential file is missing: $adminCredentialPath"
}

$fullRoot = [System.IO.Path]::GetFullPath($resolvedRoot).TrimEnd('\') + '\'
$fullTestData = [System.IO.Path]::GetFullPath($testData).TrimEnd('\') + '\'
if ($fullTestData.StartsWith($fullRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'The PG-3.9 test data directory must remain outside the project directory.'
}
# Verify the handoff directory is a direct child of TEMP and that the
# export file is directly inside that unique directory. Comparing canonical
# parent paths avoids false negatives from trailing separators or Windows
# short-path aliases while retaining the same isolation guarantee.
$fullTempWithSeparator = $fullTemp + '\'
$fullRecoveryDirectory = [System.IO.Path]::GetFullPath($recoveryDirectory).TrimEnd('\')
$fullRecoveryExport = [System.IO.Path]::GetFullPath($recoveryExport)
$recoveryParent = [System.IO.Path]::GetDirectoryName($fullRecoveryExport).TrimEnd('\')
$expectedTempParent = [System.IO.Path]::GetDirectoryName($fullRecoveryDirectory).TrimEnd('\')
if (-not [string]::Equals(
        $expectedTempParent,
        $fullTemp,
        [System.StringComparison]::OrdinalIgnoreCase
    ) -or
    -not [string]::Equals(
        $recoveryParent,
        $fullRecoveryDirectory,
        [System.StringComparison]::OrdinalIgnoreCase
    ) -or
    $fullRecoveryExport.StartsWith($fullRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
    $fullRecoveryExport.StartsWith($fullTestData, [System.StringComparison]::OrdinalIgnoreCase) -or
    $fullTempWithSeparator.StartsWith($fullRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
    $fullTempWithSeparator.StartsWith($fullTestData, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'Recovery-code handoff must be a unique file directly inside the current user TEMP directory and outside the project and PG-3.9 data directory.'
}
if ((Test-Path -LiteralPath $recoveryDirectory) -or (Test-Path -LiteralPath $recoveryExport)) {
    throw 'The unique recovery-code handoff path already exists; refusing to overwrite it.'
}

# Do not implicitly start or stop a service managed by Windows.
$serviceName = 'postgresql-x64-18'
$service = Get-Service -Name $serviceName -ErrorAction Stop
if ($service.Status -ne 'Running') {
    throw "PostgreSQL service '$serviceName' is not running. Start and verify it before running this acceptance harness."
}
if (-not (Test-Path -LiteralPath $pgIsReady -PathType Leaf)) {
    throw "PostgreSQL readiness utility not found: $pgIsReady"
}
& $pgIsReady -h 127.0.0.1 -p 5432
if ($LASTEXITCODE -ne 0) {
    throw 'PostgreSQL at 127.0.0.1:5432 is not accepting connections.'
}

function Set-Pg39CredentialFileAcl([string]$Path) {
    $identity = (& whoami.exe).Trim()
    if ([string]::IsNullOrWhiteSpace($identity)) {
        throw 'Could not resolve the current Windows identity for the protected file ACL.'
    }
    $grant = $identity + ':(F)'
    & icacls.exe $Path /inheritance:r /grant:r $grant | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not restrict the protected file ACL to the current Windows identity.'
    }
}

function Set-Pg39RecoveryDirectoryAcl([string]$Path) {
    $identity = (& whoami.exe).Trim()
    if ([string]::IsNullOrWhiteSpace($identity)) {
        throw 'Could not resolve the current Windows identity for the recovery-code handoff directory ACL.'
    }
    $grant = $identity + ':(OI)(CI)(F)'
    & icacls.exe $Path /inheritance:r /grant:r $grant | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not restrict the recovery-code handoff directory to the current Windows identity.'
    }
}

function Get-RecoveryCodeLinesFromSecureString([System.Security.SecureString]$SecureValue) {
    $ptr = [IntPtr]::Zero
    $plain = $null
    try {
        $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
        $lines = @($plain -split '[\r\n]+' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() })
        if ($lines.Count -ne 12) {
            throw "DPAPI recovery-code backup contains $($lines.Count) entries; expected 12."
        }
        $unique = @($lines | Select-Object -Unique)
        if ($unique.Count -ne 12) {
            throw 'DPAPI recovery-code backup does not contain twelve unique entries.'
        }
        foreach ($line in $lines) {
            if ($line -notmatch '^[A-F0-9]{8}(-[A-F0-9]{8}){3}$') {
                throw 'DPAPI recovery-code backup contains an entry with an unsupported format.'
            }
        }
        return $lines
    }
    finally {
        if ($ptr -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
        }
        $plain = $null
    }
}

function Protect-Pg39RecoveryExport([string]$ExportPath, [string]$CredentialPath) {
    if (-not (Test-Path -LiteralPath $ExportPath -PathType Leaf)) {
        throw 'The Python harness indicated a recovery-code handoff, but the export file is missing.'
    }

    # Restrict the handoff before reading it. If DPAPI protection fails, the
    # finally block preserves this ACL-restricted file so the one-time codes
    # are not irretrievably lost after the database hashes have been rotated.
    Set-Pg39CredentialFileAcl -Path $ExportPath
    $lines = @(Get-Content -LiteralPath $ExportPath -Encoding ASCII)
    $lines = @($lines | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() })
    if ($lines.Count -ne 12) {
        throw "The one-time recovery-code handoff contains $($lines.Count) entries; expected exactly 12."
    }
    $uniqueLines = @($lines | Select-Object -Unique)
    if ($uniqueLines.Count -ne 12) {
        throw 'The one-time recovery-code handoff does not contain twelve unique entries.'
    }
    foreach ($line in $lines) {
        if ($line -notmatch '^[A-F0-9]{8}(-[A-F0-9]{8}){3}$') {
            throw 'The one-time recovery-code handoff contains an entry with an unsupported format.'
        }
    }

    $plain = $null
    $secure = $null
    $encrypted = $null
    $document = $null
    $temporaryCredentialPath = $CredentialPath + '.tmp-' + [guid]::NewGuid().ToString('N')
    try {
        $plain = $lines -join [Environment]::NewLine
        $secure = ConvertTo-SecureString -String $plain -AsPlainText -Force
        $encrypted = ConvertFrom-SecureString -SecureString $secure

        $document = Get-Content -LiteralPath $CredentialPath -Raw | ConvertFrom-Json -ErrorAction Stop
        if ([int]$document.version -ne 1 -or
            [string]::IsNullOrWhiteSpace([string]$document.username) -or
            [string]::IsNullOrWhiteSpace([string]$document.password_dpapi)) {
            throw 'The administrator DPAPI credential document changed or is incomplete; refusing to overwrite it.'
        }
        $document | Add-Member -NotePropertyName recovery_codes_dpapi -NotePropertyValue $encrypted -Force | Out-Null
        $json = $document | ConvertTo-Json -Depth 8
        [System.IO.File]::WriteAllText(
            $temporaryCredentialPath,
            $json,
            [System.Text.UTF8Encoding]::new($false)
        )
        # Apply the current-user ACL before the temporary credential document
        # can replace the protected administrator credential file.
        Set-Pg39CredentialFileAcl -Path $temporaryCredentialPath
        Move-Item -LiteralPath $temporaryCredentialPath -Destination $CredentialPath -Force
        Set-Pg39CredentialFileAcl -Path $CredentialPath

        # Read the encrypted value back and validate it before deleting the
        # one-time plaintext handoff.
        $verifiedDocument = Get-Content -LiteralPath $CredentialPath -Raw | ConvertFrom-Json -ErrorAction Stop
        $verifiedProperty = $verifiedDocument.PSObject.Properties['recovery_codes_dpapi']
        if ($null -eq $verifiedProperty -or [string]::IsNullOrWhiteSpace([string]$verifiedProperty.Value)) {
            throw 'Recovery-code DPAPI value was not persisted in the administrator credential file.'
        }
        $verifiedSecure = ConvertTo-SecureString -String ([string]$verifiedProperty.Value) -ErrorAction Stop
        try {
            $verifiedLines = @(Get-RecoveryCodeLinesFromSecureString -SecureValue $verifiedSecure)
            if ($verifiedLines.Count -ne 12) {
                throw 'Decrypted recovery-code DPAPI backup did not validate to twelve codes.'
            }
        }
        finally {
            $verifiedSecure.Dispose()
            $verifiedLines = $null
        }

        $script:recoveryProtectionSucceeded = $true
        Write-Host 'Administrator recovery-code backup: 12 unique codes protected with CurrentUser DPAPI and verified.' -ForegroundColor Green
    }
    finally {
        if ($secure) { $secure.Dispose() }
        $plain = $null
        $lines = $null
        $encrypted = $null
        $document = $null
        if (Test-Path -LiteralPath $temporaryCredentialPath -PathType Leaf) {
            Remove-Item -LiteralPath $temporaryCredentialPath -Force -ErrorAction SilentlyContinue
        }
    }

    # Update the non-secret machine-readable report with backup status only.
    # A report-write problem must not undo the already-verified DPAPI backup.
    if (Test-Path -LiteralPath $reportPath -PathType Leaf) {
        $reportTemp = $reportPath + '.tmp-' + [guid]::NewGuid().ToString('N')
        try {
            $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json -ErrorAction Stop
            $stageProperty = $report.stages.PSObject.Properties['PG-3.9.8']
            if ($null -ne $stageProperty) {
                $stageProperty.Value | Add-Member -NotePropertyName recovery_code_dpapi_backup -NotePropertyValue 'verified_current_user_dpapi' -Force | Out-Null
            }
            if ($report.overall_status -eq 'passed_pending_dpapi_protection') {
                $report.overall_status = 'passed'
            }
            $report | Add-Member -NotePropertyName recovery_backup_protected_at -NotePropertyValue (Get-Date).ToString('o') -Force | Out-Null
            [System.IO.File]::WriteAllText(
                $reportTemp,
                ($report | ConvertTo-Json -Depth 12),
                [System.Text.UTF8Encoding]::new($false)
            )
            Move-Item -LiteralPath $reportTemp -Destination $reportPath -Force
        }
        catch {
            Write-Warning "DPAPI backup is verified, but the report metadata update failed: $($_.Exception.Message)"
        }
        finally {
            if (Test-Path -LiteralPath $reportTemp -PathType Leaf) {
                Remove-Item -LiteralPath $reportTemp -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

# Preserve every process-scoped value this runner changes.
$environmentNames = @(
    'XACIONA_PG39_PROJECT_ROOT',
    'XACIONA_PG39_ADMIN_USERNAME',
    'XACIONA_PG39_ADMIN_PASSWORD',
    'XACIONA_PG39_REPORT',
    'XACIONA_PG39_RECOVERY_EXPORT',
    'XACIONA_PG39_RECOVERY_BACKUP_PRESENT',
    'XACIONA_DB_BACKEND',
    'XACIONA_DB_HOST',
    'XACIONA_DB_PORT',
    'XACIONA_DB_NAME',
    'XACIONA_DB_USER',
    'XACIONA_DB_PASSWORD',
    'XACIONA_DB_POOL_MIN',
    'XACIONA_DB_POOL_MAX',
    'XACIONA_DB_POOL_TIMEOUT',
    'XACIONACHAT_DATA',
    'XACIONA_DISABLE_BACKGROUND_MAINTENANCE',
    'XACIONA_ALLOWED_HOSTS'
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

$module = $null
$appCredential = $null
$adminSecure = $null
$adminPassword = $null
$adminBstr = [IntPtr]::Zero
$recoverySecure = $null
$recoveryBstr = [IntPtr]::Zero
$recoveryPlain = $null
$recoveryBackupPresent = '0'
$pythonExitCode = 1
$recoveryProtectionSucceeded = $false

try {
    Write-Host "`n============================================" -ForegroundColor Cyan
    Write-Host ' XACIONA PG-3.9.8 / 3.9.9 / 3.9.10' -ForegroundColor Cyan
    Write-Host ' BACKEND RUNTIME ACCEPTANCE' -ForegroundColor Cyan
    Write-Host "============================================" -ForegroundColor Cyan
    Write-Host "Project:       $resolvedRoot"
    Write-Host 'Backend:       PostgreSQL'
    Write-Host 'Database:      xaciona_pg39_test'
    Write-Host 'Runtime role:  xaciona_app'
    Write-Host 'Endpoint:      127.0.0.1:5432'
    Write-Host 'Pool:          minimum=2, maximum=4, timeout=3s'
    Write-Host "Test data:     $testData"
    Write-Host 'Credential:    Windows DPAPI CurrentUser'
    Write-Host 'Frontend:      untouched; no frontend files are written'

    Write-Host "`n=== LOADING EXISTING PROTECTED CREDENTIALS ===" -ForegroundColor Yellow
    $module = Import-Module -Name $credentialManifest -Force -DisableNameChecking -PassThru -ErrorAction Stop
    $appCredential = Get-XacionaProtectedCredential -RoleName 'xaciona_app'
    if ([string]::IsNullOrWhiteSpace([string]$appCredential.PlainText)) {
        throw 'The protected xaciona_app credential is empty.'
    }

    $storedAdmin = Get-Content -LiteralPath $adminCredentialPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ([int]$storedAdmin.version -ne 1 -or
        [string]::IsNullOrWhiteSpace([string]$storedAdmin.username) -or
        [string]::IsNullOrWhiteSpace([string]$storedAdmin.password_dpapi)) {
        throw 'The existing PG-3.9 administrator credential file is unsupported or incomplete.'
    }

    # If a backup exists, validate it and refuse to silently replace an
    # unreadable or malformed protected value. If it is genuinely absent,
    # PG-3.9.8 will regenerate the one-time values under password+TOTP.
    $recoveryProperty = $storedAdmin.PSObject.Properties['recovery_codes_dpapi']
    if ($null -ne $recoveryProperty) {
        if ([string]::IsNullOrWhiteSpace([string]$recoveryProperty.Value)) {
            throw 'The existing recovery-code DPAPI property is present but empty. Refusing to rotate or overwrite it automatically.'
        }
        $recoverySecure = ConvertTo-SecureString -String ([string]$recoveryProperty.Value) -ErrorAction Stop
        $recoveryBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($recoverySecure)
        $recoveryPlain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($recoveryBstr)
        $recoveryLines = @($recoveryPlain -split '[\r\n]+' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() })
        $uniqueRecoveryLines = @($recoveryLines | Select-Object -Unique)
        if ($recoveryLines.Count -ne 12 -or $uniqueRecoveryLines.Count -ne 12) {
            throw 'Existing recovery-code DPAPI backup is decryptable but does not contain twelve unique entries. Refusing to rotate or overwrite it automatically.'
        }
        foreach ($line in $recoveryLines) {
            if ($line -notmatch '^[A-F0-9]{8}(-[A-F0-9]{8}){3}$') {
                throw 'Existing recovery-code DPAPI backup has an unsupported format. Refusing to overwrite it automatically.'
            }
        }
        $recoveryBackupPresent = '1'
        Write-Host 'Existing administrator recovery-code DPAPI backup: present and structurally valid; it will not be rotated.' -ForegroundColor Green
    }
    else {
        Write-Warning 'Administrator recovery-code backup is absent. PG-3.9.8 will regenerate one replacement set after fresh password + TOTP step-up and this wrapper will protect it with CurrentUser DPAPI.'
    }

    $adminSecure = ConvertTo-SecureString -String ([string]$storedAdmin.password_dpapi) -ErrorAction Stop
    $adminBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($adminSecure)
    $adminPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($adminBstr)
    if ([string]::IsNullOrWhiteSpace($adminPassword)) {
        throw 'Could not decrypt the existing PG-3.9 administrator password.'
    }

    New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
    New-Item -ItemType Directory -Path $recoveryDirectory -Force | Out-Null
    Set-Pg39RecoveryDirectoryAcl -Path $recoveryDirectory
    $processValues = @{
        'XACIONA_PG39_PROJECT_ROOT' = $resolvedRoot
        'XACIONA_PG39_ADMIN_USERNAME' = [string]$storedAdmin.username
        'XACIONA_PG39_ADMIN_PASSWORD' = $adminPassword
        'XACIONA_PG39_REPORT' = $reportPath
        'XACIONA_PG39_RECOVERY_EXPORT' = $recoveryExport
        'XACIONA_PG39_RECOVERY_BACKUP_PRESENT' = $recoveryBackupPresent
        'XACIONA_DB_BACKEND' = 'postgresql'
        'XACIONA_DB_HOST' = '127.0.0.1'
        'XACIONA_DB_PORT' = '5432'
        'XACIONA_DB_NAME' = 'xaciona_pg39_test'
        'XACIONA_DB_USER' = 'xaciona_app'
        'XACIONA_DB_PASSWORD' = [string]$appCredential.PlainText
        'XACIONA_DB_POOL_MIN' = '2'
        'XACIONA_DB_POOL_MAX' = '4'
        'XACIONA_DB_POOL_TIMEOUT' = '3'
        'XACIONACHAT_DATA' = $testData
        'XACIONA_DISABLE_BACKGROUND_MAINTENANCE' = '1'
        'XACIONA_ALLOWED_HOSTS' = 'localhost,127.0.0.1,::1,testserver'
    }
    foreach ($entry in $processValues.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value, 'Process')
    }

    Write-Host "`n=== RUNNING PG-3.9.8 / 3.9.9 / 3.9.10 ===" -ForegroundColor Cyan
    Push-Location $resolvedRoot
    try {
        & $pythonPath $harnessPath
        $pythonExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }

    # Protect the handoff even when a later PG-3.9.9 or PG-3.9.10 check fails.
    if (Test-Path -LiteralPath $recoveryExport -PathType Leaf) {
        Protect-Pg39RecoveryExport -ExportPath $recoveryExport -CredentialPath $adminCredentialPath
        $recoveryProtectionSucceeded = $true
    }
    elseif ($recoveryBackupPresent -eq '0' -and $pythonExitCode -eq 0) {
        throw 'PG-3.9.8 did not create the expected administrator recovery-code handoff. Refusing to declare acceptance.'
    }

    if ($pythonExitCode -ne 0) {
        throw "PG-3.9.8 / 3.9.9 / 3.9.10 runtime acceptance failed with Python exit code $pythonExitCode. Review the acceptance report."
    }
    if ($recoveryBackupPresent -eq '0' -and -not $recoveryProtectionSucceeded) {
        throw 'Administrator recovery-code DPAPI protection was not confirmed.'
    }

    $finalReport = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json -ErrorAction Stop
    if ($finalReport.overall_status -ne 'passed') {
        throw "The runtime report is not in the final passed state: $($finalReport.overall_status)"
    }
    foreach ($stageName in @('PG-3.9.8', 'PG-3.9.9', 'PG-3.9.10')) {
        $stageResult = $finalReport.stages.PSObject.Properties[$stageName]
        if ($null -eq $stageResult -or $stageResult.Value.status -ne 'passed') {
            throw "The acceptance report does not show $stageName as passed."
        }
    }
    if ($finalReport.cleanup.status -ne 'passed') {
        throw 'The acceptance report does not confirm disposable fixture cleanup.'
    }
    $finalRecoveryProperty = $finalReport.stages.'PG-3.9.8'.PSObject.Properties['recovery_code_dpapi_backup']
    if ($null -eq $finalRecoveryProperty -or
        ([string]$finalRecoveryProperty.Value -notlike 'verified_*')) {
        throw 'The acceptance report does not confirm the administrator recovery-code DPAPI backup.'
    }

    Write-Host "`nAcceptance report: $reportPath" -ForegroundColor Green
    if (Test-Path -LiteralPath $reportPath -PathType Leaf) {
        Write-Host 'Machine-readable report: PRESENT' -ForegroundColor Green
    }
    else {
        throw 'Runtime harness did not create its JSON acceptance report.'
    }

    Write-Host "`n=== PG-3.9.8 / 3.9.9 / 3.9.10: ALL PASSED ===" -ForegroundColor Green
}
finally {
    # Remove any remaining plaintext recovery-code handoff regardless of
    # outcome. Its only intended consumer is the DPAPI protection function.
    if (Test-Path -LiteralPath $recoveryExport -PathType Leaf) {
        if ($recoveryProtectionSucceeded) {
            Remove-Item -LiteralPath $recoveryExport -Force -ErrorAction SilentlyContinue
        }
        else {
            try {
                Set-Pg39CredentialFileAcl -Path $recoveryExport
                Write-Warning "DPAPI protection did not complete. The one-time recovery-code export was retained with a current-user-only ACL at: $recoveryExport. Do not share it; preserve it until the DPAPI backup is repaired."
            }
            catch {
                Write-Warning "Could not further restrict the recovery-code export ACL. Secure or remove this file manually immediately: $recoveryExport"
            }
        }
    }
    if (-not (Test-Path -LiteralPath $recoveryExport -PathType Leaf) -and
        (Test-Path -LiteralPath $recoveryDirectory -PathType Container)) {
        Remove-Item -LiteralPath $recoveryDirectory -Force -ErrorAction SilentlyContinue
    }

    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }

    if ($adminBstr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($adminBstr)
    }
    if ($recoveryBstr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($recoveryBstr)
    }
    if ($adminSecure) { $adminSecure.Dispose() }
    if ($recoverySecure) { $recoverySecure.Dispose() }
    if ($appCredential) {
        $appCredential.PlainText = $null
        if ($appCredential.SecureString) { $appCredential.SecureString.Dispose() }
    }

    $adminPassword = $null
    $recoveryPlain = $null
    $recoveryLines = $null
    $uniqueRecoveryLines = $null
    $storedAdmin = $null
    if ($module) {
        Remove-Module -ModuleInfo $module -Force -ErrorAction SilentlyContinue
    }
    Write-Host "`nOriginal process environment restored; sensitive references cleared." -ForegroundColor DarkGray
}
