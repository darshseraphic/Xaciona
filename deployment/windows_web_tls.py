"""Per-installation web TLS and isolated Chromium launch for Windows.

The web CA is independent of PostgreSQL TLS. Nothing is added to the Windows
trust store without an explicit interactive approval.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import uuid

from deployment import windows_native_runtime as rt

PRIMARY = "xaciona.local"
FALLBACK = "xaciona.localhost"
PORT = 8484
RENEW_BEFORE = timedelta(days=30)
CA_ROTATE_BEFORE = timedelta(days=60)


def _now():
    return datetime.now(timezone.utc)


def _authority(directory, *, dns_names=None, networks=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    directory.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "XACIONA Web CA " + uuid.uuid4().hex[:12])])
    now = _now()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.NameConstraints(permitted_subtrees=[
            *(x509.DNSName(n) for n in (dns_names or (PRIMARY, FALLBACK))),
            *(x509.IPAddress(ipaddress.ip_network(n)) for n in (networks or (
                "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))],
            excluded_subtrees=None), critical=True)
        .sign(key, hashes.SHA256()))
    raw = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    rt.write_new(directory / "ca-key.dpapi", rt.dpapi(raw))
    rt.write_new(directory / "ca.pem", cert.public_bytes(serialization.Encoding.PEM))
    rt.write_new(directory / "ca.cer", cert.public_bytes(serialization.Encoding.DER))


def _read_authority(directory):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    for name in ("ca-key.dpapi", "ca.pem", "ca.cer"):
        rt.reject_links(directory / name)
        if not (directory / name).is_file():
            raise rt.NativeError("Web CA material is incomplete; restore the matching backup.")
    cert = x509.load_pem_x509_certificate((directory / "ca.pem").read_bytes())
    der = (directory / "ca.cer").read_bytes()
    key = serialization.load_pem_private_key(rt.dpapi((directory / "ca-key.dpapi").read_bytes(),
                                                     decrypt=True), password=None)
    if (cert.public_bytes(serialization.Encoding.DER) != der or
            key.public_key().public_numbers() != cert.public_key().public_numbers() or
            not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca):
        raise rt.NativeError("Web CA identity does not match its protected key.")
    return cert, key


def _leaf(directory, ca, ca_key, *, dns_names=None, addresses=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    now = _now()
    if ca.not_valid_after_utc <= now + CA_ROTATE_BEFORE:
        raise rt.NativeError("Web CA is nearing expiry. Use start.bat --rotate-web-ca.")
    directory.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    cert = (x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, (dns_names or (PRIMARY,))[0])]))
        .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(min(now + timedelta(days=365), ca.not_valid_after_utc - timedelta(days=1)))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([
            *(x509.DNSName(n) for n in (dns_names or (PRIMARY, FALLBACK))),
            *(x509.IPAddress(ipaddress.ip_address(n)) for n in (addresses or ("127.0.0.1",))) ]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256()))
    rt.write_new(directory / "server.key", key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    rt.write_new(directory / "server.pem", cert.public_bytes(serialization.Encoding.PEM))


def _validate_leaf(directory, ca, *, dns_names=None, addresses=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    for name in ("server.key", "server.pem"):
        rt.reject_links(directory / name)
        if not (directory / name).is_file():
            raise rt.NativeError("Web certificate material is incomplete; restore the matching backup.")
    cert = x509.load_pem_x509_certificate((directory / "server.pem").read_bytes())
    key = serialization.load_pem_private_key((directory / "server.key").read_bytes(), password=None)
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if (cert.issuer != ca.subject or key.public_key().public_numbers() != cert.public_key().public_numbers()
            or not set(dns_names or (PRIMARY, FALLBACK)).issubset(set(san.get_values_for_type(x509.DNSName)))
            or not {ipaddress.ip_address(n) for n in (addresses or ("127.0.0.1",))}.issubset(
                set(san.get_values_for_type(x509.IPAddress)))):
        raise rt.NativeError("Web certificate identity or hostname does not match.")
    try:
        ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes, padding.PKCS1v15(),
                              cert.signature_hash_algorithm)
    except Exception:
        raise rt.NativeError("Web certificate signature is invalid.") from None
    if cert.not_valid_before_utc > _now():
        raise rt.NativeError("Web certificate is not yet valid. Check the Windows clock.")
    return cert


def _id():
    return uuid.uuid4().hex


def _read_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise rt.NativeError("Invalid web TLS generation reference.")
    return value


def _load(home):
    root = home / "web-tls"
    rt.reject_links(root)
    pointer = root / "active.json"
    rt.reject_links(pointer)
    try:
        active = json.loads(pointer.read_text(encoding="utf-8"))
        authority = root / "authorities" / _read_id(active["authority"])
        leaf = root / "certificates" / _read_id(active["certificate"])
    except (OSError, ValueError, KeyError, TypeError):
        raise rt.NativeError("Web TLS metadata is incomplete; restore the matching backup.") from None
    rt.reject_links(authority)
    rt.reject_links(leaf)
    ca, key = _read_authority(authority)
    cert = _validate_leaf(leaf, ca)
    return root, active, authority, leaf, ca, key, cert


def _publish_new_directory(stage, root):
    """Publish once, tolerating short-lived Windows sharing violations."""
    deadline = time.monotonic() + 2
    while True:
        if root.exists():
            raise rt.NativeError("TLS material already exists; retry without replacing it.")
        try:
            # Windows rename refuses an existing destination.
            os.rename(stage, root)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or time.monotonic() >= deadline:
                raise
            time.sleep(.05)


def ensure(home):
    """Create once, then renew only the leaf under the same protected CA."""
    root = home / "web-tls"
    initialized = home / "web-tls-initialized.json"
    rt.reject_links(root)
    rt.reject_links(initialized)
    if initialized.exists() and not root.exists():
        raise rt.NativeError("Existing web TLS material is missing; restore the matching backup.")
    if not root.exists():
        with tempfile.TemporaryDirectory(dir=home) as temp:
            stage = Path(temp) / "web-tls"
            stage.mkdir()
            (stage / "authorities").mkdir()
            (stage / "certificates").mkdir()
            authority, certificate = _id(), _id()
            _authority(stage / "authorities" / authority)
            ca, key = _read_authority(stage / "authorities" / authority)
            _leaf(stage / "certificates" / certificate, ca, key)
            rt.write_json(stage / "active.json", {"authority": authority, "certificate": certificate})
            _publish_new_directory(stage, root)
    root, active, authority, leaf, ca, key, cert = _load(home)
    if not initialized.exists():
        rt.write_json(initialized, {"version": 1})
    if ca.not_valid_before_utc > _now() or ca.not_valid_after_utc <= _now() + CA_ROTATE_BEFORE:
        raise rt.NativeError("Web CA needs explicit rotation. Use start.bat --rotate-web-ca.")
    if cert.not_valid_after_utc <= _now() + RENEW_BEFORE:
        certificate = _id()
        _leaf(root / "certificates" / certificate, ca, key)
        _validate_leaf(root / "certificates" / certificate, ca)
        rt.write_json(root / "active.json", dict(active, certificate=certificate))
        root, active, authority, leaf, ca, key, cert = _load(home)
    return authority / "ca.cer", authority / "ca.pem", leaf / "server.pem", leaf / "server.key"


def store_action(cer, action):
    """Operate on the exact public certificate in CurrentUser\\Root only."""
    if action not in ("check", "add", "remove"):
        raise ValueError("Unsupported certificate store action")
    try:
        result = subprocess.run([sys.executable, "-m", "deployment.windows_certificate_store", action,
                                 str(Path(cer).resolve())], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
    except subprocess.TimeoutExpired:
        raise rt.NativeError("Windows certificate store operation timed out. Check Windows for a trust prompt and verify the CA trust status before retrying.") from None
    if action == "check" and result.returncode == 2:
        return False
    if result.returncode:
        raise rt.NativeError("Windows CurrentUser certificate store access failed.")
    return True


def fingerprint(cer):
    return hashlib.sha256(Path(cer).read_bytes()).hexdigest().upper()


def approve_store(cer, action="add"):
    if action == "add" and store_action(cer, "check"):
        return
    verb = "TRUST" if action == "add" else "REMOVE"
    print("Web CA SHA-256:", fingerprint(cer))
    print("This changes only your Windows CurrentUser trusted root store.")
    if not os.sys.stdin.isatty() or input(f"Type {verb} to {action} this XACIONA web CA: ").strip() != verb:
        raise rt.NativeError("Certificate store change declined. Use the explicit web certificate command when ready.")
    store_action(cer, action)
    if store_action(cer, "check") != (action == "add"):
        raise rt.NativeError("Windows did not confirm the requested certificate store change.")


def rotate(home):
    """Stage a new CA and leaf, approve trust, then switch the active pointer."""
    root, active, _, _, _, _, _ = _load(home)
    authority, certificate = _id(), _id()
    authority_path = root / "authorities" / authority
    _authority(authority_path)
    ca, key = _read_authority(authority_path)
    _leaf(root / "certificates" / certificate, ca, key)
    _validate_leaf(root / "certificates" / certificate, ca)
    approve_store(authority_path / "ca.cer")
    rt.write_json(root / "active.json", {"authority": authority, "certificate": certificate})
    print("New web CA activated. Previous generations and trust entries were preserved.")


def prepare_access(home, *, fallback=False):
    """Use Windows resolution and trust. Explicitly announce any fallback."""
    from deployment import windows_hosts as hosts
    cer, ca, cert, key = ensure(home)
    approve_store(cer)
    if not fallback:
        try:
            hosts.manage("add")
            if not hosts.is_local():
                raise rt.NativeError("Windows does not resolve xaciona.local exclusively to loopback.")
        except (rt.NativeError, OSError, subprocess.SubprocessError) as exc:
            print(f"XACIONA: {exc} Using https://{FALLBACK} instead.", file=os.sys.stderr, flush=True)
            fallback = True
    if fallback and hosts.resolved_addresses(FALLBACK) - {"127.0.0.1", "::1"}:
        raise rt.NativeError("xaciona.localhost resolves outside loopback. Check local name resolution.")
    return (FALLBACK if fallback else PRIMARY), ca, cert, key


def launch_browser(host, port, *, http_entry=False):
    """Open the user's normal default browser without profile or resolver flags."""
    try:
        scheme = "http" if http_entry else "https"
        os.startfile(f"{scheme}://{host}:{port}/")
    except OSError:
        raise rt.NativeError("Could not open the default browser.") from None


def verify_listener(port, host, ca_pem):
    """Perform a real TLS hostname and chain check against loopback."""
    context = ssl.create_default_context(cafile=str(ca_pem))
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        with context.wrap_socket(sock, server_hostname=host):
            pass


def verify_health(port, host, ca_pem, *, address="127.0.0.1"):
    """Check the real health response over hostname-verified HTTPS."""
    import http.client
    context = ssl.create_default_context(cafile=str(ca_pem))
    with socket.create_connection((address, port), timeout=5) as sock:
        with context.wrap_socket(sock, server_hostname=host) as tls:
            tls.sendall(f"GET /healthz HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode("ascii"))
            response = http.client.HTTPResponse(tls)
            response.begin()
            payload = json.loads(response.read(4096))
            if response.status != 200 or not isinstance(payload, dict) or payload.get("status") != "ok":
                raise rt.NativeError("The application health endpoint did not report ready.")
