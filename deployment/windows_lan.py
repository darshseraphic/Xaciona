"""Explicit, private-subnet Windows HTTPS access. Never changes PostgreSQL.

The LAN CA is separate from the loopback CA. The firewall permits only the
selected private interface/subnet; an ASGI guard independently checks peers.
"""
import ipaddress
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

from deployment import windows_hosts as hosts, windows_native_runtime as rt, windows_web_tls as web

PRIVATE = tuple(ipaddress.ip_network(x) for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def interface(address, prefix):
    ip = ipaddress.ip_address(address)
    if ip.version != 4 or not any(ip in n for n in PRIVATE) or not 1 <= int(prefix) <= 30:
        raise rt.NativeError("LAN access requires a private IPv4 interface with a valid subnet.")
    network = ipaddress.ip_network(f"{ip}/{int(prefix)}", strict=False)
    if not any(network.subnet_of(n) for n in PRIVATE) or ip in (network.network_address, network.broadcast_address):
        raise rt.NativeError("The selected LAN subnet is not wholly private.")
    return str(ip), str(network)


def candidates():
    script = r"""
$ErrorActionPreference='Stop'
$adapters = @(Get-NetAdapter -Physical | Where-Object {
  $_.Status -eq 'Up' -and $_.HardwareInterface -and -not $_.Virtual -and $_.InterfaceType -in @(6,71)
})
$profiles = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue)
$routes = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
  Where-Object { $_.State -eq 'Alive' })
$items = @($adapters | ForEach-Object {
  $adapter=$_; $idx=$adapter.InterfaceIndex
  $matchingProfiles=@($profiles | Where-Object InterfaceIndex -eq $idx)
  if ($matchingProfiles.Count -ne 1) { return }
  $ipif=Get-NetIPInterface -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue
  $route=@($routes | Where-Object InterfaceIndex -eq $idx | Sort-Object RouteMetric | Select-Object -First 1)
  $metric=if ($route.Count -and $ipif) { [int]$route[0].RouteMetric + [int]$ipif.InterfaceMetric } else { 2147483647 }
  Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
    $_.AddressState -eq 'Preferred' -and -not $_.SkipAsSource
  } | ForEach-Object { @{index=$idx; name=$adapter.Name; profile=[string]$matchingProfiles[0].NetworkCategory;
    address=$_.IPAddress; prefix=$_.PrefixLength; metric=$metric} }
})
ConvertTo-Json -InputObject $items -Compress
"""
    try:
        result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=8)
        if result.returncode:
            raise ValueError()
        found = []
        for row in json.loads(result.stdout.decode("utf-8-sig")):
            try:
                if row["profile"] != "Private":
                    continue
                address, subnet = interface(row["address"], row["prefix"])
                found.append({"index": int(row["index"]), "name": str(row["name"]),
                              "address": address, "subnet": subnet, "metric": int(row["metric"])})
            except (ValueError, rt.NativeError):
                continue
        return sorted(found, key=lambda x: (x["metric"], x["index"], x["address"]))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        raise rt.NativeError("Windows network inventory is unavailable or timed out.") from None


def select(rows, index=None):
    if not rows:
        raise rt.NativeError("No active Windows Private Wi-Fi or Ethernet IPv4 interface was found. Public networks remain local-only.")
    if index is not None:
        matches = [row for row in rows if row["index"] == index]
    else:
        best = min(row["metric"] for row in rows)
        matches = [row for row in rows if row["metric"] == best]
    if len(matches) != 1:
        choices = ", ".join(f"{r['name']} ({r['address']})" for r in matches)
        raise rt.NativeError(f"Private interfaces are ambiguous: {choices}. Use --lan to select one explicitly.")
    return matches[0]


def discover():
    selected = select(candidates())
    return selected["address"], selected["subnet"]


def hostname(marker):
    return "xaciona-" + uuid.UUID(marker["id"]).hex[:16] + ".local"


def tls(home, marker, address):
    """Create a separate LAN CA once; issue a new leaf when the address changes."""
    name = hostname(marker)
    root = home / "lan-tls"
    rt.reject_links(root)
    if not root.exists():
        with tempfile.TemporaryDirectory(dir=home) as temp:
            stage = Path(temp) / "lan-tls"
            stage.mkdir()
            web._authority(stage / "authority", dns_names=(name,),
                           networks=("127.0.0.1/32", *(str(n) for n in PRIVATE)))
            (stage / "leaves").mkdir()
            os.replace(stage, root)
    ca, key = web._read_authority(root / "authority")
    if ca.not_valid_after_utc <= web._now() + web.CA_ROTATE_BEFORE:
        raise rt.NativeError("LAN CA needs an explicitly planned rotation. Preserve the existing CA and restore or rotate it separately.")
    # Each issuance has a new directory. The pointer is switched only after validation.
    pointer = root / "active.json"
    rt.reject_links(pointer)
    names, addresses = (name,), ("127.0.0.1", address)
    leaf = None
    if pointer.exists():
        try:
            active = json.loads(pointer.read_text(encoding="utf-8"))
            leaf = root / "leaves" / web._read_id(active["leaf"])
            if active["address"] != address:
                leaf = None
            elif web._validate_leaf(leaf, ca, dns_names=names, addresses=addresses).not_valid_after_utc <= web._now() + web.RENEW_BEFORE:
                leaf = None
        except (ValueError, KeyError, TypeError, OSError):
            raise rt.NativeError("LAN TLS metadata is incomplete; restore its matching backup.") from None
    if leaf is None:
        ident = web._id()
        leaf = root / "leaves" / ident
        web._leaf(leaf, ca, key, dns_names=names, addresses=addresses)
        web._validate_leaf(leaf, ca, dns_names=names, addresses=addresses)
        rt.write_json(pointer, {"leaf": ident, "address": address})
    return root / "authority" / "ca.cer", root / "authority" / "ca.pem", leaf / "server.pem", leaf / "server.key"


def peer_allowed(peer, subnet):
    try:
        ip = ipaddress.ip_address(peer)
        return ip.is_loopback or (ip.version == 4 and ip in ipaddress.ip_network(subnet))
    except (ValueError, TypeError):
        return False


def restrict_app(app, subnet):
    async def guarded(scope, receive, send):
        if scope["type"] in ("http", "websocket") and not peer_allowed((scope.get("client") or (None,))[0], subnet):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await send({"type": "http.response.start", "status": 403, "headers": []})
                await send({"type": "http.response.body", "body": b"Forbidden"})
            return
        await app(scope, receive, send)
    return guarded


def firewall(action, home, marker, address=None, subnet=None, port=None, https_only=False):
    """Elevate only the fixed firewall helper after explicit consent."""
    state = home / "lan-firewall.json"
    rt.reject_links(state)
    if action == "remove":
        if not state.exists():
            return
        settings = json.loads(state.read_text(encoding="utf-8"))
    elif action in ("add", "check"):
        import psutil
        settings = {"address": address, "subnet": subnet, "port": port, "exe": psutil.Process().exe()}
        if state.exists():
            saved = json.loads(state.read_text(encoding="utf-8"))
            if (not isinstance(saved, dict) or
                    ("https_only" in saved and not isinstance(saved["https_only"], bool)) or
                    {k: v for k, v in saved.items() if k != "https_only"} != settings):
                raise rt.NativeError("LAN firewall settings changed. Run start.bat --disable-lan before enabling a different network.")
            settings = saved  # Preserve the scope of previously managed rules.
        elif https_only:
            settings["https_only"] = True
        if action == "check" and not state.exists():
            return False
    else:
        raise ValueError("Invalid firewall action")
    ip, net = interface(settings["address"], ipaddress.ip_network(settings["subnet"]).prefixlen)
    if net != settings["subnet"] or not 1 <= int(settings["port"]) <= 65535 or not Path(settings["exe"]).is_absolute():
        raise rt.NativeError("LAN firewall metadata is invalid.")
    # Record the exact rule identity before elevation so an interrupted install
    # can still remove or repair only its own rules.
    if action == "add" and not state.exists():
        rt.write_json(state, settings)
    ident = uuid.UUID(marker["id"]).hex
    # JSON is base64 data, never PowerShell source supplied by the caller.
    import base64
    data = base64.b64encode(json.dumps(dict(settings, id=ident, action=action)).encode()).decode()
    helper = (Path(__file__).resolve().parents[1] / "scripts/deploy/windows/lan-firewall.ps1").read_text(encoding="utf-8-sig")
    payload = "$config = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + data + "')) | ConvertFrom-Json\n" + helper
    if action == "check":
        result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive",
                                 "-EncodedCommand", hosts.encoded(payload)],
                                capture_output=True, timeout=15)
        if result.returncode not in (0, 2):
            raise rt.NativeError("Managed LAN firewall rules conflict or cannot be verified.")
        return result.returncode == 0
    env = dict(os.environ, XACIONA_LAN_PAYLOAD=hosts.elevated_payload(payload), XACIONA_HOSTS_PS=str(hosts.powershell()))
    launcher = r"""$ErrorActionPreference='Stop'; try {
      $p=Start-Process -FilePath $env:XACIONA_HOSTS_PS -Verb RunAs -Wait -PassThru -ArgumentList @('-NoProfile','-NonInteractive','-EncodedCommand',$env:XACIONA_LAN_PAYLOAD)
      exit $p.ExitCode
    } catch { exit 3 }"""
    result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-EncodedCommand", hosts.encoded(launcher)],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise rt.NativeError("LAN firewall approval failed or an existing rule conflicts. No conflicting rule was changed.")
    if action == "remove":
        state.unlink(missing_ok=True)


def prepare(home, marker, port):
    address, subnet = discover()
    if not sys.stdin.isatty() or input(f"Enable HTTPS on private subnet {subnet} and approve a scoped Windows Firewall rule? Type LAN: ").strip() != "LAN":
        raise rt.NativeError("LAN access declined.")
    from deployment import windows_access_tls
    names = (web.PRIMARY, hostname(marker))
    cer, ca, cert, key = windows_access_tls.ensure(
        home, "lan-access-v2", names, ("127.0.0.1", address),
        ("127.0.0.1/32", *(str(n) for n in PRIVATE)))
    web.approve_store(cer)
    firewall("add", home, marker, address, subnet, port)
    return address, subnet, hostname(marker), cer, ca, cert, key


def advertise(address, name, port):
    from zeroconf import DNSOutgoing, DNSQuestion, IPVersion, ServiceInfo, Zeroconf
    import socket
    import time
    zc = Zeroconf(interfaces=[address], ip_version=IPVersion.V4Only)
    registered = []
    try:
        # Windows hosts-file resolution cannot detect other mDNS responders.
        # Probe the multicast cache before advertising the shared name.
        query = DNSOutgoing(0)
        for record_type in (1, 28):
            query.add_question(DNSQuestion(web.PRIMARY + ".", record_type, 1))
        zc.send(query)
        time.sleep(1)
        conflict = any(zc.cache.get_all_by_details(web.PRIMARY + ".", kind, 1) for kind in (1, 28))
        for candidate in ((name,) if conflict else (name, web.PRIMARY)):
            info = ServiceInfo("_https._tcp.local.", candidate.removesuffix(".local") + "._https._tcp.local.",
                               addresses=[socket.inet_aton(address)], port=port, server=candidate + ".")
            try:
                zc.register_service(info, allow_name_change=False)
                registered.append(info)
            except Exception:
                if candidate == name:
                    raise
    except Exception:
        zc.close()
        raise rt.NativeError("mDNS registration failed or the hostname conflicts. Use the certificate-valid LAN IP after checking local mDNS.") from None
    return zc, registered


def verified_names(infos, address, port, ca):
    """Report names only after multicast resolution and HTTPS identity checks."""
    from deployment import windows_network
    verified = []
    for info in infos:
        name = info.server.rstrip(".")
        if windows_network.mdns_lookup(name) != [address]:
            continue
        try:
            web.verify_health(port, name, ca, address=address)
        except (OSError, ValueError, rt.NativeError, http.client.HTTPException):
            continue
        verified.append(name)
    return verified
