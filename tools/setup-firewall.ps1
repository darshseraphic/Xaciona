# SPECRI firewall helper — Copyright (C) 2026 darshseraphic — AGPL-3.0-only
$ErrorActionPreference = 'Stop'
$ruleName = 'SPECRI LAN Access (Private Networks)'

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host 'Requesting administrator permission to add a narrowly scoped firewall rule...'
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments
    exit
}

if (-not (Get-Command New-NetFirewallRule -ErrorAction SilentlyContinue)) {
    throw 'Windows Defender Firewall PowerShell cmdlets are unavailable. Use Windows Defender Firewall with Advanced Security to create the rule manually.'
}

$profiles = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue)
$privateProfiles = @($profiles | Where-Object { $_.NetworkCategory -eq 'Private' })
if ($privateProfiles.Count -eq 0) {
    Write-Warning 'No active Private network profile was detected. The rule will apply only if you later mark your trusted home/office network as Private. SPECRI will not change a Public profile automatically.'
} else {
    Write-Host ('Private network(s): ' + (($privateProfiles | ForEach-Object { $_.Name }) -join ', '))
}

Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Get-NetFirewallRule -DisplayName 'SPECRI LiveKit Media (Private Networks)' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule `
    -DisplayName $ruleName `
    -Description 'Allows SPECRI TCP access from the local subnet only, on Private firewall profiles.' `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort '9393-9405,7881' `
    -RemoteAddress LocalSubnet `
    -Profile Private `
    -EdgeTraversalPolicy Block | Out-Null

Write-Host ''
Write-Host 'SPECRI firewall rule installed.' -ForegroundColor Green
New-NetFirewallRule `
    -DisplayName 'SPECRI LiveKit Media (Private Networks)' `
    -Description 'Allows optional local LiveKit SFU UDP media from the local subnet only.' `
    -Direction Inbound `
    -Action Allow `
    -Protocol UDP `
    -LocalPort '50000-60000' `
    -RemoteAddress LocalSubnet `
    -Profile Private `
    -EdgeTraversalPolicy Block | Out-Null

Write-Host 'Scope: Private firewall profiles, TCP ports 9393–9404 and 7881; UDP ports 50000–60000; remote LocalSubnet only.'
Write-Host 'The rule does not open SPECRI to Public networks or the internet.'
Write-Host 'If your .env uses a custom PORT outside 9393–9404, adjust the rule accordingly.'
