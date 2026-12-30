# The caller supplies a validated installation identity and exact rule scopes.
function Test-ExactRemoteScope($actual, $cidr, $maskAddress) {
    $entries=@($actual)
    $network=($cidr -split '/')[0]
    return ($entries.Count -eq 1 -and
        ([string]$entries[0] -eq $cidr -or [string]$entries[0] -eq ($network + '/' + $maskAddress)))
}
$ErrorActionPreference='Stop'
$created=@()
try {
    if ($config.installation -notmatch '^[0-9a-f]{32}$' -or $config.action -notin @('check','sync')) { exit 1 }
    if ($config.action -eq 'sync') {
        $principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
        if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 1 }
    }
    $description='XACIONA managed HTTPS ' + $config.installation
    $all=@($config.all)
    $wanted=@($config.wanted)
    if ($config.action -eq 'sync' -and !$config.public_approved -and
        @($wanted | Where-Object { $_.profile -eq 'Public' }).Count) { throw 'Public access requires consent' }
    foreach ($s in $all) {
        if ($s.id -notmatch '^[0-9a-f]{32}$' -or $s.profile -notin @('Private','Public') -or
            [int]$s.port -lt 1 -or [int]$s.port -gt 65535) { throw 'Invalid scope' }
        $ip=[Net.IPAddress]::Parse($s.address)
        $parts=@($s.subnet -split '/')
        if ($ip.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or $parts.Count -ne 2) { throw 'Invalid IPv4 scope' }
        $bytes=$ip.GetAddressBytes()
        $minimum=if ($bytes[0] -eq 10) { 8 } elseif ($bytes[0] -eq 172 -and $bytes[1] -ge 16 -and $bytes[1] -le 31) { 12 }
                 elseif ($bytes[0] -eq 192 -and $bytes[1] -eq 168) { 16 } else { 99 }
        $prefix=[int]$parts[1]
        if ($prefix -lt $minimum -or $prefix -gt 30) { throw 'Non-private subnet' }
        $network=[Net.IPAddress]::Parse($parts[0]).GetAddressBytes()
        if ($network.Length -ne 4) { throw 'Invalid subnet' }
        $maskBytes=@()
        for ($i=0; $i -lt 4; $i++) {
            $bits=[Math]::Max(0,[Math]::Min(8,$prefix-8*$i))
            $mask=(255 -shl (8-$bits)) -band 255
            $maskBytes += $mask
            if (($bytes[$i] -band $mask) -ne $network[$i]) { throw 'Subnet mismatch' }
        }
        # Windows may return a CIDR rule as a dotted netmask.
        $maskAddress=$maskBytes -join '.'
        if (!(Get-NetFirewallProfile -Name $s.profile).Enabled) { throw 'Firewall profile disabled' }
        $name='XACIONA-WEB-' + $s.id
        $rule=Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue
        if ($rule) {
            $p=$rule | Get-NetFirewallPortFilter
            $a=$rule | Get-NetFirewallAddressFilter
            $e=$rule | Get-NetFirewallApplicationFilter
            if ($rule.Description -ne $description -or $rule.Direction -ne 'Inbound' -or
                $rule.Action -ne 'Allow' -or [string]$rule.Profile -ne $s.profile -or
                $rule.Enabled -ne 'True' -or [string]$p.Protocol -notin @('TCP','6') -or
                [string]$p.LocalPort -ne [string]$s.port -or [string]$a.LocalAddress -ne $s.address -or
                !(Test-ExactRemoteScope $a.RemoteAddress $s.subnet $maskAddress) -or
                [string]$e.Program -ne $s.exe) {
                throw 'Conflicting rule'
            }
        } elseif ($config.action -eq 'check' -and $wanted.id -contains $s.id) { exit 2 }
    }
    if ($config.action -eq 'check') { exit 0 }
    foreach ($s in $wanted) {
        $name='XACIONA-WEB-' + $s.id
        if (!(Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction SilentlyContinue)) {
            New-NetFirewallRule -PolicyStore PersistentStore -Name $name -DisplayName $name -Description $description `
              -Direction Inbound -Action Allow -Enabled True -Profile $s.profile -Protocol TCP `
              -LocalPort $s.port -LocalAddress $s.address -RemoteAddress $s.subnet -Program $s.exe | Out-Null
            $created += $name
        }
    }
    foreach ($s in $all) {
        if ($wanted.id -notcontains $s.id) {
            Get-NetFirewallRule -PolicyStore PersistentStore -Name ('XACIONA-WEB-' + $s.id) -ErrorAction SilentlyContinue |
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
