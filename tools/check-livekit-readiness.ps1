# SPECRI LiveKit readiness diagnostics. Read-only; does not start/stop containers or edit .env.
# Copyright (C) 2026 darshseraphic. SPDX-License-Identifier: AGPL-3.0-only
[CmdletBinding()]
param([string]$OutputPath = (Join-Path $env:TEMP ("specri-livekit-check-{0}.json" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))))
$ErrorActionPreference = 'Continue'

function Test-TcpPort([int]$Port) {
    try { return [bool](Test-NetConnection 127.0.0.1 -Port $Port -WarningAction SilentlyContinue).TcpTestSucceeded }
    catch { return $false }
}

$dockerAvailable = [bool](Get-Command docker -ErrorAction SilentlyContinue)
$dockerReady = $false
$container = $null
$containerInspect = $null
if ($dockerAvailable) {
    docker info *> $null
    $dockerReady = ($LASTEXITCODE -eq 0)
    if ($dockerReady) {
        $raw = docker inspect specri-livekit 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw) {
            $containerInspect = ($raw | ConvertFrom-Json)[0]
            $container = [pscustomobject]@{
                name = $containerInspect.Name.TrimStart('/')
                image = $containerInspect.Config.Image
                state = $containerInspect.State.Status
                running = [bool]$containerInspect.State.Running
                restartCount = $containerInspect.RestartCount
                networkMode = $containerInspect.HostConfig.NetworkMode
            }
        }
    }
}

$envPath = Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..')).Path '.env'
$envText = if (Test-Path $envPath) { Get-Content $envPath -Raw } else { '' }
$enabled = $envText -match '(?m)^\s*SPECRI_LIVEKIT_ENABLED\s*=\s*1\s*$'
$apiKeyPresent = $envText -match '(?m)^\s*SPECRI_LIVEKIT_API_KEY\s*=\s*\S+'
$apiSecretPresent = $envText -match '(?m)^\s*SPECRI_LIVEKIT_API_SECRET\s*=\s*\S{32,}'
$configPath = Join-Path (Resolve-Path (Join-Path $PSScriptRoot '..')).Path 'deploy\livekit-server.yaml'
$udpEndpoints = 0
try { $udpEndpoints = @(Get-NetUDPEndpoint | Where-Object { $_.LocalPort -ge 50000 -and $_.LocalPort -le 60000 }).Count } catch { }

$report = [ordered]@{
    schemaVersion = '1.0'
    generatedAt = (Get-Date).ToString('o')
    dockerCliAvailable = $dockerAvailable
    dockerDaemonRunning = $dockerReady
    livekitEnabledInEnv = $enabled
    apiKeyConfigured = $apiKeyPresent
    apiSecretConfigured = $apiSecretPresent
    livekitConfigFilePresent = (Test-Path $configPath)
    container = $container
    localhostTcp7880 = (Test-TcpPort 7880)
    localhostTcp7881 = (Test-TcpPort 7881)
    activeUdpMediaEndpointCount = $udpEndpoints
    notes = @(
        'The script intentionally never prints API keys, API secrets, tokens, .env contents or container logs.',
        'TCP 7880/7881 checks do not prove remote-client reachability.',
        'UDP endpoints may not appear until an active media call; a count of zero while idle is not a failure.',
        'A successful check requires at least eight real browser participants and confirmation that tracks are forwarded through the SFU.'
    )
}
$report | ConvertTo-Json -Depth 8 | Set-Content -Path $OutputPath -Encoding UTF8
Write-Host "SPECRI LiveKit readiness report: $OutputPath" -ForegroundColor Cyan
Write-Host "Docker ready: $dockerReady | Enabled: $enabled | Container running: $($container.running) | Config: $(Test-Path $configPath)"
Write-Host 'This is a host readiness check, not an SFU media-capacity test.' -ForegroundColor Yellow
