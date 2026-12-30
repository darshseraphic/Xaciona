import asyncio
import json
import socket
import ssl
import subprocess
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from deployment import windows_lan as lan, windows_lan_auto as auto
from deployment import windows_native_runtime as rt, windows_web_tls as web


def row(index=1, address="192.168.1.7", metric=10, name="Wi-Fi"):
    return {"index": index, "name": name, "address": address, "subnet": "192.168.1.0/24", "metric": metric}


def test_physical_private_inventory_and_selection(monkeypatch):
    rows = [
        dict(index=1, name="Wi-Fi", profile="Private", address="192.168.1.7", prefix=24, metric=20),
        dict(index=2, name="Ethernet", profile="Private", address="192.168.2.8", prefix=24, metric=10),
        dict(index=3, name="Public", profile="Public", address="10.0.0.7", prefix=24, metric=1),
        dict(index=4, name="APIPA", profile="Private", address="169.254.1.2", prefix=16, metric=1),
    ]
    def run(command, **kwargs):
        script = command[-1]
        assert "Get-NetAdapter -Physical" in script
        assert "$_.InterfaceType -in @(6,71)" in script
        assert "-not $_.Virtual" in script and "$_.Status -eq 'Up'" in script
        return SimpleNamespace(returncode=0, stdout=json.dumps(rows).encode())
    monkeypatch.setattr(lan.hosts, "powershell", lambda: "powershell")
    monkeypatch.setattr(lan.subprocess, "run", run)
    found = lan.candidates()
    assert [r["name"] for r in found] == ["Ethernet", "Wi-Fi"]
    assert lan.select(found)["name"] == "Ethernet"
    assert lan.select(found, index=1)["name"] == "Wi-Fi"
    with pytest.raises(rt.NativeError, match="ambiguous"):
        lan.select([row(), row(2, "192.168.1.8", name="Ethernet")])
    with pytest.raises(rt.NativeError, match="Private"):
        lan.select([])


def test_inventory_timeout_is_safe(monkeypatch):
    monkeypatch.setattr(lan.hosts, "powershell", lambda: "powershell")
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("powershell", 8)
    monkeypatch.setattr(lan.subprocess, "run", timeout)
    with pytest.raises(rt.NativeError, match="timed out"):
        lan.candidates()


def test_certificate_contains_private_ip_and_reuses_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **_: data)
    marker = {"id": str(uuid.uuid4())}
    from deployment import windows_access_tls as tls
    names = (web.PRIMARY, lan.hostname(marker))
    networks = ("127.0.0.1/32", *(str(n) for n in lan.PRIVATE))
    first = tls.ensure(tmp_path, "lan-access-v2", names, ("127.0.0.1", "192.168.1.7"), networks)
    ca, _ = web._read_authority(tmp_path / "lan-access-v2" / "authority")
    web._validate_leaf(first[2].parent, ca, dns_names=names, addresses=("127.0.0.1", "192.168.1.7"))
    assert first == tls.ensure(tmp_path, "lan-access-v2", names, ("127.0.0.1", "192.168.1.7"), networks)
    second = tls.ensure(tmp_path, "lan-access-v2", names, ("127.0.0.1", "192.168.1.8"), networks)
    assert first[:2] == second[:2] and first[2].exists() and first[2] != second[2]


def test_firewall_denial_does_not_repeat_and_local_worker_finishes(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(lan, "candidates", lambda: [row()])
    monkeypatch.setattr(auto.tls, "ensure", lambda *args: ("ca.cer", "ca.pem", "cert", "key"))
    def firewall(action, *args):
        calls.append(action)
        if action == "check":
            return False
        raise rt.NativeError("Approval declined.")
    monkeypatch.setattr(lan, "firewall", firewall)
    marker = {"id": str(uuid.uuid4())}
    first = auto.Controller(tmp_path, marker, 8484)
    first._work()
    second = auto.Controller(tmp_path, marker, 8484)
    second._work()
    assert calls == ["check", "add", "check"]
    assert first.done.is_set() and second.done.is_set()
    assert not first.active and not second.active
    explicit = auto.Controller(tmp_path, marker, 8484, "explicit")
    explicit._work()
    assert calls[-2:] == ["check", "add"]


def test_disable_persists_and_does_not_discover(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(lan, "firewall", lambda action, *args: calls.append(action))
    monkeypatch.setattr(lan, "candidates", lambda: pytest.fail("Disabled mode must not discover"))
    auto.Controller(tmp_path, {}, 8484, "off")._work()
    assert auto.preference(tmp_path) is False
    auto.Controller(tmp_path, {}, 8484)._work()
    assert calls == ["remove"]


def test_saved_selection_only_matches_current_private_adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(lan, "candidates", lambda: [row(), row(2, "192.168.1.8", name="Ethernet")])
    rt.write_json(tmp_path / "lan-interface.json", {"index": 2, "name": "Ethernet"})
    assert auto.Controller(tmp_path, {}, 8484)._choose()["name"] == "Ethernet"
    rt.write_json(tmp_path / "lan-interface.json", {"index": 2, "name": "Other"})
    with pytest.raises(rt.NativeError, match="ambiguous"):
        auto.Controller(tmp_path, {}, 8484)._choose()


def test_firewall_check_never_elevates_without_state(tmp_path, monkeypatch):
    monkeypatch.setattr("psutil.Process", lambda: SimpleNamespace(exe=lambda: str(tmp_path / "python.exe")))
    monkeypatch.setattr(lan.subprocess, "run", lambda *a, **k: pytest.fail("Unexpected process"))
    marker = {"id": str(uuid.uuid4())}
    assert lan.firewall("check", tmp_path, marker, "192.168.1.7", "192.168.1.0/24", 8484) is False
    assert not (tmp_path / "lan-firewall.json").exists()


def test_existing_scoped_firewall_check_is_read_only(tmp_path, monkeypatch):
    marker = {"id": str(uuid.uuid4())}
    executable = str(tmp_path / "python.exe")
    monkeypatch.setattr("psutil.Process", lambda: SimpleNamespace(exe=lambda: executable))
    monkeypatch.setattr(lan.hosts, "powershell", lambda: "powershell")
    monkeypatch.setattr(lan.hosts, "encoded", lambda payload: payload)
    settings = dict(address="192.168.1.7", subnet="192.168.1.0/24", port=8484, exe=executable)
    rt.write_json(tmp_path / "lan-firewall.json", settings)
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        assert "RunAs" not in command[-1]
        assert "-EncodedCommand" in command
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(lan.subprocess, "run", run)
    assert lan.firewall("check", tmp_path, marker, settings["address"], settings["subnet"], 8484)
    assert len(calls) == 1
    assert json.loads((tmp_path / "lan-firewall.json").read_text()) == settings


def test_new_automatic_firewall_scope_is_https_only(tmp_path, monkeypatch):
    marker = {"id": str(uuid.uuid4())}
    monkeypatch.setattr("psutil.Process", lambda: SimpleNamespace(exe=lambda: str(tmp_path / "python.exe")))
    monkeypatch.setattr(lan.hosts, "powershell", lambda: "powershell")
    monkeypatch.setattr(lan.hosts, "encoded", lambda payload: payload)
    monkeypatch.setattr(lan.hosts, "elevated_payload", lambda payload: payload)
    monkeypatch.setattr(lan.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    lan.firewall("add", tmp_path, marker, "192.168.1.7", "192.168.1.0/24", 8484, True)
    assert json.loads((tmp_path / "lan-firewall.json").read_text())["https_only"] is True


def test_pending_firewall_consent_does_not_block_caller(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(lan, "candidates", lambda: [row()])
    monkeypatch.setattr(auto.tls, "ensure", lambda *args: ("ca", "ca.pem", "cert", "key"))
    def firewall(action, *args):
        if action == "check":
            return False
        entered.set()
        release.wait(5)
        raise rt.NativeError("Approval declined.")
    monkeypatch.setattr(lan, "firewall", firewall)
    async def run():
        controller = auto.Controller(tmp_path, {"id": str(uuid.uuid4())}, 8484)
        controller.start(asyncio.get_running_loop())
        try:
            for _ in range(100):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            assert not controller.active
            await asyncio.sleep(0.01)  # The application's event loop is still responsive.
        finally:
            await controller.close()
            release.set()
    asyncio.run(run())


def test_runtime_host_is_scoped_and_removed():
    from app.request_security import configured_allowed_hosts, set_runtime_host
    address = "192.168.231.19"
    try:
        set_runtime_host(address, True)
        assert address in configured_allowed_hosts()
        assert address not in configured_allowed_hosts("localhost")
        with pytest.raises(ValueError):
            set_runtime_host("203.0.113.1", True)
    finally:
        set_runtime_host(address, False)
    assert address not in configured_allowed_hosts()


def test_background_listener_https_wss_and_shutdown(tmp_path, monkeypatch):
    """Use loopback only. Exercise the real second Uvicorn server on the shared loop."""
    import app.main as main
    from app import request_security
    from websockets.asyncio.client import connect
    monkeypatch.setattr(rt, "dpapi", lambda data, **_: data)
    cer, ca, cert, key = web.ensure(tmp_path)
    local = dict(index=1, name="test", address="127.0.0.1", subnet="127.0.0.0/8", metric=1)
    monkeypatch.setattr(lan, "candidates", lambda: [local])
    monkeypatch.setattr(lan, "firewall", lambda *args: True)
    monkeypatch.setattr(auto.tls, "ensure", lambda *args: (cer, ca, cert, key))
    monkeypatch.setattr(request_security, "set_runtime_host", lambda *args: None)
    async def synthetic(scope, receive, send):
        if scope["type"] == "http":
            status = 200 if scope["path"] == "/healthz" else 401
            await send({"type": "http.response.start", "status": status, "headers": []})
            await send({"type": "http.response.body", "body": b'{"status":"ok"}'})
        elif scope["type"] == "websocket":
            await receive()
            if (b"cookie", b"session=synthetic") not in scope["headers"]:
                await send({"type": "websocket.close", "code": 1008})
                return
            await send({"type": "websocket.accept"})
            message = await receive()
            await send({"type": "websocket.send", "text": message["text"]})
    monkeypatch.setattr(main, "app", synthetic)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    async def run():
        controller = auto.Controller(tmp_path, {"id": str(uuid.uuid4())}, port)
        controller.start(asyncio.get_running_loop())
        try:
            deadline = time.monotonic() + 15
            while not controller.active and not controller.done.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert controller.active
            context = ssl.create_default_context(cafile=str(ca))
            async with connect(f"wss://127.0.0.1:{port}/ws", ssl=context, proxy=None,
                               additional_headers={"Cookie": "session=synthetic"}) as ws:
                await ws.send("test")
                assert await ws.recv() == "test"
        finally:
            await controller.close()
        assert not controller.active or controller.done.is_set()
    asyncio.run(run())
