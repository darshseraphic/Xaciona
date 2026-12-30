# Embedded in the elevated helper. Configuration is validated by the caller.
$ErrorActionPreference = 'Stop'
$created = @()
try {
    if ($config.id -notmatch '^[0-9a-f]{32}$' -or $config.action -notin @('add','remove','check')) { exit 1 }
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if ($config.action -ne 'check' -and !$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 1 }
    if (!(Get-NetFirewallProfile -Name Private).Enabled) { exit 1 }
    $specs = @(
        @{ suffix='HTTPS'; protocol='TCP'; local=$config.address; port=[int]$config.port },
        @{ suffix='MDNS'; protocol='UDP'; local='224.0.0.251'; port=5353 }
    )
    if ($config.https_only) { $specs = @($specs | Where-Object { $_.suffix -eq 'HTTPS' }) }
    $description = 'XACIONA managed private LAN ' + $config.id
    foreach ($spec in $specs) {
        $name = 'XACIONA-LAN-' + $config.id + '-' + $spec.suffix
        $rule = Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue
        if ($config.action -eq 'check' -and !$rule) { exit 2 }
        if ($rule) {
            $portFilter = $rule | Get-NetFirewallPortFilter
            $addrFilter = $rule | Get-NetFirewallAddressFilter
            $appFilter = $rule | Get-NetFirewallApplicationFilter
            $protocol = if ($spec.protocol -eq 'TCP') { 'TCP' } else { 'UDP' }
            if ($rule.Description -ne $description -or $rule.Direction -ne 'Inbound' -or
                $rule.Action -ne 'Allow' -or $rule.Profile -ne 'Private' -or $rule.Enabled -ne 'True' -or
                [string]$portFilter.Protocol -notin @($protocol, $(if ($protocol -eq 'TCP') {'6'} else {'17'})) -or
                [string]$portFilter.LocalPort -ne [string]$spec.port -or
                [string]$addrFilter.LocalAddress -ne [string]$spec.local -or
                [string]$addrFilter.RemoteAddress -ne [string]$config.subnet -or
                [string]$appFilter.Program -ne [string]$config.exe) { throw 'Conflicting firewall rule.' }
        }
        if ($config.action -eq 'add' -and !$rule) {
            New-NetFirewallRule -PolicyStore PersistentStore -Name $name -DisplayName $name `
                -Description $description -Direction Inbound -Action Allow -Enabled True `
                -Profile Private -Protocol $spec.protocol -LocalPort $spec.port -LocalAddress $spec.local `
                -RemoteAddress $config.subnet -Program $config.exe | Out-Null
            $created += $name
        }
    }
    # Validate all existing rules before removing any of them.
    if ($config.action -eq 'remove') {
        foreach ($spec in $specs) {
            $name = 'XACIONA-LAN-' + $config.id + '-' + $spec.suffix
            Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue |
                Remove-NetFirewallRule -ErrorAction Stop
        }
    }
    exit 0
} catch {
    foreach ($name in $created) {
        Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue |
            Remove-NetFirewallRule -ErrorAction SilentlyContinue
    }
    exit 1
}
