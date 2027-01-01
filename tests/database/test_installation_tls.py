from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from deployment import initialize_secrets


def make_state(root: Path):
    for name in ("admin", "migrator", "app", "tls", "ca"):
        (root / name).mkdir(parents=True)


def test_installation_tls_is_unique_and_reused(tmp_path, monkeypatch):
    # Docker sets ownership on Linux; Windows test hosts lack chown.
    monkeypatch.setattr(initialize_secrets.os, "chown", lambda *args: None, raising=False)
    first, second = tmp_path / "first", tmp_path / "second"
    make_state(first)
    make_state(second)
    initialize_secrets.main(first)
    initialize_secrets.main(second)
    ca_bytes = (first / "ca/ca.crt").read_bytes()
    ca = x509.load_pem_x509_certificate(ca_bytes)
    server = x509.load_pem_x509_certificate((first / "tls/server.crt").read_bytes())
    ca.public_key().verify(server.signature, server.tbs_certificate_bytes,
                           padding.PKCS1v15(), hashes.SHA256())
    san = server.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["db"]
    assert ca_bytes != (second / "ca/ca.crt").read_bytes()
    assert sorted(p.name for p in (first / "ca").iterdir()) == ["ca.crt"]
    initialize_secrets.main(first)
    assert ca_bytes == (first / "ca/ca.crt").read_bytes()


def test_partial_tls_state_is_never_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(initialize_secrets.os, "chown", lambda *args: None, raising=False)
    make_state(tmp_path)
    (tmp_path / "admin/initialized").write_bytes(b"1")
    with pytest.raises(RuntimeError, match="Incomplete secret volumes"):
        initialize_secrets.main(tmp_path)
    assert not (tmp_path / "ca/ca.crt").exists()


def test_existing_database_prevents_secret_regeneration(tmp_path, monkeypatch):
    monkeypatch.setattr(initialize_secrets.os, "chown", lambda *args: None, raising=False)
    state, database = tmp_path / "state", tmp_path / "database"
    make_state(state)
    database.mkdir()
    (database / "PG_VERSION").write_text("18", encoding="ascii")
    with pytest.raises(RuntimeError, match="matching secret volumes"):
        initialize_secrets.main(state, protected_data=(database,))
    assert not (state / "admin/password").exists()


def test_compose_migration_mounts_match_provisioner_secret_paths(tmp_path, monkeypatch):
    from deployment import provision

    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text(encoding="utf-8")
    migrate = compose.split("\n  migrate:\n", 1)[1].split("\n  xaciona:\n", 1)[0]
    for role, volume in (("admin", "admin-secret"), ("migrator", "migrator-secret"), ("app", "app-secret")):
        assert f"{volume}:/run/{role}:ro" in migrate
        (tmp_path / role).mkdir()
        (tmp_path / role / "password").write_text("synthetic", encoding="utf-8")
    monkeypatch.setattr(provision, "STATE", tmp_path)
    assert all(provision.secret(role) == "synthetic" for role in ("admin", "migrator", "app"))
