import os
import socket
import subprocess

import pytest

from deployment import windows_hosts as hosts
from deployment import windows_native as native
from deployment import windows_native_runtime as rt

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows hosts planning")
ENTRY = b"127.0.0.1 xaciona.local # XACIONA managed local HTTPS"


def test_hosts_plan_preserves_unrelated_bytes_and_detects_conflicts():
    original = b"# unrelated \xc3\xa9\r\n127.0.0.1 localhost\r\n"
    plan = hosts.plan_bytes(original, "add")
    assert plan["kind"] == "append" and plan["offset"] == len(original)
    assert plan["text"].encode("ascii") == ENTRY + b"\r\n"
    assert hosts.plan_bytes(original + ENTRY + b"\r\n", "add")["kind"] == "none"
    assert hosts.plan_bytes(original + ENTRY + b"\r\n# later\r\n", "remove") == {
        "kind": "erase", "offset": len(original), "length": len(ENTRY)}
    assert hosts.plan_bytes(b"192.0.2.1 other XACIONA.LOCAL. # conflict\n", "add")["kind"] == "conflict"
    assert hosts.plan_bytes(b"127.0.0.1 xaciona.local # unmanaged\n", "remove")["kind"] == "none"
    assert hosts.plan_bytes(ENTRY + b"\n192.0.2.1 xaciona.local\n", "remove")["kind"] == "erase"
    assert hosts.plan_bytes(ENTRY + b"\n" + ENTRY, "remove")["kind"] == "conflict"


def test_hosts_change_requires_explicit_consent(monkeypatch):
    monkeypatch.setattr(hosts, "plan", lambda _: "append")
    monkeypatch.setattr(hosts, "resolved_addresses", lambda: set())
    monkeypatch.setattr(hosts.os.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(hosts, "elevate", lambda _: pytest.fail("Unexpected elevation"))
    with pytest.raises(rt.NativeError, match="declined"):
        hosts.manage("add")


def test_external_resolution_is_never_overridden(monkeypatch):
    monkeypatch.setattr(hosts, "plan", lambda _: "append")
    monkeypatch.setattr(hosts, "resolved_addresses", lambda: {"192.0.2.1"})
    monkeypatch.setattr(hosts, "elevate", lambda _: pytest.fail("Unexpected elevation"))
    with pytest.raises(rt.NativeError, match="elsewhere"):
        hosts.manage("add")


def test_loopback_listeners_never_bind_wildcards():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    listeners = native.loopback_sockets(port)
    try:
        assert listeners[0].getsockname()[0] == "127.0.0.1"
        assert all(s.getsockname()[0] in ("127.0.0.1", "::1") for s in listeners)
    finally:
        for listener in listeners:
            listener.close()
@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_elevated_payload_round_trip_and_command_size():
    script = hosts.plan_script() + (hosts.SCRIPTS / "hosts-elevated.ps1").read_text(encoding="utf-8-sig")
    assert len(hosts.elevated_payload(script)) < 8191
    result = subprocess.run([str(hosts.powershell()), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                             hosts.elevated_payload("exit 42")], timeout=30)
    assert result.returncode == 42
