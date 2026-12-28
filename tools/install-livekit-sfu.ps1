# Install the optional local LiveKit SFU and vendor its browser SDK for offline runtime.
# Copyright (C) 2026 darshseraphic — SPDX-License-Identifier: AGPL-3.0-only
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$envPath = Join-Path $projectRoot '.env'
$deployPath = Join-Path $projectRoot 'deploy'
$publicVendor = Join-Path $projectRoot 'public\vendor'
New-Item -ItemType Directory -Force -Path $deployPath, $publicVendor | Out-Null

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'Node.js/npm is required. Install Node.js 22.21+ or 24 LTS first.' }
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker Desktop is required for the optional SFU. Install Docker Desktop and enable host networking (Docker Desktop 4.34+).' }
$dockerVersion = docker info --format '{{.ServerVersion}}' 2>$null
if ($LASTEXITCODE -ne 0 -or -not $dockerVersion) { throw 'Docker Desktop is not running. Start it, enable host networking (Docker Desktop 4.34+), then rerun this installer.' }

$existing = @{}
if (Test-Path $envPath) {
    foreach ($line in Get-Content $envPath) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') { $existing[$Matches[1]] = $Matches[2] }
    }
}
$apiKey = if ($existing.SPECRI_LIVEKIT_API_KEY) { $existing.SPECRI_LIVEKIT_API_KEY } else { 'specri' }
$apiSecret = $existing.SPECRI_LIVEKIT_API_SECRET
if (-not $apiSecret -or $apiSecret.Length -lt 32) {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $apiSecret = -join ($bytes | ForEach-Object { $_.ToString('x2') })
}

$lines = if (Test-Path $envPath) { @(Get-Content $envPath | Where-Object { $_ -notmatch '^\s*(SPECRI_LIVEKIT_ENABLED|SPECRI_LIVEKIT_API_KEY|SPECRI_LIVEKIT_API_SECRET)=' }) } else { @() }
$lines += @('SPECRI_LIVEKIT_ENABLED=1', "SPECRI_LIVEKIT_API_KEY=$apiKey", "SPECRI_LIVEKIT_API_SECRET=$apiSecret")
Set-Content -Path $envPath -Value $lines -Encoding ASCII

$config = @"
port: 7880
log_level: info
rtc:
  tcp_port: 7881
  port_range_start: 50000
  port_range_end: 60000
  use_external_ip: false
keys:
  $apiKey: "$apiSecret"
"@
Set-Content -Path (Join-Path $deployPath 'livekit-server.yaml') -Value $config -Encoding ASCII

$sdkRoot = Join-Path $env:LOCALAPPDATA 'SPECRI\livekit-sdk-build'
New-Item -ItemType Directory -Force -Path $sdkRoot | Out-Null
$sdkSpecPath = Join-Path $projectRoot 'tools\livekit-sdk\package.json'
$sdkSpec = Get-Content $sdkSpecPath -Raw | ConvertFrom-Json
$sdkVersion = $sdkSpec.dependencies.'livekit-client'
if (-not $sdkVersion) { throw 'The pinned livekit-client version is missing from tools/livekit-sdk/package.json.' }
$cachePackage = [ordered]@{ name = 'specri-livekit-client-cache'; version = '1.0.0'; private = $true; dependencies = @{ 'livekit-client' = $sdkVersion } }
$cacheJson = $cachePackage | ConvertTo-Json -Depth 4
[IO.File]::WriteAllText((Join-Path $sdkRoot 'package.json'), $cacheJson, (New-Object System.Text.UTF8Encoding($false)))
Write-Host 'Downloading the LiveKit browser SDK for local/offline serving...' -ForegroundColor Cyan
npm install --prefix $sdkRoot --no-fund
npm audit --prefix $sdkRoot --omit=dev --audit-level=high
$distDirectory = Join-Path $sdkRoot 'node_modules\livekit-client\dist'
$sdk = Get-ChildItem $distDirectory -File | Where-Object { $_.Name -match 'umd.*\.js$' -or $_.Name -match '\.umd\.min\.js$' } | Sort-Object Name | Select-Object -First 1
if (-not $sdk) { throw "Could not find the LiveKit UMD browser bundle in $distDirectory. Inspect the installed package and update the copy step." }
Copy-Item $sdk.FullName (Join-Path $publicVendor 'livekit-client.umd.min.js') -Force
$licenseFile = Join-Path (Split-Path $distDirectory -Parent) 'LICENSE'
if (Test-Path $licenseFile) { Copy-Item $licenseFile (Join-Path $publicVendor 'LIVEKIT-CLIENT-LICENSE.txt') -Force }

Write-Host 'Pulling and starting the self-hosted LiveKit SFU...' -ForegroundColor Cyan
docker compose -f (Join-Path $projectRoot 'docker-compose.sfu.yml') pull
docker compose -f (Join-Path $projectRoot 'docker-compose.sfu.yml') up -d

Write-Host ''
Write-Host 'SPECRI SFU setup completed.' -ForegroundColor Green
Write-Host 'Restart SPECRI after this installer finishes.'
Write-Host 'Media signaling is proxied through SPECRI HTTPS; WebRTC media uses UDP 50000-60000 and TCP 7881.'
Write-Host 'Run Setup-Firewall.bat as Administrator on a trusted Private network to add the scoped firewall rules.'
Write-Host 'First installation requires internet access to fetch the SDK and Docker image. Runtime media remains self-hosted on the LAN.'
