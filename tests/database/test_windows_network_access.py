import json
import socket
import ssl
import threading
import time
from types import SimpleNamespace

import pytest

from deployment import windows_access_tls as tls, windows_lan as lan
from deployment import windows_native_runtime as rt, windows_network as net
from deployment import windows_tailscale as tail, windows_web_tls as web


def test_access_tls_preserves_ca_and_old_leaves(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **_: data)
    names = (web.PRIMARY, "xaciona-abc.local")
    networks = ("127.0.0.1/32", "192.168.0.0/16")
    first = tls.ensure(tmp_path, "lan-access-v2", names, ("127.0.0.1", "192.168.1.7"), networks)
    assert first == tls.ensure(tmp_path, "lan-access-v2", names, ("127.0.0.1", "192.168.1.7"), networks)
    second = tls.ensure(tmp_path, "lan-access-v2", names, ("127.0.0.1", "192.168.1.8"), networks)
    assert first[:2] == second[:2] and first[2].exists() and first[2:] != second[2:]
    ca, _ = web._read_authority(tmp_path / "lan-access-v2" / "authority")
    web._validate_leaf(second[2].parent, ca, dns_names=names, addresses=("127.0.0.1", "192.168.1.8"))
    with pytest.raises(rt.NativeError, match="scope changed"):
        tls.ensure(tmp_path, "lan-access-v2", ("other.local",), ("127.0.0.1",), networks)
    metadata = net.public_cert(tmp_path, "lan-access-v2")
    assert metadata["dns"] == list(names) and "192.168.1.8" in metadata["ips"]


def test_mdns_conflict_uses_unique_name(monkeypatch):
    import zeroconf
    import time
    registered = []
    class Fake:
        cache = SimpleNamespace(get_all_by_details=lambda name, kind, cls: [object()])
        def __init__(self, **kwargs):
            pass
        def send(self, query):
            pass
        def register_service(self, info, **kwargs):
            registered.append(info.server)
        def close(self):
            pass
    monkeypatch.setattr(zeroconf, "Zeroconf", Fake)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    _, infos = lan.advertise("192.168.1.7", "xaciona-unique.local", 8484)
    assert registered == ["xaciona-unique.local."]
    assert len(infos) == 1


def test_mdns_advertises_canonical_only_without_conflict(monkeypatch):
    import zeroconf
    import time
    registered = []
    class Fake:
        cache = SimpleNamespace(get_all_by_details=lambda *args: [])
        def __init__(self, **kwargs):
            pass
        def send(self, query):
            pass
        def register_service(self, info, **kwargs):
            registered.append(info.server)
        def close(self):
            pass
    monkeypatch.setattr(zeroconf, "Zeroconf", Fake)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    lan.advertise("192.168.1.7", "xaciona-unique.local", 8484)
    assert registered == ["xaciona-unique.local.", "xaciona.local."]


def test_only_verified_mdns_names_are_reported(monkeypatch):
    monkeypatch.setattr(net, "mdns_lookup", lambda name: ["192.168.1.7"] if name == web.PRIMARY else ["192.168.1.8"])
    checks = []
    monkeypatch.setattr(web, "verify_health", lambda port, name, ca, **kwargs: checks.append((name, kwargs["address"])))
    infos = [SimpleNamespace(server="xaciona.local."), SimpleNamespace(server="other.local.")]
    assert lan.verified_names(infos, "192.168.1.7", 8484, "ca.pem") == ["xaciona.local"]
    assert checks == [("xaciona.local", "192.168.1.7")]
    def bad_health(*args, **kwargs):
        raise ssl.SSLCertVerificationError()
    monkeypatch.setattr(web, "verify_health", bad_health)
    assert lan.verified_names(infos, "192.168.1.7", 8484, "ca.pem") == []


def test_tailscale_states_and_forward_validation(monkeypatch):
    monkeypatch.setattr(tail, "executable", lambda: None)
    assert tail.status()["state"] == "not installed"
    monkeypatch.setattr(tail, "executable", lambda: "tailscale")
    monkeypatch.setattr(tail, "_json", lambda *args: {"BackendState": "Stopped"})
    assert tail.status()["state"] == "not connected"
    monkeypatch.setattr(tail, "_json", lambda *args: {"BackendState": "Running",
        "Self": {"DNSName": "node.example.ts.net.", "TailscaleIPs": ["100.100.1.2"]}})
    assert tail.status()["name"] == "node.example.ts.net"
    config = {"Foreground": {"session": {"TCP": {"8484": {"TCPForward": "127.0.0.1:8484"}}}}}
    assert tail._contains_forward(config, "127.0.0.1:8484", 8484)
    assert not tail._contains_forward(config, "127.0.0.1:8484", 443)
    assert tail._has_funnel({"AllowFunnel": {"node:8484": True}})
    assert not tail._has_funnel(config)


def test_tailnet_dns_rejects_external_or_mixed_answers(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [
        (socket.AF_INET, 0, 0, "", ("100.100.1.2", 0)),
        (socket.AF_INET, 0, 0, "", ("203.0.113.9", 0))])
    with pytest.raises(rt.NativeError, match="MagicDNS"):
        tail.resolve_self("node.example.ts.net", ["100.100.1.2"])
    with pytest.raises(rt.NativeError):
        tail.resolve_self("node.example.ts.net", ["100.100.1.2", "203.0.113.9"])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [
        (socket.AF_INET, 0, 0, "", ("100.100.1.2", 0))])
    assert tail.resolve_self("node.example.ts.net", ["100.100.1.2"]) == ["100.100.1.2"]


def test_tailnet_refuses_existing_serve_config_before_consent(monkeypatch, tmp_path):
    monkeypatch.setattr(tail, "status", lambda: {"state": "connected", "name": "node.example.ts.net",
                                                "exe": "tailscale", "ips": ["100.100.1.2"]})
    monkeypatch.setattr(tail, "resolve_self", lambda *args: ["100.100.1.2"])
    monkeypatch.setattr(tail, "_json", lambda *args: {"AllowFunnel": {"node:443": True}})
    with pytest.raises(rt.NativeError, match="Existing"):
        tail.prepare(tmp_path, 8484)
    with pytest.raises(rt.NativeError, match="changed"):
        tail.start("tailscale", 8484)


def test_tailnet_session_rejects_funnel_or_changed_identity(monkeypatch):
    monkeypatch.setattr(tail, "status", lambda: {"name": "node.example.ts.net", "ips": ["100.100.1.2"]})
    monkeypatch.setattr(tail, "resolve_self", lambda *args: ["100.100.1.2"])
    config = {"Foreground": {"session": {"TCP": {"8484": {"TCPForward": "127.0.0.1:8484"}}}}}
    monkeypatch.setattr(tail, "_json", lambda *args: config)
    tail.verify_session("tailscale", "node.example.ts.net", ["100.100.1.2"], 8484)
    config["AllowFunnel"] = {"node.example.ts.net:8484": True}
    with pytest.raises(rt.NativeError, match="changed"):
        tail.verify_session("tailscale", "node.example.ts.net", ["100.100.1.2"], 8484)
    with pytest.raises(rt.NativeError, match="changed"):
        tail.verify_session("tailscale", "different.example.ts.net", ["100.100.1.2"], 8484)


def test_lan_discovery_failure_is_closed(monkeypatch):
    monkeypatch.setattr(lan.subprocess, "run", lambda *args, **kwargs:
        SimpleNamespace(returncode=0, stdout=json.dumps([]).encode()))
    monkeypatch.setattr(lan.hosts, "powershell", lambda: "powershell")
    with pytest.raises(rt.NativeError, match="Private"):
        lan.discover()


def test_network_diagnostics_never_initializes_installation(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(net, "_powershell", lambda: None)
    monkeypatch.setattr(net, "resolve", lambda _: ["127.0.0.1"])
    monkeypatch.setattr(net, "mdns_lookup", lambda _: [])
    monkeypatch.setattr(tail, "status", lambda: {"state": "not installed"})
    net.report(tmp_path)
    assert "separate device" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("platform,environment", [("posix", {}), ("nt", {})])
def test_windows_network_inventory_without_powershell_is_unavailable(monkeypatch, platform, environment):
    from deployment import windows_hosts

    monkeypatch.setattr(windows_hosts, "os", SimpleNamespace(name=platform, environ=environment))
    with pytest.raises(FileNotFoundError):
        windows_hosts.powershell()
    with pytest.raises(rt.NativeError, match="unavailable"):
        net.adapters()
    assert net._powershell() is None


def test_launcher_keeps_remote_modes_explicit():
    from pathlib import Path
    script = (Path(__file__).resolve().parents[2] / "start.bat").read_text()
    assert 'set "NATIVE_OPTION=--tailscale"' in script
    assert 'set "NATIVE_COMMAND=network-diagnostics"' in script
    assert 'set "NATIVE_OPTION=--lan"' in script


def test_verified_https_and_wss_on_isolated_loopback(tmp_path, monkeypatch):
    import asyncio
    import uvicorn
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus
    from app.request_security import AllowedHostMiddleware, same_origin_request
    monkeypatch.setattr(rt, "dpapi", lambda data, **_: data)
    _, ca, cert, key = web.ensure(tmp_path)
    async def app(scope, receive, send):
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b'{"status":"ok"}'})
        elif scope["type"] == "websocket":
            await receive()
            if not same_origin_request(scope, require_origin_header=True):
                await send({"type": "websocket.close", "code": 1008})
                return
            await send({"type": "websocket.accept"})
            message = await receive()
            await send({"type": "websocket.send", "text": message["text"]})
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(AllowedHostMiddleware(app, (web.PRIMARY,)),
        ssl_certfile=str(cert), ssl_keyfile=str(key), lifespan="off", log_level="error"))
    async def run():
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            deadline = time.monotonic() + 10
            while not server.started and not task.done() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert server.started
            await asyncio.to_thread(web.verify_health, port, web.PRIMARY, ca)
            context = ssl.create_default_context(cafile=str(ca))
            url = f"wss://{web.PRIMARY}:{port}/ws"
            def connection(origin):
                return connect(url, host="127.0.0.1", port=port, ssl=context,
                               server_hostname=web.PRIMARY, origin=origin, proxy=None)
            async with connection(f"https://{web.PRIMARY}:{port}") as ws:
                await ws.send("synthetic")
                assert await ws.recv() == "synthetic"
            with pytest.raises(InvalidStatus):
                async with connection("https://untrusted.example"):
                    pass
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)
            sock.close()
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["default", "lan", "tailnet"])
def test_startup_readiness_modes_without_operational_services(mode, tmp_path, monkeypatch, capsys):
    from contextlib import contextmanager
    import os
    import uvicorn
    from deployment import windows_native as native, serve
    reached = threading.Event()
    class Server:
        started = False
        should_exit = False
        def __init__(self, config):
            pass
        async def serve(self, sockets):
            self.started = True
            reached.wait(5)
            time.sleep(0.5)
    class Discovery:
        def unregister_service(self, info):
            pass
        def close(self):
            pass
    class Socket:
        def close(self):
            pass
    class Process:
        def poll(self):
            return None
    monkeypatch.setattr(uvicorn, "Server", Server)
    @contextmanager
    def isolated_environment(*args):
        previous = os.environ.copy()
        try:
            yield
        finally:
            os.environ.clear()
            os.environ.update(previous)
    monkeypatch.setattr(native, "application_environment", isolated_environment)
    monkeypatch.setattr(serve, "validate", lambda: None)
    monkeypatch.setattr(native, "loopback_sockets", lambda port: [])
    monkeypatch.setattr(native, "lan_socket", lambda *args: Socket())
    monkeypatch.setattr(native, "postmaster_pid", lambda paths: True)
    monkeypatch.setattr(web, "verify_health", lambda *args, **kwargs: reached.set())
    monkeypatch.setattr(web, "fingerprint", lambda _: "TEST")
    monkeypatch.setattr(lan, "discover", lambda: ("192.168.1.7", "192.168.1.0/24"))
    monkeypatch.setattr(lan, "advertise", lambda *args: (Discovery(), []))
    monkeypatch.setattr(lan, "verified_names", lambda *args: ["xaciona.local"])
    monkeypatch.setattr(tail, "start", lambda *args: Process())
    monkeypatch.setattr(tail, "stop", lambda *args: None)
    monkeypatch.setattr(tail, "status", lambda: {"state": "not installed"})
    access = (web.PRIMARY, "ca", "cert", "key")
    lan_info = ("192.168.1.7", "192.168.1.0/24", "unique.local", "ca.cer", "ca", "cert", "key") if mode == "lan" else None
    tail_info = ("tailscale", "node.example.ts.net", ("ca.cer", "ca", "cert", "key"),
                 ["100.100.1.2"]) if mode == "tailnet" else None
    native.serve(tmp_path, {}, {"logs": tmp_path}, {}, no_browser=True, access=access,
                 lan=lan_info, tailnet=tail_info)
    output = capsys.readouterr().out
    assert "XACIONA IS READY" in output
    if mode == "lan":
        assert "https://192.168.1.7:8484/" in output and "mDNS verified" in output
    elif mode == "tailnet":
        assert "https://node.example.ts.net:8484/" in output
    else:
        assert "LAN access disabled" in output
