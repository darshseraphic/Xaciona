"""Wildcard networking tests use synthetic keys and never change Windows settings."""
import asyncio
import json
import os
from pathlib import Path
import ssl
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from deployment import windows_network as network, windows_native_runtime as rt
from deployment import windows_web_tls as web, windows_wildcard as wild, windows_wildcard_tls as tls


def adapter(index, kind=71, profile="Private", address="192.168.1.7", **kwargs):
    return dict(index=index, name=f"adapter {index}", interface_type=kind, profile=profile,
                physical=True, active=True, addresses=[dict(address=address, prefix=24)],
                gateway="192.168.1.1", **kwargs)


def test_discovery_filters_and_preserves_multiple_interfaces():
    rows = [adapter(1), adapter(2, 6, address="192.168.2.7"),
            adapter(3, 24), adapter(4, profile="Public", address="10.1.1.7"),
            adapter(5, address="169.254.1.7")]
    rows.extend([dict(adapter(6), physical=False), dict(adapter(7), active=False)])
    assert [r["type"] for r in network.lan_addresses(rows)] == ["Wi-Fi", "Ethernet"]
    assert len(network.lan_addresses(rows, public=True)) == 3


def test_ingress_restricts_destination_and_client_subnet():
    policy = wild.Policy()
    rows = [dict(address="192.168.1.7", subnet="192.168.1.0/24")]
    local, remote = object(), object()
    policy.snapshot = (tuple(rows), remote)
    assert policy.context("127.0.0.1", "127.0.0.1", local) is local
    assert policy.context("192.168.1.22", "192.168.1.7", local) is remote
    assert policy.context("192.168.2.22", "192.168.1.7", local) is None
    assert policy.context("192.168.1.22", "192.168.2.7", local) is None
    assert policy.context("192.168.1.22", "127.0.0.1", local) is None
    assert not policy.allowed(rows, None, None)


def test_disabled_or_invalid_preference_binds_loopback(tmp_path):
    from deployment.windows_lan_auto import preference
    assert wild.use_wildcard(tmp_path, "auto")
    preference(tmp_path, enabled=False)
    assert not wild.use_wildcard(tmp_path, "auto")
    assert wild.use_wildcard(tmp_path, "explicit")
    assert not wild.use_wildcard(tmp_path, "off")
    (tmp_path / "lan-preference.json").write_text("invalid", encoding="utf-8")
    assert not wild.use_wildcard(tmp_path, "auto")


def test_rules_are_scoped_and_public_requires_consent(tmp_path):
    marker = {"id": str(uuid.uuid4())}
    rows = [dict(address="192.168.1.7", subnet="192.168.1.0/24", profile="Public")]
    rules = wild.rules(marker, rows, 8484)
    assert rules == wild.rules(marker, rows, 8484)
    assert rules[0]["port"] == 8484 and rules[0]["subnet"] == "192.168.1.0/24"
    with pytest.raises(rt.NativeError, match="consent"):
        wild.firewall(tmp_path, marker, rules, check=True)
    assert not (tmp_path / "web-firewall.json").exists()


def test_public_consent_is_bound_to_network_identity(tmp_path, monkeypatch):
    controller = wild.Controller(tmp_path, {"id": str(uuid.uuid4())}, 8484, "auto", wild.Policy())
    row = dict(type="Wi-Fi", address="10.1.2.3", subnet="10.1.2.0/24", profile="Public",
               guid="adapter-guid", network_name="trusted-wifi", gateway="10.1.2.1")
    monkeypatch.setattr(wild, "confirm_public", lambda rows: True)
    assert controller.public_consent([row]) == [row]
    monkeypatch.setattr(wild, "confirm_public", lambda rows: pytest.fail("Approved network should be reused"))
    assert controller.public_consent([row]) == [row]
    monkeypatch.setattr(wild, "confirm_public", lambda rows: False)
    assert controller.public_consent([dict(row, network_name="other-wifi")]) == []
    assert controller.public_consent([dict(row, guid="")]) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell scope comparison")
def test_firewall_accepts_equivalent_windows_netmask():
    script = (Path(__file__).resolve().parents[2] / "scripts/deploy/windows/lan-web-firewall.ps1").read_text()
    helper = script.split("$ErrorActionPreference=", 1)[0]
    checks = r"""
$ErrorActionPreference='Stop'
if (!(Test-ExactRemoteScope '10.96.87.0/24' '10.96.87.0/24' '255.255.255.0')) { exit 1 }
if (!(Test-ExactRemoteScope '10.96.87.0/255.255.255.0' '10.96.87.0/24' '255.255.255.0')) { exit 2 }
if (Test-ExactRemoteScope 'Any' '10.96.87.0/24' '255.255.255.0') { exit 3 }
if (Test-ExactRemoteScope @('10.96.87.0/24','Any') '10.96.87.0/24' '255.255.255.0') { exit 4 }
exit 0
"""
    result = subprocess.run([str(wild.hosts.powershell()), "-NoProfile", "-NonInteractive", "-Command", helper + checks],
                            capture_output=True, timeout=15)
    assert result.returncode == 0


def test_firewall_check_is_read_only_and_sync_journals_before_elevation(tmp_path, monkeypatch):
    marker = {"id": str(uuid.uuid4())}
    rows = [dict(address="192.168.1.7", subnet="192.168.1.0/24", profile="Private")]
    rules = wild.rules(marker, rows, 8484)
    monkeypatch.setattr(wild.hosts, "powershell", lambda: "powershell")
    monkeypatch.setattr(wild.hosts, "elevated_payload", lambda value: value)
    monkeypatch.setattr(wild.hosts, "encoded", lambda value: value)
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            assert not (tmp_path / "web-firewall.json").exists()
            return SimpleNamespace(returncode=2)
        assert json.loads((tmp_path / "web-firewall.json").read_text()) == rules
        return SimpleNamespace(returncode=3)
    monkeypatch.setattr(wild.subprocess, "run", run)
    assert not wild.firewall(tmp_path, marker, rules, check=True)
    with pytest.raises(rt.NativeError, match="Firewall approval"):
        wild.firewall(tmp_path, marker, rules)
    assert json.loads((tmp_path / "web-firewall.json").read_text()) == rules


def test_multi_ip_certificate_reuses_compatible_ca(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **kwargs: data)
    original = web.ensure(tmp_path)
    before = original[0].read_bytes()
    material = tls.ensure(tmp_path, {"id": str(uuid.uuid4())}, ["192.168.1.7", "10.1.1.9"])
    assert material[0] == original[0] and material[0].read_bytes() == before
    assert tls.ensure(tmp_path, {}, ["10.1.1.9", "192.168.1.7"]) == material
    _, _, _, _, ca, _, _ = web._load(tmp_path)
    web._validate_leaf(material[2].parent, ca, dns_names=(web.PRIMARY,),
                       addresses=("127.0.0.1", "192.168.1.7", "10.1.1.9"))
    assert not tls.permits(ca, (web.PRIMARY,), ["8.8.8.8"])


def test_loopback_only_ca_is_never_replaced_automatically(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **kwargs: data)
    authority = web._authority
    monkeypatch.setattr(web, "_authority", lambda path, **kw: authority(path, networks=("127.0.0.1/32",)))
    original = web.ensure(tmp_path)
    before = original[0].read_bytes()
    with pytest.raises(rt.NativeError, match="existing web CA permits loopback only"):
        tls.ensure(tmp_path, {}, ["192.168.1.7"])
    assert original[0].read_bytes() == before
    assert not (tmp_path / "wildcard-tls").exists()


def test_automatic_lan_ca_preserves_original_and_inaccessible_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **kwargs: data)
    authority = web._authority
    with monkeypatch.context() as patch:
        patch.setattr(web, "_authority", lambda path, **kw: authority(path, networks=("127.0.0.1/32",)))
        original = web.ensure(tmp_path)[0]
    original_bytes = original.read_bytes()
    old = tmp_path / "lan-access-v2"
    old.mkdir()
    (old / "preserve.txt").write_text("existing")
    scandir = os.scandir
    def restricted(path):
        if Path(path) == old:
            raise PermissionError("synthetic access denied")
        return scandir(path)
    monkeypatch.setattr(tls.os, "scandir", restricted)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("No typed confirmation required"))
    rename = os.rename
    attempts = []
    def transient_rename(source, destination):
        attempts.append(1)
        if len(attempts) == 1:
            error = PermissionError("temporary Windows sharing violation")
            error.winerror = 5
            raise error
        return rename(source, destination)
    monkeypatch.setattr(tls.os, "rename", transient_rename)
    material = tls.ensure(tmp_path, {"id": str(uuid.uuid4())}, ["192.168.1.7"], allow_new_ca=True)
    assert len(attempts) == 2
    assert material[0] != original
    assert original.read_bytes() == original_bytes
    assert (old / "preserve.txt").read_text() == "existing"
    assert (tmp_path / "lan-access-v3" / "authority" / "ca.cer").is_file()


def test_wildcard_https_ingress_with_real_tls(tmp_path, monkeypatch):
    import uvicorn
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus
    monkeypatch.setattr(rt, "dpapi", lambda data, **kwargs: data)
    _, ca, cert, key = web.ensure(tmp_path)
    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                event = await receive()
                await send({"type": event["type"] + ".complete"})
                if event["type"] == "lifespan.shutdown":
                    return
        elif scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"healthy"})
        elif scope["type"] == "websocket":
            await receive()
            if (b"cookie", b"session=synthetic") not in scope["headers"]:
                await send({"type": "websocket.close", "code": 1008})
                return
            await send({"type": "websocket.accept"})
            message = await receive()
            await send({"type": "websocket.send", "text": message["text"]})
    async def run():
        sock = wild.listener(0)  # Disposable ephemeral port, no installed app involved.
        assert sock.getsockname()[0] == "0.0.0.0"
        port = sock.getsockname()[1]
        policy = wild.Policy()
        policy.public_ca = b"synthetic public certificate"
        ingress = wild.Ingress(policy, sock)
        config = uvicorn.Config(policy.wrap(app), ssl_certfile=str(cert), ssl_keyfile=str(key),
                                log_config=None, access_log=False)
        config.load()
        class Server(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=[])
                ingress.start(self)
            async def shutdown(self, sockets=None):
                await ingress.close()
                await super().shutdown(sockets=[])
        server = Server(config)
        task = asyncio.create_task(server.serve())
        try:
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            assert server.started
            def request():
                import http.client
                conn = http.client.HTTPSConnection("127.0.0.1", port,
                    context=ssl.create_default_context(cafile=str(ca)), timeout=5)
                try:
                    conn.request("GET", "/")
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()
            assert await asyncio.to_thread(request) == (200, b"healthy")
            await asyncio.to_thread(web.verify_listener, port, web.PRIMARY, ca)
            await asyncio.to_thread(wild.verify_http_redirect, "127.0.0.1", port)
            def http_entry(path, host):
                import http.client
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", path, headers={"Host": host})
                    response = conn.getresponse()
                    return response.status, response.getheader("Location"), response.read()
                finally:
                    conn.close()
            status, location, _ = await asyncio.to_thread(http_entry, "/", web.PRIMARY)
            assert (status, location) == (308, f"https://{web.PRIMARY}:{port}/")
            status, _, body = await asyncio.to_thread(http_entry, "/xaciona-ca.cer", "127.0.0.1")
            assert (status, body) == (200, b"synthetic public certificate")
            def invalid_http():
                import http.client
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/", headers={"Host": "evil.example"})
                    response = conn.getresponse()
                    return response.status, response.getheader("Location")
                finally:
                    conn.close()
            assert await asyncio.to_thread(invalid_http) == (400, None)
            context = ssl.create_default_context(cafile=str(ca))
            async with connect(f"wss://127.0.0.1:{port}/ws", ssl=context, proxy=None,
                               additional_headers={"Cookie": "session=synthetic"}) as ws:
                await ws.send("synthetic")
                assert await ws.recv() == "synthetic"
            with pytest.raises(InvalidStatus):
                async with connect(f"wss://127.0.0.1:{port}/ws", ssl=context, proxy=None):
                    pass
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=10)
    asyncio.run(run())
