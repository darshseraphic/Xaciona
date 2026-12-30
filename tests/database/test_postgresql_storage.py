from pathlib import Path

import pytest

from app.database.config import load_database_settings
from deployment import provision, serve


def test_postgresql_storage_is_separate_from_legacy_sqlite(tmp_path):
    legacy, postgres = tmp_path / "legacy", tmp_path / "postgres"
    env = {"XACIONACHAT_DATA": str(legacy), "XACIONA_POSTGRES_DATA": str(postgres)}
    assert load_database_settings(dict(env, XACIONA_DB_BACKEND="sqlite")).data_dir == legacy
    settings = load_database_settings(dict(env, XACIONA_DB_BACKEND="postgresql"))
    assert settings.data_dir == postgres
    assert settings.data_dir / "files" != legacy / "files"
    assert not legacy.exists() and not postgres.exists()


def test_provision_refuses_legacy_storage_before_connecting(tmp_path, monkeypatch):
    (tmp_path / "officechat.db").write_bytes(b"synthetic")
    monkeypatch.setattr(provision, "DATA", tmp_path)
    with pytest.raises(RuntimeError, match="separate from legacy"):
        provision.main()
    assert (tmp_path / "officechat.db").read_bytes() == b"synthetic"


def test_runtime_refuses_legacy_storage_before_connecting(tmp_path, monkeypatch):
    (tmp_path / "officechat.db").write_bytes(b"synthetic")
    ca = tmp_path / "ca.crt"
    ca.write_bytes(b"synthetic")
    for name, value in {
        "XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_USER": "xaciona_app",
        "XACIONA_DB_SSL_MODE": "verify-full", "XACIONA_DB_HOST": "db",
        "XACIONA_DB_NAME": "xaciona", "XACIONA_DB_PASSWORD": "synthetic",
        "XACIONA_DB_SSL_ROOT_CERT": str(ca), "XACIONA_POSTGRES_DATA": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("XACIONA_DB_PASSWORD_FILE", raising=False)
    with pytest.raises(RuntimeError, match="separate from legacy"):
        serve.validate()
    assert (tmp_path / "officechat.db").read_bytes() == b"synthetic"
