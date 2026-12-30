"""Wildcard HTTPS with explicit per-interface ingress and certificate policy."""
import base64
import asyncio
import hashlib
import ipaddress
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import threading
import uuid

from deployment import windows_hosts as hosts, windows_network as network
from deployment import windows_native_runtime as rt, windows_web_tls as web
from deployment import windows_wildcard_tls as tls


def use_wildcard(home, mode):
    """Keep a disabled or invalid LAN preference on loopback at bind time."""
    if mode == "explicit":
        return True
    if mode != "auto":
        return False
    from deployment.windows_lan_auto import preference
    try:
        return preference(home)
    except rt.NativeError:
        return False


def listener(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(socket.SOMAXCONN)
        return sock
    except OSError:
        sock.close()
        raise rt.NativeError(f"HTTPS port {port} is unavailable. Check the existing listener with "
                             f"Get-NetTCPConnection -LocalPort {port}. No alternate port was selected.") from None


def verify_http_redirect(address, port):
    import http.client
    connection = http.client.HTTPConnection(address, port, timeout=5)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        if response.status != 308 or response.getheader("Location") != f"https://{address}:{port}/":
            raise rt.NativeError("The HTTP entry did not redirect to verified HTTPS.")
    finally:
        connection.close()


def confirm_public(rows):
    """Ask once in Windows for a newly discovered Public network."""
    if sys.platform != "win32" or not sys.stdin.isatty():
        return False
    import ctypes
    from ctypes import wintypes
    prompt = ctypes.windll.user32.MessageBoxW
    prompt.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
    prompt.restype = ctypes.c_int
    scopes = "\n".join(f"{r['type']} {r['address']} ({r['subnet']})" for r in rows)
    message = ("Allow other devices on these Public-profile subnets to access XACIONA?\n\n"
               + scopes + "\n\nOnly approve networks you trust. Approval is remembered when "
               "Windows identifies the same network.")
    # Yes/No, warning icon, default No, foreground.
    return prompt(None, message, "XACIONA LAN access", 0x00000004 | 0x00000030 | 0x00000100 | 0x00010000) == 6


class Policy:
    """Publish only verified scopes and their TLS context as one snapshot."""
    def __init__(self):
        self.snapshot = ((), None)
        self.public_ca = None

    def publish(self, rows, context, ca_der=None):
        from app.request_security import set_runtime_host
        old = {r["address"] for r in self.snapshot[0]}
        new = {r["address"] for r in rows}
        for address in new - old:
            set_runtime_host(address, True)
        self.public_ca = ca_der if rows else None
        self.snapshot = (tuple(rows), context)
        for address in old - new:
            set_runtime_host(address, False)

    @staticmethod
    def allowed(rows, peer, local):
        try:
            client, destination = ipaddress.ip_address(peer), ipaddress.ip_address(local)
            if client.is_loopback and destination.is_loopback:
                return True
            return any(destination == ipaddress.ip_address(r["address"]) and
                       client in ipaddress.ip_network(r["subnet"]) for r in rows)
        except (ValueError, TypeError, KeyError):
            return False

    def context(self, peer, local, default):
        rows, context = self.snapshot
        if not self.allowed(rows, peer, local):
            return None
        return default if ipaddress.ip_address(local).is_loopback else context

    def wrap(self, app):
        async def guarded(scope, receive, send):
            if scope["type"] in ("http", "websocket"):
                peer = (scope.get("client") or (None,))[0]
                local = (scope.get("server") or (None,))[0]
                if not self.allowed(self.snapshot[0], peer, local):
                    if scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                    else:
                        await send({"type": "http.response.start", "status": 403, "headers": []})
                        await send({"type": "http.response.body", "body": b"Forbidden"})
                    return
            await app(scope, receive, send)
        return guarded


class Ingress:
    """Choose TLS before the handshake using the accepted socket's endpoints.

    asyncio's SSLObject does not expose peer addresses to SNI callbacks.
    Accepted sockets are handed to Uvicorn's configured HTTP protocol.
    """
    def __init__(self, policy, sock):
        self.policy, self.sock = policy, sock
        self.accept_task = None
        self.handshakes = set()

    def start(self, server):
        self.sock.setblocking(False)
        self.accept_task = asyncio.create_task(self.accept(server))

    async def accept(self, server):
        loop = asyncio.get_running_loop()
        while True:
            conn, peer = await loop.sock_accept(self.sock)
            try:
                local = conn.getsockname()[0]
                context = self.policy.context(peer[0], local, server.config.ssl)
                if context is None:
                    conn.close()
                    continue
                task = asyncio.create_task(self.handshake(server, conn, context))
                self.handshakes.add(task)
                task.add_done_callback(self.handshakes.discard)
            except (OSError, ValueError):
                conn.close()

    async def handshake(self, server, conn, context):
        loop = asyncio.get_running_loop()
        config = server.config
        def protocol():
            return config.http_protocol_class(config=config, server_state=server.server_state,
                                             app_state=server.lifespan.state, _loop=loop)
        try:
            # Peek without consuming the TLS ClientHello. Plain HTTP is handled
            # only as a redirect and is never passed to the application.
            first = await asyncio.wait_for(self.peek(conn), timeout=5)
            if first in (b"G", b"H"):
                await asyncio.wait_for(self.redirect(conn), timeout=5)
                conn.close()
                return
            if first != b"\x16":
                conn.close()
                return
            await loop.connect_accepted_socket(protocol, conn, ssl=context, ssl_handshake_timeout=5)
        except (OSError, ValueError, asyncio.TimeoutError, asyncio.CancelledError):
            conn.close()

    @staticmethod
    async def peek(conn):
        while True:
            try:
                return conn.recv(1, socket.MSG_PEEK)
            except BlockingIOError:
                await asyncio.sleep(0.01)

    async def redirect(self, conn):
        from app.request_security import configured_allowed_hosts, host_allowed, _parse_authority
        loop = asyncio.get_running_loop()
        data = bytearray()
        while b"\r\n\r\n" not in data and len(data) < 8192:
            chunk = await loop.sock_recv(conn, min(1024, 8192 - len(data)))
            if not chunk:
                return
            data.extend(chunk)
        if b"\r\n\r\n" not in data:
            return
        lines = bytes(data).split(b"\r\n")
        parts = lines[0].split(b" ")
        if (len(parts) != 3 or parts[0] not in (b"GET", b"HEAD") or
                not parts[1].startswith(b"/") or parts[1].startswith(b"//") or
                parts[2] not in (b"HTTP/1.0", b"HTTP/1.1")):
            return
        headers = []
        for line in lines[1:]:
            if not line:
                break
            name, sep, value = line.partition(b":")
            if not sep:
                return
            headers.append((name.strip().lower(), value.strip()))
        if not host_allowed({"headers": headers}, configured_allowed_hosts()):
            await loop.sock_sendall(conn, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            return
        address, port = conn.getsockname()[:2]
        # The public certificate is safe to distribute. Clients must compare
        # its fingerprint independently before trusting it.
        if parts[1] == b"/xaciona-ca.cer" and self.policy.public_ca:
            cert = self.policy.public_ca
            response = (f"HTTP/1.1 200 OK\r\nContent-Type: application/pkix-cert\r\n"
                        f"Content-Disposition: attachment; filename=\"xaciona-ca.cer\"\r\n"
                        f"Content-Length: {len(cert)}\r\nCache-Control: no-store\r\n"
                        "X-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n").encode("ascii")
            await loop.sock_sendall(conn, response + (cert if parts[0] == b"GET" else b""))
            return
        # Only the canonical hostname or verified socket destination is used.
        host_header = next(value.decode("ascii") for name, value in headers if name == b"host")
        hostname, _ = _parse_authority(host_header)
        target = (hostname if hostname == web.PRIMARY or
                  (hostname == web.FALLBACK and ipaddress.ip_address(address).is_loopback) else address)
        location = f"https://{target}:{port}/"
        response = (f"HTTP/1.1 308 Permanent Redirect\r\nLocation: {location}\r\n"
                    "Cache-Control: no-store\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
        await loop.sock_sendall(conn, response.encode("ascii"))

    async def close(self):
        if self.accept_task:
            self.accept_task.cancel()
            await asyncio.gather(self.accept_task, return_exceptions=True)
        self.sock.close()
        for task in tuple(self.handshakes):
            task.cancel()
        if self.handshakes:
            await asyncio.gather(*self.handshakes, return_exceptions=True)


def rules(marker, rows, port):
    import psutil
    exe = psutil.Process().exe()
    namespace = uuid.UUID(marker["id"])
    result = []
    for row in rows:
        address, subnet = __import__("deployment.windows_lan", fromlist=["interface"]).interface(
            row["address"], ipaddress.ip_network(row["subnet"]).prefixlen)
        if subnet != row["subnet"] or row["profile"] not in ("Private", "Public"):
            raise rt.NativeError("Invalid LAN firewall scope.")
        identity = f"{address}|{subnet}|{row['profile']}|{port}|{exe}"
        result.append(dict(id=uuid.uuid5(namespace, identity).hex, address=address, subnet=subnet,
                           profile=row["profile"], port=port, exe=exe))
    return sorted(result, key=lambda r: r["id"])


def firewall(home, marker, wanted, *, check=False, public_approved=False):
    state = home / "web-firewall.json"
    rt.reject_links(state)
    try:
        previous = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
        if not isinstance(previous, list):
            raise ValueError()
        # Revalidate every recorded scope and its installation-bound identity.
        for item in previous:
            expected = uuid.uuid5(uuid.UUID(marker["id"]),
                f"{item['address']}|{item['subnet']}|{item['profile']}|{item['port']}|{item['exe']}").hex
            if item["id"] != expected or item["profile"] not in ("Private", "Public"):
                raise ValueError()
            from deployment import windows_lan as lan
            if lan.interface(item["address"], ipaddress.ip_network(item["subnet"]).prefixlen)[1] != item["subnet"]:
                raise ValueError()
            if not Path(item["exe"]).is_absolute() or not 1 <= int(item["port"]) <= 65535:
                raise ValueError()
    except (OSError, ValueError, KeyError, TypeError):
        raise rt.NativeError("Managed firewall metadata is invalid. Preserve it for recovery.") from None
    if any(r["profile"] == "Public" for r in wanted) and not public_approved:
        raise rt.NativeError("Public-profile access requires explicit owner consent.")
    union = {r["id"]: r for r in previous + wanted}
    all_rules = list(union.values())
    if not all_rules:
        return True
    action = "check" if check else "sync"
    config = dict(installation=uuid.UUID(marker["id"]).hex, action=action, all=all_rules,
                  wanted=wanted, public_approved=public_approved)
    data = base64.b64encode(json.dumps(config).encode()).decode()
    helper = (Path(__file__).resolve().parents[1] / "scripts/deploy/windows/lan-web-firewall.ps1").read_text(encoding="utf-8-sig")
    payload = "$config=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + data + "')) | ConvertFrom-Json\n" + helper
    if check:
        result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive",
                                 "-EncodedCommand", hosts.elevated_payload(payload)], capture_output=True, timeout=20)
        if result.returncode == 2:
            return False
        if result.returncode:
            raise rt.NativeError("Managed firewall rules conflict or cannot be verified.")
        return set(union) == {r["id"] for r in wanted}
    # Retain the union before elevation so interrupted changes remain recoverable.
    rt.write_json(state, all_rules)
    launcher = r"""$ErrorActionPreference='Stop'; try {
      $p=Start-Process -FilePath $env:XACIONA_HOSTS_PS -Verb RunAs -Wait -PassThru -ArgumentList @('-NoProfile','-NonInteractive','-EncodedCommand',$env:XACIONA_LAN_PAYLOAD)
      exit $p.ExitCode
    } catch { exit 3 }"""
    import os
    env = dict(os.environ, XACIONA_LAN_PAYLOAD=hosts.elevated_payload(payload), XACIONA_HOSTS_PS=str(hosts.powershell()))
    result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-EncodedCommand", hosts.encoded(launcher)],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise rt.NativeError("Firewall approval failed or a managed rule conflicts. Local HTTPS remains available.")
    rt.write_json(state, wanted)
    return True


class Controller:
    def __init__(self, home, marker, port, mode, policy):
        self.home, self.marker, self.port = home, marker, port
        self.mode, self.policy = mode, policy
        self.done = threading.Event()
        self.public_candidates = []
        self.public_approved = False
        self.inventory = []

    def start(self, _loop):
        threading.Thread(target=self.work, name="xaciona-network", daemon=True).start()

    @staticmethod
    def public_key(row):
        # Remember consent only when Windows identifies the same adapter,
        # network, gateway and subnet. Missing identity requires a fresh prompt.
        fields = [row.get(k) for k in ("guid", "network_name", "gateway", "subnet")]
        if not all(fields):
            return None
        return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()

    def public_consent(self, rows):
        path = self.home / "lan-public-approvals.json"
        rt.reject_links(path)
        try:
            approved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            if not isinstance(approved, list) or not all(
                    isinstance(k, str) and len(k) == 64 and all(c in "0123456789abcdef" for c in k)
                    for k in approved):
                raise ValueError()
        except (OSError, ValueError, TypeError):
            raise rt.NativeError("Saved LAN approvals are invalid. Use --no-lan and review the local installation.") from None
        pending = [r for r in rows if r["profile"] == "Public" and self.public_key(r) not in approved]
        if pending:
            for row in pending:
                print(f"Public profile: {row['type']} {row['address']} ({row['subnet']})", flush=True)
            if confirm_public(pending):
                keys = {self.public_key(r) for r in pending} - {None}
                if keys:
                    rt.write_json(path, sorted(set(approved) | keys))
                return rows
        return [r for r in rows if r["profile"] != "Public" or r not in pending]

    def choose(self):
        adapters = network.adapters()
        self.inventory = network.lan_addresses(adapters, public=True)
        self.public_candidates = [r for r in network.lan_addresses(adapters, public=True)
                                  if r["profile"] == "Public"]
        rows = self.inventory
        if self.mode != "explicit" or not rows:
            chosen = self.public_consent(rows)
            self.public_approved = any(r["profile"] == "Public" for r in chosen)
            return chosen
        if not sys.stdin.isatty():
            raise rt.NativeError("LAN selection requires an interactive terminal.")
        for i, row in enumerate(rows, 1):
            print(f"{i}. {row['type']} {row['name']} {row['address']} ({row['profile']}, {row['subnet']})", flush=True)
        choice = input("Select interface numbers separated by commas, or 'all': ").strip()
        try:
            indexes = set(range(1, len(rows) + 1)) if choice.lower() == "all" else {int(n.strip()) for n in choice.split(",")}
            if not indexes or not indexes.issubset(set(range(1, len(rows) + 1))):
                raise ValueError()
            chosen = [r for i, r in enumerate(rows, 1) if i in indexes]
        except ValueError:
            raise rt.NativeError("LAN selection cancelled.") from None
        chosen = self.public_consent(chosen)
        self.public_approved = any(r["profile"] == "Public" for r in chosen)
        return chosen

    def _attempt(self, wanted, record=False):
        import hashlib
        path = self.home / "web-firewall-attempt.json"
        rt.reject_links(path)
        signature = hashlib.sha256(json.dumps(wanted, sort_keys=True).encode()).hexdigest()
        try:
            prior = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            if not isinstance(prior, list):
                raise ValueError()
        except (OSError, ValueError):
            raise rt.NativeError("Firewall attempt metadata is invalid. Use --lan for a reviewed retry.") from None
        if record and signature not in prior:
            rt.write_json(path, (prior + [signature])[-64:])
        return signature in prior

    def work(self):
        from deployment.windows_lan_auto import preference, verify_security
        try:
            if self.mode == "off":
                preference(self.home, enabled=False)
                self.policy.publish([], None)
                if not firewall(self.home, self.marker, [], check=True):
                    firewall(self.home, self.marker, [])
                from deployment import windows_lan as legacy
                legacy.firewall("remove", self.home, self.marker)
                print("LAN disabled. Local HTTPS remains available.", flush=True)
                return
            if self.mode == "explicit":
                preference(self.home, enabled=True)
            elif not preference(self.home):
                print("LAN disabled by preference. Use --lan to enable it.", flush=True)
                return
            rows = self.choose()
            while not self.done.is_set():
                self.configure(rows, public_approved=self.public_approved)
                if not rows:
                    print("No approved Wi-Fi/Ethernet addresses. Local HTTPS remains available. "
                          "Use --lan to review interfaces.", flush=True)
                    for row in self.public_candidates:
                        print(f"Detected {row['type']} ({row['name']}) {row['address']} "
                              f"({row['subnet']}, Public profile). Stop XACIONA and run "
                              "start.bat --lan to review and approve access.", flush=True)
                    return
                while not self.done.wait(15):
                    current = network.lan_addresses(network.adapters(), public=True)
                    if current == self.inventory:
                        continue
                    self.policy.publish([], None)
                    print("Network changed. LAN access stopped pending revalidation.", flush=True)
                    # Public consent is tied to this session's exact selected addresses.
                    if self.mode == "explicit":
                        rows = [r for r in rows if r in current]
                        self.inventory = current
                    else:
                        rows = self.choose()
                    break
                else:
                    return
        except Exception as exc:
            self.policy.publish([], None)
            reason = str(exc) if isinstance(exc, rt.NativeError) else "Network, TLS or firewall verification failed."
            print(f"LAN unavailable: {reason} Local HTTPS remains available. Use --lan to retry.", flush=True)

    def configure(self, rows, *, public_approved):
        from deployment.windows_lan_auto import verify_security
        wanted = rules(self.marker, rows, self.port)
        if not rows:
            self.policy.publish([], None)
            if not firewall(self.home, self.marker, [], check=True):
                firewall(self.home, self.marker, [])
            return
        material = tls.ensure(self.home, self.marker, [r["address"] for r in rows], allow_new_ca=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(material[2]), str(material[3]))
        if not firewall(self.home, self.marker, wanted, check=True, public_approved=public_approved):
            if self.mode != "explicit" and self._attempt(wanted):
                raise rt.NativeError("Firewall approval was previously attempted. Use --lan to retry.")
            self._attempt(wanted, record=True)
            print("Windows Firewall approval is needed. Local HTTPS is already running.", flush=True)
            firewall(self.home, self.marker, wanted, public_approved=public_approved)
            if not firewall(self.home, self.marker, wanted, check=True, public_approved=public_approved):
                raise rt.NativeError("The scoped firewall rules could not be verified.")
        if self.done.is_set():
            return
        current = network.lan_addresses(network.adapters(), public=public_approved)
        if not all(r in current for r in rows):
            raise rt.NativeError("The network changed during configuration.")
        self.policy.publish(rows, context, ca_der=material[0].read_bytes())
        try:
            for row in rows:
                address = row["address"]
                web.verify_health(self.port, address, material[1], address=address)
                verify_security(address, self.port, material[1])
                verify_http_redirect(address, self.port)
        except BaseException:
            self.policy.publish([], None)
            raise
        print("\n==================================================\nPrivate-subnet HTTPS access verified", flush=True)
        for row in rows:
            print(f"{row['type']} ({row['name']}): https://{row['address']}:{self.port}/\n"
                  f"  HTTP entry redirects to HTTPS: http://{row['address']}:{self.port}/\n"
                  f"  Public CA download: http://{row['address']}:{self.port}/xaciona-ca.cer", flush=True)
        print(f"Public CA: {material[0]}\nCA SHA-256: {web.fingerprint(material[0])}\n"
              "Install only the public CA on trusted devices after independently verifying its fingerprint.\n"
              "Other-device reachability requires a separate-device test.\n==================================================", flush=True)

    async def close(self):
        self.done.set()
        self.policy.publish([], None)
