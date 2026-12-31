Set-StrictMode -Version Latest

$script:VolumeKeys = @('postgres-data', 'xaciona-data', 'admin-secret',
    'migrator-secret', 'app-secret', 'server-tls', 'ca-public')

function Invoke-XacionaDockerRead {
    param([string[]]$Arguments)
    $previous = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = @(& docker @Arguments 2>$null)
        if ($LASTEXITCODE -ne 0) { throw 'Docker inspection failed. Check Docker Desktop and Compose v2.' }
        return ($output -join [Environment]::NewLine)
    }
    finally { $ErrorActionPreference = $previous }
}

function Get-XacionaComposeConfig {
    param([string]$Project)
    $arguments = @('compose')
    if ($Project) { $arguments += @('-p', $Project) }
    $arguments += @('config', '--format', 'json')
    $json = Invoke-XacionaDockerRead $arguments
    try { return ($json | ConvertFrom-Json -ErrorAction Stop) }
    catch { throw 'Compose did not return a valid configuration.' }
}

function Assert-XacionaComposeStorage {
    param($Config, [string]$Root)
    $project = [string]$Config.name
    if ($project -notmatch '^[a-z0-9][a-z0-9_-]*$') { throw 'Invalid Compose project identity.' }
    $serviceNames = @($Config.services.PSObject.Properties.Name)
    if ($serviceNames.Count -ne 4 -or
        @($serviceNames | Where-Object { $_ -notin @('initialize-secrets', 'db', 'migrate', 'xaciona') }).Count) {
        throw 'Unexpected Compose services. Use the reviewed XACIONA deployment configuration.'
    }
    foreach ($key in $script:VolumeKeys) {
        $volume = $Config.volumes.PSObject.Properties[$key]
        if (-not $volume -or $volume.Value.name -ne ($project + '_' + $key)) {
            throw "Unexpected Compose volume mapping for $key."
        }
        $v = $volume.Value
        if (($v.PSObject.Properties['external'] -and $v.external) -or
            ($v.PSObject.Properties['driver_opts'] -and $v.driver_opts) -or
            ($v.PSObject.Properties['driver'] -and $v.driver -ne 'local')) {
            throw "Volume $key must be a private local named volume."
        }
    }
    $expected = @{
        'initialize-secrets' = @{ 'admin-secret' = '/state/admin'; 'migrator-secret' = '/state/migrator'; 'app-secret' = '/state/app'; 'server-tls' = '/state/tls'; 'ca-public' = '/state/ca'; 'postgres-data' = '/state/postgres-data'; 'xaciona-data' = '/app/data' }
        'db' = @{ 'postgres-data' = '/var/lib/postgresql'; 'admin-secret' = '/run/admin'; 'server-tls' = '/run/tls' }
        'xaciona' = @{ 'xaciona-data' = '/app/data'; 'app-secret' = '/run/app-secret'; 'ca-public' = '/run/ca' }
        'migrate' = @{ 'xaciona-data' = '/app/data'; 'admin-secret' = '/run/admin'; 'migrator-secret' = '/run/migrator'; 'app-secret' = '/run/app'; 'ca-public' = '/run/ca' }
    }
    foreach ($service in $expected.Keys) {
        $s = $Config.services.PSObject.Properties[$service].Value
        if (-not $s) { throw "Missing Compose service $service." }
        if ($service -in @('xaciona', 'migrate') -and
            ($s.environment.XACIONA_DB_BACKEND -ne 'postgresql' -or
            $s.environment.XACIONACHAT_DATA -ne '/app/data' -or
            $s.environment.XACIONA_POSTGRES_DATA -ne '/app/data' -or
            $s.environment.XACIONA_DB_HOST -ne 'db' -or
            $s.environment.XACIONA_DB_SSL_MODE -ne 'verify-full' -or
            $s.environment.XACIONA_DB_SSL_ROOT_CERT -ne '/run/ca/ca.crt')) {
            throw "Unsafe PostgreSQL configuration for $service."
        }
        $seen = @{}
        $hbaSeen = $false
        foreach ($mount in $s.volumes) {
            if ($service -eq 'db' -and $mount.type -eq 'bind' -and
                $mount.target -eq '/etc/xaciona/pg_hba.conf') {
                $source = [System.IO.Path]::GetFullPath([string]$mount.source)
                $hba = [System.IO.Path]::GetFullPath((Join-Path $Root 'deployment\pg_hba.conf'))
                if (-not $source.Equals($hba, [StringComparison]::OrdinalIgnoreCase) -or
                    -not $mount.read_only) { throw 'Unexpected PostgreSQL authentication configuration mount.' }
                $hbaSeen = $true
                continue
            }
            if ($mount.type -ne 'volume' -or -not $expected[$service].ContainsKey([string]$mount.source) -or
                $expected[$service][[string]$mount.source] -ne $mount.target) {
                throw "Unexpected storage mount for $service."
            }
            $readOnly = $false
            if ($mount.PSObject.Properties['read_only']) { $readOnly = [bool]$mount.read_only }
            $requiresReadOnly = ($service -eq 'initialize-secrets' -and $mount.source -in @('postgres-data', 'xaciona-data')) -or
                ($service -in @('xaciona', 'migrate', 'db') -and $mount.source -notin @('postgres-data', 'xaciona-data'))
            if ($requiresReadOnly -and -not $readOnly) { throw "Unsafe writable mount for $service." }
            $seen[[string]$mount.source] = $true
        }
        if ($seen.Count -ne $expected[$service].Count) { throw "Incomplete storage mounts for $service." }
        if ($service -eq 'db' -and -not $hbaSeen) { throw 'Missing PostgreSQL authentication configuration mount.' }
    }
}

function Get-XacionaDockerInventory {
    param([string]$Project)
    $all = @( (Invoke-XacionaDockerRead @('volume', 'ls', '--format', '{{.Name}}')) -split '\r?\n' )
    $fingerprints = @{}
    $names = @($script:VolumeKeys | ForEach-Object { $Project + '_' + $_ } | Where-Object { $all -contains $_ })
    if ($names.Count) {
      $arguments = @('volume', 'inspect', '--format', '{{.Name}}###{{json .Labels}}###{{.CreatedAt}}') + $names
      $rows = (Invoke-XacionaDockerRead $arguments) -split '\r?\n'
      foreach ($row in $rows) {
        $parts = $row -split '###', 3
        if ($parts.Count -ne 3 -or $names -notcontains $parts[0]) { throw 'Invalid Docker volume inventory.' }
        $name = $parts[0]
        $key = $name.Substring($Project.Length + 1)
        $created = $parts[2]
        try { $labels = $parts[1] | ConvertFrom-Json -ErrorAction Stop }
        catch { throw "Invalid Docker volume labels for $name." }
        if ($labels.'com.docker.compose.project' -ne $Project -or
            $labels.'com.docker.compose.volume' -ne $key -or
            [string]::IsNullOrWhiteSpace($created)) {
            throw "Conflicting Docker volume $name. Preserve it and inspect its ownership."
        }
        $fingerprints[$key] = $Project + '|' + $key + '|' + $created
      }
      if ($fingerprints.Count -ne $names.Count) { throw 'Incomplete Docker volume inventory.' }
    }
    $ids = @( (Invoke-XacionaDockerRead @('ps', '-a', '--filter', "label=com.docker.compose.project=$Project", '--format', '{{.ID}}')) -split '\r?\n' |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) } )
    return @{ Volumes = $fingerprints; Containers = $ids }
}

function Assert-XacionaContainerOwner {
    param([string[]]$Containers, [string]$Root)
    foreach ($id in $Containers) {
        $json = Invoke-XacionaDockerRead @('inspect', '--format', '{{json .Config.Labels}}', $id)
        try { $labels = $json | ConvertFrom-Json -ErrorAction Stop }
        catch { throw 'Existing Compose containers have invalid identity labels.' }
        $dir = [string]$labels.'com.docker.compose.project.working_dir'
        if ([string]::IsNullOrWhiteSpace($dir)) { throw 'Existing Compose containers have no verified working directory.' }
        try { $actual = [System.IO.Path]::GetFullPath($dir).TrimEnd('\', '/') }
        catch { throw 'Existing Compose containers have an unverified installation directory.' }
        $expected = [System.IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
        if (-not $actual.Equals($expected, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'The Compose project belongs to another XACIONA directory. Choose a separate project name.'
        }
    }
}

function Read-XacionaInstallMarker {
    param([string]$Path)
    foreach ($candidate in @((Split-Path -Parent $Path), $Path)) {
        if (Test-Path -LiteralPath $candidate) {
            $item = Get-Item -LiteralPath $candidate -Force
            if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'Installation state must not be a link or junction.'
            }
        }
    }
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try {
        $marker = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        if ($marker.version -ne 1 -or $marker.phase -notin @('initializing', 'ready') -or
            -not $marker.project -or -not $marker.root -or -not $marker.volumes) { throw 'Invalid marker' }
        return $marker
    }
    catch { throw 'Invalid XACIONA installation marker. Preserve deployment-state and inspect it before retrying.' }
}

function Write-XacionaInstallMarker {
    param([string]$Path, [string]$Root, [string]$Project, [string]$Phase, $Volumes)
    $directory = Split-Path -Parent $Path
    [void][System.IO.Directory]::CreateDirectory($directory)
    $temp = Join-Path $directory ([guid]::NewGuid().ToString('N') + '.tmp')
    try {
        $json = @{ version = 1; root = $Root; project = $Project; phase = $Phase; volumes = $Volumes } |
            ConvertTo-Json -Depth 5
        [System.IO.File]::WriteAllText($temp, $json, [System.Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $Path) {
            # Windows may briefly hold the marker open (for example, during
            # scanning). Retry only sharing/locking or replace-in-use errors.
            # Keep the old marker intact if the atomic replacement fails.
            for ($attempt = 0; ; $attempt++) {
                try {
                    [System.IO.File]::Replace($temp, $Path, [System.Management.Automation.Language.NullString]::Value)
                    break
                }
                catch {
                    $cause = $_.Exception
                    while ($cause.InnerException) { $cause = $cause.InnerException }
                    $code = $cause.HResult -band 0xffff
                    if ($attempt -ge 4 -or $code -notin @(32, 33, 1175) -or
                        -not [System.IO.File]::Exists($temp) -or -not [System.IO.File]::Exists($Path)) { throw }
                    Start-Sleep -Milliseconds (50 * [math]::Pow(2, $attempt))
                }
            }
        }
        else { [System.IO.File]::Move($temp, $Path) }
    }
    finally { if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force } }
}

function Assert-XacionaInstallInventory {
    param($Marker, $Inventory, [string]$Root, [string]$Project)
    if ($Marker) {
        if ($Marker.project -ne $Project -or
            -not ([string]$Marker.root).Equals($Root, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Installation marker belongs to another directory or Compose project.'
        }
        foreach ($property in $Marker.volumes.PSObject.Properties) {
            if (-not $Inventory.Volumes.ContainsKey($property.Name) -or
                $Inventory.Volumes[$property.Name] -ne $property.Value) {
                throw "Volume $($property.Name) is missing or changed. Restore matching volumes and marker."
            }
        }
        if ($Marker.phase -eq 'ready' -and $Inventory.Volumes.Count -ne $script:VolumeKeys.Count) {
            throw 'The existing PostgreSQL installation is incomplete. Restore the matching volumes.'
        }
        if ($Inventory.Volumes.ContainsKey('postgres-data') -and
            $Inventory.Volumes.Count -ne $script:VolumeKeys.Count) {
            throw 'PostgreSQL data exists with missing application or secret volumes. Restore matching volumes.'
        }
        Assert-XacionaContainerOwner $Inventory.Containers $Root
        return
    }
    if ($Inventory.Volumes.Count -gt 0 -or $Inventory.Containers.Count -gt 0) {
        if ($Inventory.Volumes.Count -ne $script:VolumeKeys.Count -or $Inventory.Containers.Count -eq 0) {
            throw 'Existing Compose resources lack a verifiable installation marker. Preserve them and recover the matching marker or inspect the original installation.'
        }
        Assert-XacionaContainerOwner $Inventory.Containers $Root
    }
}

function Get-XacionaLegacyStorage {
    param([string]$Root)
    $paths = @((Join-Path $Root 'data'))
    foreach ($name in @('XACIONACHAT_DATA', 'XACIONA_DATA', 'OFFICECHAT_DATA')) {
        $value = [Environment]::GetEnvironmentVariable($name, 'Process')
        if (-not [string]::IsNullOrWhiteSpace($value)) {
            $paths += [System.IO.Path]::GetFullPath($value)
            break
        }
    }
    foreach ($path in $paths) {
        foreach ($file in @('officechat.db', 'officechat.db-wal', 'audit.key', 'rate_limit.key', 'totp.key')) {
            if (Test-Path -LiteralPath (Join-Path $path $file) -PathType Leaf) { return $true }
        }
    }
    return $false
}

Export-ModuleMember -Function Invoke-XacionaDockerRead, Get-XacionaComposeConfig,
    Assert-XacionaComposeStorage, Get-XacionaDockerInventory, Read-XacionaInstallMarker,
    Write-XacionaInstallMarker, Assert-XacionaInstallInventory, Get-XacionaLegacyStorage
