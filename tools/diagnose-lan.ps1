# SPECRI host-side LAN diagnostics. Read-only: does not alter firewall, certificates or network settings.
# Copyright (C) 2026 darshseraphic. SPDX-License-Identifier: AGPL-3.0-only
[CmdletBinding()]
param(
    [string]$OutputPath = (Join-Path $env:TEMP ("specri-host-diagnostics-{0}.json" -f (Get-Date -Format 'yyyyMMdd-HHmmss')))
)
$ErrorActionPreference = 'Continue'

function Get-TcpProbe([string]$HostName, [int]$Port) {
    try {
        $result = Test-NetConnection -ComputerName $HostName -Port $Port -WarningAction SilentlyContinue
        return [pscustomobject]@{ host = $HostName; port = $Port; reachable = [bool]$result.TcpTestSucceeded }
    } catch {
        return [pscustomobject]@{ host = $HostName; port = $Port; reachable = $false; error = $_.Exception.Message }
    }
}

$adapters = @()
try {
    $adapters = @(Get-NetAdapter -ErrorAction Stop | Where-Object Status -eq 'Up' | ForEach-Object {
        $adapter = $_
        $addresses = @(Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } | ForEach-Object { $_.IPAddress })
        [pscustomobject]@{ name = $adapter.Name; interfaceDescription = $adapter.InterfaceDescription; status = $adapter.Status.ToString(); linkSpeed = $adapter.LinkSpeed; ipv4 = $addresses }
    })
} catch { $adapters = @([pscustomobject]@{ error = $_.Exception.Message }) }

$profiles = @()
try { $profiles = @(Get-NetConnectionProfile -ErrorAction Stop | Select-Object InterfaceAlias, NetworkCategory, IPv4Connectivity) } catch { $profiles = @() }
$firewall = @()
try { $firewall = @(Get-NetFirewallProfile | Select-Object Name, Enabled, DefaultInboundAction, DefaultOutboundAction) } catch { $firewall = @() }
$listeners = @()
try {
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
        Where-Object { $_.LocalPort -in @(9393, 9394, 7880, 7881) } |
        Select-Object LocalAddress, LocalPort, OwningProcess)
} catch { $listeners = @() }
$udpMediaEndpoints = 0
try { $udpMediaEndpoints = @(Get-NetUDPEndpoint -ErrorAction Stop | Where-Object { $_.LocalPort -ge 50000 -and $_.LocalPort -le 60000 }).Count } catch { }

$dataDir = if ($env:SPECRI_DATA_DIR) { $env:SPECRI_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'SPECRI\data' }
$rootCert = Join-Path $dataDir 'certs\root-ca.cer'
$rootFingerprint = $null
if (Test-Path $rootCert) {
    try { $rootFingerprint = (Get-FileHash -Path $rootCert -Algorithm SHA256).Hash } catch { }
}

$dockerAvailable = [bool](Get-Command docker -ErrorAction SilentlyContinue)
$dockerInfoOk = $false
$livekitContainer = $null
if ($dockerAvailable) {
    docker info *> $null
    $dockerInfoOk = ($LASTEXITCODE -eq 0)
    if ($dockerInfoOk) {
        $dockerLine = docker ps -a --filter 'name=^specri-livekit$' --format '{{.Names}}|{{.Image}}|{{.Status}}'
        if ($dockerLine) {
            $parts = $dockerLine -split '\|', 3
            $livekitContainer = [pscustomobject]@{ name = $parts[0]; image = $parts[1]; status = $parts[2] }
        }
    }
}

$portProbes = @(
    (Get-TcpProbe '127.0.0.1' 9393),
    (Get-TcpProbe '127.0.0.1' 9394),
    (Get-TcpProbe '127.0.0.1' 7880),
    (Get-TcpProbe '127.0.0.1' 7881)
)

$report = [ordered]@{
    schemaVersion = '1.0'
    generatedAt = (Get-Date).ToString('o')
    machine = $env:COMPUTERNAME
    os = (Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber)
    powershell = $PSVersionTable.PSVersion.ToString()
    nodeVersion = (& node --version 2>$null)
    adapters = $adapters
    networkProfiles = $profiles
    firewallProfiles = $firewall
    specriTcpListeners = $listeners
    localhostTcpProbes = $portProbes
    livekit = [ordered]@{
        dockerCliAvailable = $dockerAvailable
        dockerDaemonRunning = $dockerInfoOk
        container = $livekitContainer
        localUdpMediaEndpointCount = $udpMediaEndpoints
        udpEndpointNote = 'An empty UDP endpoint count while idle does not prove that media ports are blocked. Verify UDP reachability using an actual WebRTC/SFU call.'
    }
    tls = [ordered]@{
        rootCertificatePresent = (Test-Path $rootCert)
        rootCertificateSha256 = $rootFingerprint
        rootCertificatePath = $rootCert
        privateKeysExported = $false
    }
    limitations = @(
        'This host-side report cannot prove that a phone can reach the host over Wi-Fi.',
        'This script does not change firewall settings or probe remote devices.',
        'AP/client isolation must be checked from a second device or the access point configuration.',
        'Actual WebRTC packet loss, jitter and media latency require a live call and WebRTC getStats / LiveKit diagnostics.'
    )
}

$json = $report | ConvertTo-Json -Depth 8
$json | Set-Content -Path $OutputPath -Encoding UTF8
Write-Host ''
Write-Host 'SPECRI host diagnostics complete' -ForegroundColor Cyan
Write-Host "Report: $OutputPath"
Write-Host "Active adapters: $($adapters.Count)"
Write-Host "SPECRI listeners: $($listeners.Count)"
Write-Host "Root CA present: $(Test-Path $rootCert)"
Write-Host "LiveKit Docker daemon: $dockerInfoOk"
Write-Host ''
Write-Host 'Review the JSON before sharing it. It can contain your computer name, private LAN IPs, adapter names and network profile names.' -ForegroundColor Yellow
