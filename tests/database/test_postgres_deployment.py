from pathlib import Path

import pytest

from app.database.config import _secret_setting
from app.database.errors import DatabaseConfigurationError
from deployment.serve import validate


def test_password_file_and_conflicting_values(tmp_path):
    path = tmp_path / "password"
    path.write_text("synthetic-test-value\n", encoding="utf-8")
    env = {"XACIONA_DB_PASSWORD_FILE": str(path)}
    assert _secret_setting(env, "XACIONA_DB_PASSWORD", "DATABASE_PASSWORD") == "synthetic-test-value"
    with pytest.raises(DatabaseConfigurationError):
        _secret_setting(dict(env, DATABASE_PASSWORD="other"), "XACIONA_DB_PASSWORD", "DATABASE_PASSWORD")
    path.unlink()
    with pytest.raises(DatabaseConfigurationError):
        _secret_setting(env, "XACIONA_DB_PASSWORD", "DATABASE_PASSWORD")


@pytest.mark.parametrize("settings", [
    {}, {"XACIONA_DB_BACKEND": "sqlite"},
    {"XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_USER": "postgres"},
    {"XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_USER": "xaciona_migrator"},
    {"XACIONA_DB_BACKEND": "postgresql", "XACIONA_DB_USER": "xaciona_app",
     "XACIONA_DB_SSL_MODE": "prefer"},
])
def test_service_rejects_unsafe_configuration(monkeypatch, settings):
    for name in ("XACIONA_DB_BACKEND", "XACIONA_DB_USER", "XACIONA_DB_SSL_MODE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        validate()
