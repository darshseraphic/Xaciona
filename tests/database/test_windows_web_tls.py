"""Web TLS tests use synthetic keys and never modify Windows trust stores."""
from datetime import timedelta
import os
from pathlib import Path
import socket
import ssl
import threading
import shutil

import pytest

from deployment import windows_native_runtime as rt
from deployment import windows_web_tls as web


def test_publish_retries_windows_sharing_violation_without_replacing(tmp_path, monkeypatch):
    stage, root = tmp_path / "stage", tmp_path / "published"
    stage.mkdir()
    rename = os.rename
    attempts = []

    def sharing_violation(source, destination):
        attempts.append(1)
        if len(attempts) == 1:
            error = PermissionError("temporary sharing violation")
            error.winerror = 32
            raise error
        rename(source, destination)

    monkeypatch.setattr(web.os, "rename", sharing_violation)
    monkeypatch.setattr(web.time, "sleep", lambda _: None)
    web._publish_new_directory(stage, root)
    assert len(attempts) == 2 and root.is_dir()
    with pytest.raises(rt.NativeError, match="already exists"):
        web._publish_new_directory(stage, root)
    assert len(attempts) == 2


def test_publish_does_not_retry_unrelated_errors(tmp_path, monkeypatch):
    def fail(*_):
        raise PermissionError("unrelated failure")

    monkeypatch.setattr(web.os, "rename", fail)
    with pytest.raises(PermissionError, match="unrelated"):
        web._publish_new_directory(tmp_path / "stage", tmp_path / "published")


@pytest.fixture
def synthetic_dpapi(monkeypatch):
    monkeypatch.setattr(rt, "dpapi", lambda data, **kwargs: data)


def test_reuse_and_renew_without_replacing_existing_keys(tmp_path, synthetic_dpapi, monkeypatch):
    cer, ca, cert, key = web.ensure(tmp_path)
    original = (cer.read_bytes(), cert.read_bytes(), key.read_bytes())
    assert web.ensure(tmp_path) == (cer, ca, cert, key)
    now = web._now()
    monkeypatch.setattr(web, "_now", lambda: now + timedelta(days=340))
    renewed_cer, _, renewed_cert, renewed_key = web.ensure(tmp_path)
    assert renewed_cer == cer and renewed_cert != cert
    assert (cer.read_bytes(), cert.read_bytes(), key.read_bytes()) == original
    assert renewed_key.is_file()


def test_missing_key_fails_closed(tmp_path, synthetic_dpapi):
    _, _, _, key = web.ensure(tmp_path)
    key.unlink()
    with pytest.raises(rt.NativeError, match="incomplete"):
        web.ensure(tmp_path)
    assert not key.exists()


def test_missing_web_directory_never_replaces_existing_ca(tmp_path, synthetic_dpapi):
    web.ensure(tmp_path)
    shutil.rmtree(tmp_path / "web-tls")
    with pytest.raises(rt.NativeError, match="restore"):
        web.ensure(tmp_path)
    assert not (tmp_path / "web-tls").exists()


def test_real_tls_verifies_hostname_and_rejects_wrong_name(tmp_path, synthetic_dpapi):
    _, ca, cert, key = web.ensure(tmp_path)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        listener.settimeout(10)
        port = listener.getsockname()[1]
        def accept():
            for _ in range(2):
                conn, _ = listener.accept()
                conn.settimeout(5)
                try:
                    with server.wrap_socket(conn, server_side=True):
                        pass
                except OSError:
                    conn.close()
        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        web.verify_listener(port, web.PRIMARY, ca)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            with pytest.raises(ssl.SSLCertVerificationError):
                ssl.create_default_context(cafile=str(ca)).wrap_socket(sock, server_hostname="wrong.example")
        thread.join(timeout=5)
        assert not thread.is_alive()


def test_default_browser_has_no_profile_or_resolver_arguments(monkeypatch):
    urls = []
    monkeypatch.setattr(web.os, "startfile", urls.append, raising=False)
    web.launch_browser(web.PRIMARY, web.PORT)
    assert urls == ["https://xaciona.local:8484/"]


def test_conflicting_resolution_uses_explicitly_announced_fallback(tmp_path, monkeypatch, capsys):
    from deployment import windows_hosts as hosts
    monkeypatch.setattr(web, "ensure", lambda _: ("cer", "ca", "cert", "key"))
    monkeypatch.setattr(web, "approve_store", lambda _: None)
    def conflict(_):
        raise rt.NativeError("Conflicting hosts entry.")
    monkeypatch.setattr(hosts, "manage", conflict)
    monkeypatch.setattr(hosts, "resolved_addresses", lambda *_: set())
    assert web.prepare_access(tmp_path)[0] == web.FALLBACK
    assert "Using https://xaciona.localhost" in capsys.readouterr().err


def test_windows_resolution_is_strictly_loopback(monkeypatch):
    from deployment import windows_hosts as hosts
    monkeypatch.setattr(hosts, "resolved_addresses", lambda: {"127.0.0.1", "192.0.2.1"})
    assert not hosts.is_local()
    monkeypatch.setattr(hosts, "resolved_addresses", lambda: {"127.0.0.1"})
    assert hosts.is_local()


def test_trust_change_requires_interactive_consent(tmp_path, monkeypatch):
    cert = tmp_path / "ca.cer"
    cert.write_bytes(b"synthetic public certificate")
    calls = []
    monkeypatch.setattr(web, "store_action", lambda path, action: calls.append(action) or False)
    monkeypatch.setattr(web.os.sys.stdin, "isatty", lambda: False)
    with pytest.raises(rt.NativeError, match="declined"):
        web.approve_store(cert)
    assert calls == ["check"]


@pytest.mark.skipif(os.name != "nt", reason="Windows CurrentUser store")
def test_windows_store_read_only_check_for_new_ca(tmp_path):
    cer, _, _, _ = web.ensure(tmp_path)
    assert web.store_action(cer, "check") is False
