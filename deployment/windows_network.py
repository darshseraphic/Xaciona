"""Read-only Windows network diagnostics. No credentials or configuration changes."""
import json
import os
from pathlib import Path
import socket
import subprocess
import threading

from deployment import windows_hosts as hosts, windows_native_runtime as rt
from deployment import windows_tailscale as tail, windows_web_tls as web


def adapters():
    """Inventory Windows adapters without changing profiles or routes."""
    script = r"""
$ErrorActionPreference='Stop'
$profiles=@(Get-NetConnectionProfile -ErrorAction SilentlyContinue)
$routes=@(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
  Where-Object { $_.State -eq 'Alive' } | Sort-Object RouteMetric)
$addresses=@(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
  Where-Object { $_.AddressState -eq 'Preferred' -and -not $_.SkipAsSource })
$items=@(Get-NetAdapter -IncludeHidden | ForEach-Object {
  $a=$_; $idx=$a.InterfaceIndex
  $p=@($profiles | Where-Object InterfaceIndex -eq $idx | Select-Object -First 1)
  $r=@($routes | Where-Object InterfaceIndex -eq $idx | Select-Object -First 1)
  $ips=@($addresses | Where-Object InterfaceIndex -eq $idx |
    ForEach-Object { @{address=$_.IPAddress; prefix=$_.PrefixLength} })
  @{index=$idx; name=$a.Name; guid=[string]$a.InterfaceGuid; type=[string]$a.MediaType; interface_type=[int]$a.InterfaceType;
    active=($a.Status -eq 'Up'); physical=([bool]$a.HardwareInterface -and -not [bool]$a.Virtual);
    profile=$(if ($p.Count) {[string]$p[0].NetworkCategory} else {'Unknown'});
    network_name=$(if ($p.Count) {[string]$p[0].Name} else {''});
    gateway=$(if ($r.Count) {[string]$r[0].NextHop} else {''}); addresses=$ips}
})
ConvertTo-Json -InputObject $items -Depth 5 -Compress
"""
    try:
        result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=8, check=True)
        rows = json.loads(result.stdout.decode("utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError()
        return rows
    except (OSError, ValueError, subprocess.SubprocessError):
        raise rt.NativeError("Windows adapter inventory is unavailable or timed out.") from None


def lan_addresses(rows, *, public=False):
    from deployment import windows_lan as lan
    result = []
    for row in rows:
        if not row.get("active") or not row.get("physical") or row.get("interface_type") not in (6, 71):
            continue
        profile = row.get("profile")
        if profile != "Private" and not (public and profile == "Public"):
            continue
        for item in row.get("addresses", []):
            try:
                address, subnet = lan.interface(item["address"], item["prefix"])
            except (ValueError, KeyError, rt.NativeError):
                continue
            result.append({"index": int(row["index"]), "name": row["name"],
                           "type": "Wi-Fi" if row["interface_type"] == 71 else "Ethernet",
                           "address": address, "subnet": subnet, "profile": profile,
                           "gateway": row.get("gateway", ""), "network_name": row.get("network_name", ""),
                           "guid": row.get("guid", "")})
    return sorted(result, key=lambda r: (r["index"], r["address"]))


def _powershell():
    script = r"""
$ErrorActionPreference='Stop'
$profiles = @(Get-NetConnectionProfile | ForEach-Object {
  $p=$_; Get-NetIPAddress -InterfaceIndex $p.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.AddressState -eq 'Preferred' -and -not $_.SkipAsSource } |
    ForEach-Object { @{index=$p.InterfaceIndex; profile=[string]$p.NetworkCategory;
       address=$_.IPAddress; prefix=$_.PrefixLength} }
})
$listeners = @(Get-NetTCPConnection -State Listen -LocalPort 8484 -ErrorAction SilentlyContinue |
  ForEach-Object { @{address=$_.LocalAddress; port=$_.LocalPort; pid=$_.OwningProcess} })
$rules = @(Get-NetFirewallRule -Name @('XACIONA-LAN-*','XACIONA-WEB-*') -ErrorAction SilentlyContinue |
  ForEach-Object { $r=$_; $a=$r | Get-NetFirewallAddressFilter
    @{name=$r.Name; enabled=[string]$r.Enabled; profile=[string]$r.Profile;
      local=[string]$a.LocalAddress; remote=[string]$a.RemoteAddress} })
$routes = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
  ForEach-Object { @{index=$_.InterfaceIndex; metric=$_.RouteMetric} })
$firewall = @(Get-NetFirewallProfile | ForEach-Object { @{name=[string]$_.Name; enabled=[string]$_.Enabled} })
@{profiles=$profiles; listeners=$listeners; rules=$rules; routes=$routes; firewall=$firewall} |
  ConvertTo-Json -Depth 5 -Compress
"""
    try:
        result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=30, check=True)
        return json.loads(result.stdout.decode("utf-8-sig"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def resolve(name):
    result = []
    def lookup():
        try:
            result.extend(sorted({row[4][0] for row in socket.getaddrinfo(name, None)}))
        except OSError:
            pass
    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(3)
    return result if not thread.is_alive() else []


def mdns_lookup(name):
    """Query multicast DNS without advertising or changing local name settings."""
    try:
        from zeroconf import DNSOutgoing, DNSQuestion, IPVersion, Zeroconf
        import time
        zc = Zeroconf(ip_version=IPVersion.V4Only)
        try:
            query = DNSOutgoing(0)
            for kind in (1, 28):
                query.add_question(DNSQuestion(name.rstrip(".") + ".", kind, 1))
            zc.send(query)
            time.sleep(1)
            return sorted({socket.inet_ntop(socket.AF_INET if kind == 1 else socket.AF_INET6, record.address)
                           for kind in (1, 28)
                           for record in zc.cache.get_all_by_details(name.rstrip(".") + ".", kind, 1)})
        finally:
            zc.close()
    except Exception:
        return None


def public_cert(home, namespace="web-tls"):
    """Read public certificate metadata only, never a private key or DPAPI blob."""
    from cryptography import x509
    root = Path(home) / namespace
    try:
        pointer = json.loads((root / "active.json").read_text(encoding="utf-8"))
        if namespace == "web-tls":
            path = root / "certificates" / web._read_id(pointer["certificate"])
        else:
            path = root / "leaves" / web._read_id(pointer["leaf"])
        cert = x509.load_pem_x509_certificate((path / "server.pem").read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return {"dns": san.get_values_for_type(x509.DNSName),
                "ips": [str(ip) for ip in san.get_values_for_type(x509.IPAddress)],
                "expires": cert.not_valid_after_utc.isoformat()}
    except (OSError, ValueError, KeyError, TypeError, x509.ExtensionNotFound, rt.NativeError):
        return None


def report(home):
    data = _powershell()
    print("Host:", socket.gethostname())
    try:
        for adapter in adapters():
            print(f"Adapter {adapter['name']}: type={adapter['type']} active={adapter['active']} "
                  f"physical={adapter['physical']} profile={adapter['profile']} gateway={adapter['gateway'] or 'none'} "
                  f"IPv4={adapter['addresses']}")
    except rt.NativeError as exc:
        print(exc)
    if data is None:
        print("Windows network inventory unavailable. Check PowerShell network permissions.")
    else:
        for item in data["profiles"]:
            print(f"Interface {item['index']}: {item['address']}/{item['prefix']} ({item['profile']})")
        for item in data["listeners"]:
            print(f"HTTPS listener: {item['address']}:{item['port']} (PID {item['pid']})")
        if not data["listeners"]:
            print("No port 8484 listener found.")
        for item in data["rules"]:
            print(f"Firewall: {item['name']} enabled={item['enabled']} profile={item['profile']}")
        if not data["rules"]:
            print("No XACIONA-managed LAN firewall rules found.")
        for item in data["routes"]:
            print(f"IPv4 default route: interface {item['index']} metric {item['metric']}")
        for item in data["firewall"]:
            print(f"Windows Firewall {item['name']}: {item['enabled']}")
        if any(item["profile"] == "Public" for item in data["profiles"]):
            print("Public profiles require explicit --lan consent. Only approve networks you trust.")
    print("Windows resolution of xaciona.local:", ", ".join(resolve(web.PRIMARY)) or "unresolved")
    mdns = mdns_lookup(web.PRIMARY)
    print("mDNS xaciona.local:", "unavailable" if mdns is None else ", ".join(mdns) or "no answer")
    print("Windows hosts resolution does not prove remote mDNS. Direct IP access requires no mDNS.")
    for namespace in ("web-tls", "lan-access-v3", "lan-access-v2", "lan-tls", "wildcard-tls"):
        cert = public_cert(home, namespace)
        if cert:
            print(f"Public certificate {namespace}: DNS={cert['dns']} IP={cert['ips']} expires={cert['expires']}")
    print("Tailscale:", tail.status()["state"])
    try:
        marker = json.loads((Path(home) / "installation.json").read_text(encoding="utf-8"))
        port = int(marker["port"])
        if not 1 <= port <= 65535:
            raise ValueError()
        command = (f"Get-NetTCPConnection -State Listen -LocalPort {port} -ErrorAction SilentlyContinue | "
                   "Select-Object LocalAddress,LocalPort | ConvertTo-Json -Compress")
        result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, timeout=10, check=True)
        print(f"Private PostgreSQL port {port} listeners:", result.stdout.decode("utf-8-sig").strip() or "none")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("Private PostgreSQL listener configuration unavailable.")
    print("Remote reachability, client CA trust and Wi-Fi isolation require a separate device.")
