"""Optional foreground Tailscale TCP forwarding for the loopback HTTPS server.

Never enables Funnel, installs Tailscale, changes ACLs or resets Serve settings.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time

from deployment import windows_access_tls as tls, windows_native_runtime as rt, windows_web_tls as web


def executable():
    candidates = [shutil.which("tailscale.exe")]
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(variable):
            candidates.append(str(Path(os.environ[variable]) / "Tailscale" / "tailscale.exe"))
    return next((p for p in candidates if p and Path(p).is_file()), None)


def _json(exe, *args):
    try:
        result = subprocess.run([exe, *args], capture_output=True, timeout=10)
        if result.returncode:
            raise ValueError()
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise rt.NativeError("Tailscale status is unavailable. Check the local client and sign-in.") from None


def status():
    exe = executable()
    if not exe:
        return {"state": "not installed"}
    try:
        data = _json(exe, "status", "--json")
        state = data.get("BackendState", "unknown")
        name = (data.get("Self") or {}).get("DNSName", "").rstrip(".").lower()
        if state != "Running" or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.ts\.net", name):
            return {"state": "not connected" if state != "Running" else "DNS name unavailable"}
        ips = (data.get("Self") or {}).get("TailscaleIPs") or data.get("TailscaleIPs") or []
        return {"state": "connected", "name": name, "exe": exe, "ips": ips}
    except (rt.NativeError, AttributeError, TypeError):
        return {"state": "status unavailable"}


def _has_funnel(value):
    if isinstance(value, dict):
        return any((key.lower() == "allowfunnel" and bool(item)) or _has_funnel(item)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(_has_funnel(item) for item in value)
    return False


def _contains_forward(value, target, port):
    if isinstance(value, dict):
        tcp = value.get("TCP")
        if isinstance(tcp, dict):
            rule = tcp.get(str(port)) or {}
            if isinstance(rule, dict) and rule.get("TCPForward") in (target, "tcp://" + target):
                return True
        return any(_contains_forward(item, target, port) for item in value.values())
    if isinstance(value, list):
        return any(_contains_forward(item, target, port) for item in value)
    return False


def resolve_self(name, ips):
    try:
        networks = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
        parsed = {ipaddress.ip_address(ip) for ip in ips}
        if not parsed or not all(any(ip in network for network in networks) for ip in parsed):
            raise ValueError()
        allowed = {str(ip) for ip in parsed}
        resolved = {str(ipaddress.ip_address(row[4][0])) for row in socket.getaddrinfo(name, None)}
        if not resolved or not resolved.issubset(allowed):
            raise ValueError()
        return sorted(resolved, key=lambda ip: (ipaddress.ip_address(ip).version, ip))
    except (OSError, ValueError, TypeError):
        raise rt.NativeError("The tailnet hostname does not resolve exclusively to this Tailscale device. Check MagicDNS.") from None


def verify_session(exe, name, addresses, port):
    current = status()
    if current.get("name") != name or resolve_self(name, current.get("ips", [])) != addresses:
        raise rt.NativeError("The Tailscale device or hostname changed.")
    config = _json(exe, "serve", "status", "--json")
    if _has_funnel(config) or not _contains_forward(config, f"127.0.0.1:{port}", port):
        raise rt.NativeError("The private Tailscale forwarding configuration changed.")


def prepare(home, port):
    current = status()
    if current["state"] != "connected":
        raise rt.NativeError("Tailscale is not connected. Install and authorize the client separately, then retry.")
    addresses = resolve_self(current["name"], current["ips"])
    # Avoid overwriting any existing Serve/Funnel configuration, even on another port.
    config = _json(current["exe"], "serve", "status", "--json")
    if not isinstance(config, dict) or any(config.values()):
        raise rt.NativeError("Existing Tailscale Serve configuration found. Preserve it and review it separately.")
    if not os.sys.stdin.isatty() or input("Enable private Tailscale TCP forwarding for this session? Type TAILSCALE: ").strip() != "TAILSCALE":
        raise rt.NativeError("Tailscale access declined.")
    name = current["name"]
    namespace = "tailnet-tls-" + hashlib.sha256(name.encode()).hexdigest()[:16]
    material = tls.ensure(home, namespace, (name,), ("127.0.0.1",), ("127.0.0.1/32",))
    web.approve_store(material[0])
    return current["exe"], name, material, addresses


def start(exe, port):
    """Foreground Serve is tied to the CLI session. Never invoke Funnel."""
    target = f"127.0.0.1:{port}"
    # Recheck immediately before creating the forwarding session.
    config = _json(exe, "serve", "status", "--json")
    if not isinstance(config, dict) or any(config.values()):
        raise rt.NativeError("Tailscale Serve configuration changed. No forwarding was requested.")
    try:
        process = subprocess.Popen([exe, "serve", f"--tcp={port}", "tcp://" + target],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except OSError:
        raise rt.NativeError("Could not start Tailscale Serve.") from None
    try:
        for _ in range(20):
            if process.poll() is not None:
                break
            config = _json(exe, "serve", "status", "--json")
            if _has_funnel(config):
                break
            if _contains_forward(config, target, port):
                return process
            time.sleep(0.5)
        raise rt.NativeError("Private Tailscale forwarding was not verified. Check Serve support and tailnet policy.")
    except BaseException:
        stop(process)
        raise


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
