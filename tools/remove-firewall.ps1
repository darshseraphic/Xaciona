# SPECRI firewall helper — Copyright (C) 2026 darshseraphic — AGPL-3.0-only
$ErrorActionPreference = 'Stop'
$ruleName = 'SPECRI LAN Access (Private Networks)'
$mediaRuleName = 'SPECRI LiveKit Media (Private Networks)'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments
    exit
}
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Get-NetFirewallRule -DisplayName $mediaRuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Write-Host 'SPECRI firewall rule removed.' -ForegroundColor Green
