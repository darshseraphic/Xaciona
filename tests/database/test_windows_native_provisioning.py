"""Offline tests for the native installer. No local PostgreSQL is contacted."""
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from deployment import windows_native as native
from deployment import windows_native_runtime as rt


def test_server_configuration_normalizes_only_windows_tls_paths(tmp_path, monkeypatch):
    paths = {"runtime": tmp_path / "runtime", "cluster": tmp_path / "cluster", "tls": tmp_path / "tls"}
    marker = {"port": 60111, "system_identifier": "123"}
    values = {"port": "60111", "listen_addresses": "127.0.0.1", "ssl": "on",
              "ssl_cert_file": str(paths["tls"] / "server.pem").upper().replace("\\", "/"),
              "ssl_key_file": str(paths["tls"] / "server.key").upper().replace("\\", "/")}
    monkeypatch.setattr(native, "control_identity", lambda _: "123")
    def query(*args):
        assert args[2] == "-C" and args[4] == "-D"
        return SimpleNamespace(returncode=0, stdout=values[args[3]])
    monkeypatch.setattr(rt, "pg_command", query)
    native.verify_server_configuration(paths, marker)
    values["listen_addresses"] = "*"
    with pytest.raises(rt.NativeError, match="setting listen_addresses differs"):
        native.verify_server_configuration(paths, marker)


def test_server_configuration_reports_failed_inspection(tmp_path, monkeypatch):
    paths = {"runtime": tmp_path, "cluster": tmp_path, "tls": tmp_path}
    monkeypatch.setattr(native, "control_identity", lambda _: "123")
    monkeypatch.setattr(rt, "pg_command", lambda *args: SimpleNamespace(returncode=1, stdout="", stderr="sensitive diagnostic"))
    with pytest.raises(rt.NativeError, match="Could not inspect private PostgreSQL setting port") as exc:
        native.verify_server_configuration(paths, {"port": 60111, "system_identifier": "123"})
    assert "sensitive diagnostic" not in str(exc.value)


def test_archive_pin_and_launcher_are_native_first():
    assert rt.VERSION == "18.7"
    assert rt.URL.startswith("https://get.enterprisedb.com/postgresql/")
    assert len(bytes.fromhex(rt.SHA256)) == 32
    launcher = (native.REPO / "start.bat").read_text()
    default = launcher.split("\n:prepare", 1)[0]
    assert 'set "NATIVE_COMMAND=start"' in default
    assert "docker" not in default.lower()
    assert "-RuntimeOnly" in launcher
    assert "--sqlite-only" in launcher


def test_reject_corrupt_archive_before_extraction(tmp_path):
    archive = tmp_path / "archive.zip"
    archive.write_bytes(b"corrupt")
    with pytest.raises(rt.NativeError, match="checksum"):
        rt.extract_verified(archive, tmp_path / "runtime")
    assert not (tmp_path / "runtime").exists()


def test_download_checks_pin_and_never_keeps_partial_files(tmp_path, monkeypatch):
    payload = b"synthetic archive"
    monkeypatch.setattr(rt, "SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(rt.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"wrong"))
    dest = tmp_path / "archive.zip"
    with pytest.raises(rt.NativeError, match="checksum"):
        rt.download(dest)
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(rt.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(payload))
    rt.download(dest)
    assert dest.read_bytes() == payload
    dest.write_bytes(b"corrupted cache")
    with pytest.raises(rt.NativeError, match="Cached"):
        rt.download(dest)


@pytest.mark.parametrize("entry", ["../escape", "pgsql/../../escape", "C:/escape"])
def test_reject_unsafe_zip_even_when_hash_matches(tmp_path, monkeypatch, entry):
    archive = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(entry, b"bad")
    monkeypatch.setattr(rt, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    with pytest.raises(rt.NativeError, match="Unsafe"):
        rt.extract_verified(archive, tmp_path / "runtime")
    assert not (tmp_path / "runtime").exists()


def test_reject_windows_separator_in_raw_zip_entry(tmp_path, monkeypatch):
    archive = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("pgsql/bin/bad", b"bad")
    # ZipInfo normalizes separators on Windows, so change both raw headers.
    archive.write_bytes(archive.read_bytes().replace(b"pgsql/bin/bad", b"pgsql\\bin\\bad"))
    monkeypatch.setattr(rt, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    with pytest.raises(rt.NativeError, match="Unsafe"):
        rt.extract_verified(archive, tmp_path / "runtime")


def test_extract_retains_server_and_notices_without_admin_tools(tmp_path, monkeypatch):
    archive = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for name in ("postgres", "initdb", "pg_ctl", "pg_controldata"):
            z.writestr(f"pgsql/bin/{name}.exe", b"test")
        z.writestr("pgsql/server_license.txt", b"notice")
        z.writestr("pgsql/pgAdmin 4/other.exe", b"unused")
    monkeypatch.setattr(rt, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    rt.extract_verified(archive, tmp_path / "runtime")
    assert (tmp_path / "runtime/server_license.txt").read_bytes() == b"notice"
    assert not (tmp_path / "runtime/pgAdmin 4").exists()
    with pytest.raises(rt.NativeError, match="already exists"):
        rt.extract_verified(archive, tmp_path / "runtime")


def test_extraction_stage_inherits_installation_permissions(tmp_path, monkeypatch):
    """A tempfile directory would carry a restrictive Windows DACL into the runtime."""
    archive = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for name in ("postgres", "initdb", "pg_ctl", "pg_controldata"):
            z.writestr(f"pgsql/bin/{name}.exe", b"test")
    monkeypatch.setattr(rt, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())

    def forbidden(*args, **kwargs):
        raise AssertionError("runtime staging must not use tempfile")

    monkeypatch.setattr(rt.tempfile, "TemporaryDirectory", forbidden)
    monkeypatch.setattr(rt.tempfile, "mkdtemp", forbidden)
    rt.extract_verified(archive, tmp_path / "runtime")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["archive.zip", "runtime"]


def test_tls_has_loopback_san_and_does_not_rotate(tmp_path):
    from cryptography import x509
    import ipaddress
    rt.create_tls(tmp_path)
    before = (tmp_path / "server.key").read_bytes()
    cert = x509.load_pem_x509_certificate((tmp_path / "server.pem").read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("127.0.0.1") in san.get_values_for_type(x509.IPAddress)
    assert "localhost" in san.get_values_for_type(x509.DNSName)
    rt.create_tls(tmp_path)
    assert (tmp_path / "server.key").read_bytes() == before
    (tmp_path / "ca.pem").unlink()
    with pytest.raises(rt.NativeError, match="Incomplete"):
        rt.create_tls(tmp_path)


def test_marker_rejects_foreign_checkout_and_shared_port(tmp_path):
    marker = dict(format=1, home=str(tmp_path), repo=str(native.REPO), archive_sha256=rt.SHA256,
                  port=5432, id="00000000-0000-4000-8000-000000000001", phase="new")
    (tmp_path / native.MARKER).write_text(json.dumps(marker))
    with pytest.raises(rt.NativeError, match="conflicts"):
        native.read_marker(tmp_path)
    marker["port"] = 55437
    marker["repo"] = str(tmp_path / "other")
    (tmp_path / native.MARKER).write_text(json.dumps(marker))
    with pytest.raises(rt.NativeError, match="conflicts"):
        native.read_marker(tmp_path)


def test_environment_is_explicit_and_restored(tmp_path, monkeypatch):
    monkeypatch.setenv("XACIONA_DB_PASSWORD_FILE", "legacy-secret-file")
    monkeypatch.setenv("DATABASE_BACKEND", "sqlite")
    monkeypatch.setenv("PGSERVICE", "shared")
    paths = native.layout(tmp_path)
    creds = {k: "synthetic-" + k for k in ("app", "migrator", "admin")}
    import os
    with native.application_environment(paths, {"port": 55437}, creds):
        assert os.environ["XACIONA_DB_BACKEND"] == "postgresql"
        assert os.environ["XACIONA_DB_USER"] == "xaciona_app"
        assert os.environ["XACIONA_DB_SSL_MODE"] == "verify-full"
        assert os.environ["XACIONA_POSTGRES_DATA"] == str(paths["application"])
        assert "XACIONA_DB_PASSWORD_FILE" not in os.environ
        assert "PGSERVICE" not in os.environ
        assert "DATABASE_BACKEND" not in os.environ
    assert os.environ["PGSERVICE"] == "shared"


def test_installation_path_cannot_overlap_checkout(tmp_path, monkeypatch):
    monkeypatch.setenv("XACIONA_NATIVE_HOME", str(native.REPO / "data"))
    with pytest.raises(rt.NativeError, match="outside"):
        native.installation_path()
    monkeypatch.setenv("XACIONA_NATIVE_HOME", "relative")
    with pytest.raises(rt.NativeError, match="absolute"):
        native.installation_path()


def test_established_installation_never_regenerates_missing_keys(tmp_path, monkeypatch):
    paths = native.layout(tmp_path)
    def unexpected(*args, **kwargs):
        pytest.fail("Missing established material must be detected before provisioning")
    monkeypatch.setattr(rt, "create_tls", unexpected)
    monkeypatch.setattr(native, "runtime_install", unexpected)
    with pytest.raises(rt.NativeError, match="restore"):
        native.prepare(tmp_path, {"phase": "ready", "system_identifier": "123"}, paths)


def test_interrupted_tls_provisioning_does_not_replace_missing_material(tmp_path):
    with pytest.raises(rt.NativeError, match="restore"):
        native.prepare(tmp_path, {"phase": "new", "tls_created": True}, native.layout(tmp_path))
