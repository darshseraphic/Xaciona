Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Xaciona.PostgreSQLProvisioning.psm1 is declared as a NestedModule in the
# Xaciona.PostgreSQLCredentials.psd1 manifest. Its exported helpers are available
# in this module's session state without a runtime Import-Module call.

function Get-XacionaCredentialFileName {
    [CmdletBinding()]
    param([Parameter(Mandatory)][ValidateSet('xaciona_app', 'xaciona_migrator', 'postgres')][string]$RoleName)

    switch ($RoleName) {
        'postgres' { return 'postgresql-superuser-bootstrap.dpapi' }
        'xaciona_app' { return 'postgresql-xaciona-app.dpapi' }
        'xaciona_migrator' { return 'postgresql-xaciona-migrator.dpapi' }
    }
}

function Get-XacionaSecretsDirectory {
    [CmdletBinding()]
    param()

    if ($env:OS -ne 'Windows_NT') {
        throw 'XACIONA PostgreSQL credential storage requires Windows DPAPI.'
    }
    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw 'LOCALAPPDATA is unavailable; XACIONA cannot locate the per-user DPAPI credential store.'
    }

    $root = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'XACIONA'))
    if (-not (Test-Path -LiteralPath $root -PathType Container)) {
        New-Item -ItemType Directory -Path $root -Force | Out-Null
    }
    $rootItem = Get-Item -LiteralPath $root -Force
    if (($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'The XACIONA per-user data directory must not be a reparse point.'
    }

    $secrets = Join-Path $root 'Secrets'
    if (-not (Test-Path -LiteralPath $secrets -PathType Container)) {
        New-Item -ItemType Directory -Path $secrets -Force | Out-Null
    }
    $secretsItem = Get-Item -LiteralPath $secrets -Force
    if (($secretsItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'The XACIONA secrets directory must not be a reparse point.'
    }
    Set-XacionaPrivateDirectoryAcl -LiteralPath $secrets
    return [System.IO.Path]::GetFullPath($secrets)
}

function ConvertTo-XacionaSecretPlainText {
    [CmdletBinding()]
    param([Parameter(Mandatory)][System.Security.SecureString]$SecureValue)

    $pointer = [IntPtr]::Zero
    try {
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        if ($pointer -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        }
    }
}

function Get-XacionaProtectedCredential {
    [CmdletBinding()]
    param([Parameter(Mandatory)][ValidateSet('xaciona_app', 'xaciona_migrator', 'postgres')][string]$RoleName)

    $directory = Get-XacionaSecretsDirectory
    $path = Join-Path $directory (Get-XacionaCredentialFileName -RoleName $RoleName)
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "The protected credential for role '$RoleName' is missing. XACIONA will not reset an existing PostgreSQL password automatically."
    }
    $item = Get-Item -LiteralPath $path -Force
    if ($item.PSIsContainer -or (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "The protected credential for role '$RoleName' is not a regular file."
    }
    Set-XacionaPrivateFileAcl -LiteralPath $path
    try {
        $protectedText = [System.IO.File]::ReadAllText($path).Trim()
        if ($protectedText -notmatch '^01000000[0-9A-Fa-f]+$') {
            throw 'Credential file is not in the expected Windows DPAPI SecureString format.'
        }
        $secure = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $protectedText -ErrorAction Stop
        if ($secure.Length -lt 32) {
            throw 'Decrypted credential does not meet the minimum secret length.'
        }
        return [pscustomobject]@{
            RoleName = $RoleName
            Path = $path
            SecureString = $secure
            PlainText = (ConvertTo-XacionaSecretPlainText -SecureValue $secure)
        }
    }
    catch {
        throw "The protected credential for role '$RoleName' cannot be decrypted for the current Windows user. Refusing to replace it."
    }
}

function Get-OrCreate-XacionaProtectedCredential {
    [CmdletBinding()]
    param([Parameter(Mandatory)][ValidateSet('postgres', 'xaciona_app', 'xaciona_migrator')][string]$RoleName)

    $directory = Get-XacionaSecretsDirectory
    $fileName = Get-XacionaCredentialFileName -RoleName $RoleName
    $path = Join-Path $directory $fileName
    if (Test-Path -LiteralPath $path) {
        $credential = Get-XacionaProtectedCredential -RoleName $RoleName
        $credential | Add-Member -NotePropertyName Reused -NotePropertyValue $true
        return $credential
    }

    # Generate before any CREATE ROLE command, persist first, and reuse this same
    # credential after an interrupted provisioning attempt. Never rotate in place.
    $plainText = New-XacionaRandomPassword -RandomBytes 48
    if ($plainText -notmatch '^Xa9![A-Za-z0-9!_]+$' -or $plainText.Length -lt 60) {
        throw 'The generated PostgreSQL credential did not meet the approved password format.'
    }
    $secure = Microsoft.PowerShell.Security\ConvertTo-SecureString -String $plainText -AsPlainText -Force
    $protectedText = Microsoft.PowerShell.Security\ConvertFrom-SecureString -SecureString $secure
    if ($protectedText -notmatch '^01000000[0-9A-Fa-f]+$') {
        throw 'Windows DPAPI did not produce the expected current-user protected credential format.'
    }

    $temporaryPath = Join-Path $directory ('.' + $fileName + '.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $stream = [System.IO.File]::Open($temporaryPath, [System.IO.FileMode]::CreateNew,
            [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        $stream.Dispose()
        Set-XacionaPrivateFileAcl -LiteralPath $temporaryPath
        [System.IO.File]::WriteAllText($temporaryPath, $protectedText, [System.Text.Encoding]::ASCII)
        # Move without -Force: a concurrent writer or unexpected existing target
        # must be treated as a conflict, not overwritten.
        Move-Item -LiteralPath $temporaryPath -Destination $path -ErrorAction Stop | Out-Null
        Set-XacionaPrivateFileAcl -LiteralPath $path
    }
    finally {
        if (Test-Path -LiteralPath $temporaryPath -PathType Leaf) {
            Remove-Item -LiteralPath $temporaryPath -Force -ErrorAction SilentlyContinue
        }
        $plainText = $null
        $protectedText = $null
    }

    return [pscustomobject]@{
        RoleName = $RoleName
        Path = $path
        SecureString = $secure
        PlainText = (ConvertTo-XacionaSecretPlainText -SecureValue $secure)
        Reused = $false
    }
}

function Write-XacionaCredentialIndex {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$AppCredentialPath,
        [Parameter(Mandatory)][string]$MigratorCredentialPath
    )

    $directory = Get-XacionaSecretsDirectory
    foreach ($path in @($AppCredentialPath, $MigratorCredentialPath)) {
        if (-not ([System.IO.Path]::GetFullPath($path)).StartsWith($directory.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'A credential index entry resolves outside the protected XACIONA secrets directory.'
        }
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw 'A credential index entry references a missing protected credential.'
        }
    }

    $index = [ordered]@{
        schema_version = 1
        provider = 'windows-dpapi'
        protection_scope = 'CurrentUser'
        updated_utc = [DateTime]::UtcNow.ToString('o')
        credentials = [ordered]@{
            postgres_bootstrap = [ordered]@{
                role = 'postgres'
                file = 'postgresql-superuser-bootstrap.dpapi'
                purpose = 'Provisioning and controlled database administration only'
            }
            xaciona_migrator = [ordered]@{
                role = 'xaciona_migrator'
                file = [System.IO.Path]::GetFileName($MigratorCredentialPath)
                purpose = 'Schema migrations; may SET ROLE xaciona_owner'
            }
            xaciona_app = [ordered]@{
                role = 'xaciona_app'
                file = [System.IO.Path]::GetFileName($AppCredentialPath)
                purpose = 'Normal application database connection'
            }
        }
    }
    $target = Join-Path $directory 'postgresql-credential-index.json'
    if (Test-Path -LiteralPath $target) {
        $targetItem = Get-Item -LiteralPath $target -Force
        if ($targetItem.PSIsContainer -or (($targetItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw 'The PostgreSQL credential index must be a regular file, not a directory or reparse point.'
        }
    }
    $temporary = Join-Path $directory ('.postgresql-credential-index.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [System.IO.File]::WriteAllText($temporary, ($index | ConvertTo-Json -Depth 5), [System.Text.UTF8Encoding]::new($false))
        Set-XacionaPrivateFileAcl -LiteralPath $temporary
        Move-Item -LiteralPath $temporary -Destination $target -Force | Out-Null
        Set-XacionaPrivateFileAcl -LiteralPath $target
    }
    finally {
        if (Test-Path -LiteralPath $temporary -PathType Leaf) {
            Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
        }
    }
    return $target
}

function ConvertTo-XacionaSqlLiteral {
    [CmdletBinding()]
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Value)
    return "'" + $Value.Replace("'", "''") + "'"
}

Export-ModuleMember -Function @(
    'Get-XacionaCredentialFileName',
    'Get-XacionaSecretsDirectory',
    'ConvertTo-XacionaSecretPlainText',
    'Get-XacionaProtectedCredential',
    'Get-OrCreate-XacionaProtectedCredential',
    'Write-XacionaCredentialIndex',
    'ConvertTo-XacionaSqlLiteral'
)
