[CmdletBinding()]
param([switch]$Check, [switch]$PrepareOnly)

$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..')).TrimEnd('\', '/')
$markerPath = Join-Path $root 'deployment-state\compose-install.json'
Import-Module (Join-Path $PSScriptRoot 'Xaciona.ComposeInstall.psm1') -Force
Push-Location $root
try {
    if (Test-Path -LiteralPath (Join-Path $root 'deployment-state\compose-install-unix')) {
        throw 'This installation has Unix-managed state. Use its original setup procedure.'
    }
    if (-not (Get-Command docker -CommandType Application -ErrorAction SilentlyContinue)) {
        throw 'Docker was not found. Install and start Docker Desktop with Compose v2.'
    }
    Invoke-XacionaDockerRead @('compose', 'version', '--short') | Out-Null
    Invoke-XacionaDockerRead @('info', '--format', '{{.ServerVersion}}') | Out-Null

    $marker = Read-XacionaInstallMarker $markerPath
    $configured = Get-XacionaComposeConfig
    $explicit = -not [string]::IsNullOrWhiteSpace($env:XACIONA_PROJECT_NAME) -or
                -not [string]::IsNullOrWhiteSpace($env:COMPOSE_PROJECT_NAME)
    $envFile = Join-Path $root '.env'
    if (Test-Path -LiteralPath $envFile -PathType Leaf) {
        $explicit = $explicit -or [bool](Select-String -LiteralPath $envFile -Quiet -Pattern '^\s*(XACIONA_PROJECT_NAME|COMPOSE_PROJECT_NAME)\s*=\s*[^\s#]+')
    }
    if ($marker) {
        $project = [string]$marker.project
        if ($project -notmatch '^[a-z0-9][a-z0-9_-]*$' -or
            -not ([string]$marker.root).Equals($root, [StringComparison]::OrdinalIgnoreCase) -or
            ($explicit -and $configured.name -ne $project)) {
            throw 'Installation marker conflicts with this directory or configured Compose project. Preserve the installation and inspect deployment-state.'
        }
    }
    elseif ($explicit) { $project = [string]$configured.name }
    else {
        # An older direct Compose installation may use the default project.
        # Adopt it only when its containers identify this directory.
        $defaultInventory = Get-XacionaDockerInventory ([string]$configured.name)
        if ($defaultInventory.Volumes.Count -or $defaultInventory.Containers.Count) {
            $project = [string]$configured.name
        }
        else { $project = 'xaciona-' + [guid]::NewGuid().ToString('N') }
    }
    if ($project -notmatch '^[a-z0-9][a-z0-9_-]*$') { throw 'Invalid Compose project name.' }
    $config = Get-XacionaComposeConfig $project
    if ($config.name -ne $project) { throw 'Compose returned an unexpected project identity.' }
    Assert-XacionaComposeStorage $config $root
    $inventory = Get-XacionaDockerInventory $project
    Assert-XacionaInstallInventory $marker $inventory $root $project

    if (Get-XacionaLegacyStorage $root) {
        Write-Host 'Legacy SQLite storage detected and preserved. PostgreSQL will use separate named volumes; no data will be imported.'
    }
    if ($Check) {
        Write-Host "PostgreSQL Compose storage and project identity validated for $project. No services were started."
        return
    }

    if (-not $marker) {
        Write-XacionaInstallMarker $markerPath $root $project 'initializing' $inventory.Volumes
    }
    $arguments = @('compose', '-p', $project, 'up', '--build', '-d', '--wait', '--wait-timeout', '240')
    if ($PrepareOnly) { $arguments += 'migrate' }
    & docker @arguments
    $upExit = $LASTEXITCODE
    # Record even a partial start so retries can detect replaced volumes.
    $after = Get-XacionaDockerInventory $project
    Assert-XacionaInstallInventory (Read-XacionaInstallMarker $markerPath) $after $root $project
    if ($upExit -ne 0 -or $after.Volumes.Count -ne 7) {
        Write-XacionaInstallMarker $markerPath $root $project 'initializing' $after.Volumes
        # Show service state without printing environment variables or secrets.
        & docker compose -p $project ps -a
        throw 'PostgreSQL deployment did not complete. Preserve deployment-state and volumes; inspect the Compose service logs before retrying.'
    }
    Write-XacionaInstallMarker $markerPath $root $project 'ready' $after.Volumes
    Write-Host "PostgreSQL installation $project is ready."
    Write-Host "Use docker compose -p $project for status, backup and administration. See docs/DOCKER-DEPLOYMENT.md."
    if (-not $PrepareOnly) { Write-Host 'Open http://127.0.0.1:8000 unless you configured a different port.' }
}
catch {
    Write-Host ("XACIONA setup stopped. " + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
finally { Pop-Location }
