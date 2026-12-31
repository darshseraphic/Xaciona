"""Create installation secrets once in isolated Docker volumes."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
import os
import secrets
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID


def write(path, value, mode, uid=0):
    with path.open("xb") as stream:
        stream.write(value)
    os.chown(path, uid, uid)
    path.chmod(mode)


def main(root=Path("/state"), *, protected_data=()):
    expected = [root / p for p in ("admin/password", "migrator/password",
                "app/password", "tls/server.key", "tls/server.crt", "ca/ca.crt")]
    marker = root / "admin/initialized"
    if marker.exists():
        if not all(p.is_file() and not p.is_symlink() for p in expected):
            raise RuntimeError("Incomplete secret volumes; restore the matching installation secrets.")
        return
    if any(path.is_dir() and any(path.iterdir()) for path in protected_data):
        raise RuntimeError("Existing database or application data requires matching secret volumes.")
    if any(p.exists() for p in expected):
        raise RuntimeError("Partial secret initialization; manual recovery required.")
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "XACIONA installation CA")])
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=3650))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
              key_encipherment=False, data_encipherment=False, key_agreement=False,
              key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "db")]))
            .issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("db")]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    for role, uid in (("admin", 0), ("migrator", 10001), ("app", 10001)):
        write(root / role / "password", secrets.token_urlsafe(48).encode(),
              0o444 if role == "admin" else 0o400, uid)
    write(root / "tls/server.key", key.private_bytes(serialization.Encoding.PEM,
          serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), 0o600, 999)
    write(root / "tls/server.crt", cert.public_bytes(serialization.Encoding.PEM), 0o644, 999)
    write(root / "ca/ca.crt", ca.public_bytes(serialization.Encoding.PEM), 0o644)
    write(marker, b"1", 0o444)


if __name__ == "__main__":
    try:
        main(protected_data=(Path("/state/postgres-data"), Path("/app/data")))
    except Exception as exc:
        print(f"Secret initialization failed ({type(exc).__name__}); preserve volumes and inspect recovery instructions.", file=sys.stderr)
        sys.exit(1)
