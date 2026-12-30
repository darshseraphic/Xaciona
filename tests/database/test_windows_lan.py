import asyncio
import ipaddress
import json
import ssl
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deployment import windows_lan as lan, windows_native_runtime as rt, windows_web_tls as web


@pytest.mark.parametrize("address,prefix", [("8.8.8.8", 24), ("127.0.0.1", 8),
    ("169.254.1.2", 16), ("192.168.1.1", 8), ("::1", 128), ("10.1.1.0", 24)])
def test_rejects_non_private_or_ambiguous_interfaces(address, prefix):
    with pytest.raises(rt.NativeError):
        lan.interface(address, prefix)


def test_private_subnet_and_peer_filter():
    assert lan.interface("192.168.10.7", 24) == ("192.168.10.7", "192.168.10.0/24")
    assert lan.peer_allowed("192.168.10.20", "192.168.10.0/24")
    assert lan.peer_allowed("::1", "192.168.10.0/24")
    assert not lan.peer_allowed("192.168.11.20", "192.168.10.0/24")
    assert not lan.peer_allowed("203.0.113.1", "192.168.10.0/24")
    assert not lan.peer_allowed(None, "192.168.10.0/24")


def test_guard_rejects_http_and_websocket_outside_subnet():
    async def unreachable(*_):
        pytest.fail("Untrusted peer reached application")
    for kind in ("http", "websocket"):
        messages = []
        async def send(message):
            messages.append(message)
        asyncio.run(lan.restrict_app(unreachable, "10.1.0.0/24")(
            {"type": kind, "client": ("10.2.0.1", 1234)}, None, send))
        assert messages[0].get("status", messages[0].get("code")) in (403, 1008)


def test_lan_ca_is_separate_and_leaf_tracks_ip(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **_: data)
    marker = {"id": str(uuid.uuid4())}
    first = lan.tls(tmp_path, marker, "192.168.10.7")
    assert lan.tls(tmp_path, marker, "192.168.10.7") == first
    second = lan.tls(tmp_path, marker, "192.168.10.8")
    assert first[:2] == second[:2] and first[2:] != second[2:]
    assert first[2].exists()
    ca, _ = web._read_authority(tmp_path / "lan-tls" / "authority")
    web._validate_leaf(second[2].parent, ca, dns_names=(lan.hostname(marker),),
                       addresses=("127.0.0.1", "192.168.10.8"))


def test_health_requires_verified_https_and_success(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **_: data)
    _, ca, cert, key = web.ensure(tmp_path)
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok"}).encode())
        def log_message(self, *_):
            pass
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            web.verify_health(server.server_port, web.PRIMARY, ca)
            with pytest.raises(ssl.SSLCertVerificationError):
                web.verify_health(server.server_port, "wrong.example", ca)
        finally:
            server.shutdown()
            thread.join()


def test_normal_launcher_does_not_enable_lan():
    from pathlib import Path
    script = (Path(__file__).resolve().parents[2] / "start.bat").read_text()
    assert 'set "NATIVE_COMMAND=start"\n' in script
    assert 'set "NATIVE_OPTION=--lan"' in script
    assert 'set "NATIVE_COMMAND=lan-disable"' in script
