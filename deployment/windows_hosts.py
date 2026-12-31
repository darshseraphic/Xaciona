"""Manage only XACIONA's exact Windows hosts entry after explicit consent.

The elevated payload is self-contained and accepts only an add/remove action.
It opens the fixed Windows hosts path and rechecks the file while holding a
write-exclusive handle. No DNS, adapter or browser settings are changed.
"""
import base64
import gzip
import json
import os
from pathlib import Path
import socket
import subprocess
import time

from deployment import windows_native_runtime as rt

HOST = "xaciona.local"
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/deploy/windows"


def hosts_path():
    if os.name != "nt":
        raise rt.NativeError("Windows hosts management requires Windows.")
    return Path(os.environ["SystemRoot"]) / "System32/drivers/etc/hosts"


def powershell():
    root = os.environ.get("SystemRoot")
    if os.name != "nt" or not root:
        raise FileNotFoundError("Windows PowerShell is unavailable on this platform.")
    return Path(root) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def encoded(script):
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def elevated_payload(script):
    """Keep the ShellExecute command short enough for Windows elevation."""
    packed = base64.b64encode(gzip.compress(script.encode("utf-8"), mtime=0)).decode("ascii")
    wrapper = ("$b=[Convert]::FromBase64String('" + packed + "');"
               "$m=[IO.MemoryStream]::new($b);"
               "$g=[IO.Compression.GZipStream]::new($m,[IO.Compression.CompressionMode]::Decompress);"
               "$r=[IO.StreamReader]::new($g,[Text.Encoding]::UTF8);"
               "& ([scriptblock]::Create($r.ReadToEnd()))")
    return encoded(wrapper)


def plan_script():
    return (SCRIPTS / "hosts-plan.ps1").read_text(encoding="utf-8-sig") + "\n"


def plan_bytes(data, action):
    if action not in ("add", "remove") or len(data) > 1048576:
        raise rt.NativeError("Invalid hosts operation or file size.")
    script = plan_script() + """
$ErrorActionPreference = 'Stop'
try {
  $bytes = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
  Get-XacionaHostsPlan $bytes $env:XACIONA_HOSTS_ACTION | ConvertTo-Json -Compress
} catch { exit 1 }
"""
    env = dict(os.environ, XACIONA_HOSTS_ACTION=action)
    result = subprocess.run([str(powershell()), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded(script)],
                            input=base64.b64encode(data), capture_output=True, env=env, timeout=30)
    try:
        if result.returncode:
            raise ValueError()
        return json.loads(result.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise rt.NativeError("The hosts file has an unsupported format. No changes were made.") from None


def plan(action):
    path = hosts_path()
    rt.reject_links(path)
    with path.open("rb") as stream:
        data = stream.read(1048577)
    return plan_bytes(data, action)["kind"]


def resolved_addresses(host=HOST):
    try:
        return {r[4][0] for r in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except socket.gaierror:
        return set()


def is_local():
    return resolved_addresses() == {"127.0.0.1"}


def elevate(action):
    if action not in ("add", "remove"):
        raise ValueError("Invalid hosts action")
    # The elevated script accepts no file paths or arbitrary commands.
    payload = (f"$Action = '{action}'\n" + plan_script() +
               (SCRIPTS / "hosts-elevated.ps1").read_text(encoding="utf-8-sig"))
    env = dict(os.environ, XACIONA_HOSTS_ENCODED=elevated_payload(payload), XACIONA_HOSTS_PS=str(powershell()))
    launcher = r"""
$ErrorActionPreference = 'Stop'
try {
  $p = Start-Process -FilePath $env:XACIONA_HOSTS_PS -Verb RunAs -Wait -PassThru `
    -ArgumentList @('-NoProfile','-NonInteractive','-EncodedCommand',$env:XACIONA_HOSTS_ENCODED)
  exit $p.ExitCode
} catch { exit 3 }
"""
    result = subprocess.run([str(powershell()), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded(launcher)],
                            capture_output=True, env=env)
    if result.returncode == 2:
        raise rt.NativeError("A conflicting hosts entry appeared. No entry was changed.")
    if result.returncode:
        detail = {1: "the elevated helper could not update the hosts file", 3: "Windows declined or could not launch the elevated helper"}.get(result.returncode, "the elevated helper failed")
        raise rt.NativeError(f"Hosts-file operation failed because {detail} (code {result.returncode}). No other settings were changed.")


def manage(action):
    """Request consent only for an actual change. Never override another mapping."""
    kind = plan(action)
    if kind == "conflict":
        raise rt.NativeError("Conflicting xaciona.local hosts entries exist. Resolve them manually or use xaciona.localhost.")
    if kind == "none":
        return
    if action == "add" and resolved_addresses() - {"127.0.0.1"}:
        raise rt.NativeError("xaciona.local already resolves elsewhere (possibly mDNS). Using xaciona.localhost is safer.")
    verb = "ADD" if action == "add" else "REMOVE"
    print(f"XACIONA will {action} only its managed 127.0.0.1 xaciona.local hosts entry.")
    print("Windows administrator approval is required for the hosts file.")
    if not os.sys.stdin.isatty() or input(f"Type {verb} to continue: ").strip() != verb:
        raise rt.NativeError("Hosts-file change declined.")
    elevate(action)
    if action == "add":
        for _ in range(10):
            if is_local():
                return
            time.sleep(0.5)
        raise rt.NativeError("Hosts entry was added but Windows did not resolve it to 127.0.0.1. "
                             "Check resolver policy or use xaciona.localhost.")
