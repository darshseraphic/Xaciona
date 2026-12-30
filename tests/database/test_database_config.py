from pathlib import Path

import pytest

from app.database.config import DatabaseSettings, load_database_settings
from app.database.errors import DatabaseConfigurationError


def test_legacy_sqlite_data_location(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite"})

    assert isinstance(settings, DatabaseSettings)
    assert settings.backend == "sqlite"
    assert settings.data_dir == (tmp_path / "data").resolve()
    assert settings.sqlite_path == (tmp_path / "data" / "officechat.db").resolve()
    assert settings.sqlite_timeout == 15.0


def test_default_backend_is_postgresql():
    assert load_database_settings({}).backend == "postgresql"


def test_xacionachAT_data_is_preferred_and_resolved(tmp_path):
    preferred = tmp_path / "preferred-data"
    settings = load_database_settings(
        {
            "XACIONACHAT_DATA": str(preferred),
            "XACIONA_DATA": str(tmp_path / "older-xaciona-data"),
            "OFFICECHAT_DATA": str(tmp_path / "legacy-data"),
        }
    )

    assert settings.data_dir == preferred.resolve()


def test_existing_xaciona_data_setting_remains_supported(tmp_path):
    data_dir = tmp_path / "existing-data"

    settings = load_database_settings({"XACIONA_DATA": str(data_dir)})

    assert settings.data_dir == data_dir.resolve()
    assert settings.sqlite_path == data_dir.resolve() / "officechat.db"


def test_officechat_data_is_deprecated_compatibility_fallback(tmp_path):
    legacy_dir = tmp_path / "legacy-data"

    with pytest.warns(DeprecationWarning, match="rename it to XACIONACHAT_DATA"):
        settings = load_database_settings({"OFFICECHAT_DATA": str(legacy_dir)})

    assert settings.data_dir == legacy_dir.resolve()


def test_new_data_setting_wins_over_deprecated_alias(tmp_path):
    new_dir = tmp_path / "new-data"

    settings = load_database_settings(
        {
            "XACIONACHAT_DATA": str(new_dir),
            "OFFICECHAT_DATA": str(tmp_path / "old-data"),
        }
    )

    assert settings.data_dir == new_dir.resolve()


def test_database_backend_name_is_normalized():
    settings = load_database_settings({"XACIONA_DB_BACKEND": " SQLITE "})
    assert settings.backend == "sqlite"


@pytest.mark.parametrize("backend", ["mysql", "", "unknown"])
def test_invalid_backend_values_are_rejected_or_defaulted(backend):
    if backend == "":
        # An empty setting intentionally selects the default backend.
        assert load_database_settings({"XACIONA_DB_BACKEND": backend}).backend == "postgresql"
        return
    with pytest.raises(DatabaseConfigurationError):
        load_database_settings({"XACIONA_DB_BACKEND": backend})


def test_postgresql_configuration_selects_backend_adapter_without_schema_initialization():
    from app.database.manager import get_database_backend

    settings = load_database_settings(
        {
            "DATABASE_BACKEND": "postgresql",
            "DATABASE_HOST": "db.internal",
            "DATABASE_PORT": "5544",
            "DATABASE_NAME": "xaciona_prod",
            "DATABASE_USER": "xaciona_app",
            "DATABASE_PASSWORD": "  secret with spaces  ",
            "DATABASE_POOL_MIN": "3",
            "DATABASE_POOL_MAX": "12",
            "DATABASE_SSL_MODE": "verify-full",
        }
    )
    assert settings.backend == "postgresql"
    assert settings.postgres_host == "db.internal"
    assert settings.postgres_port == 5544
    assert settings.postgres_database == "xaciona_prod"
    assert settings.postgres_user == "xaciona_app"
    assert settings.postgres_password == "  secret with spaces  "
    assert settings.postgres_pool_min_size == 3
    assert settings.postgres_pool_max_size == 12
    assert settings.postgres_pool_timeout == 10.0
    assert settings.postgres_ssl_mode == "verify-full"
    assert settings.postgres_pool_max_waiting == 24
    assert settings.postgres_connect_timeout == 10
    assert settings.postgres_pool_reconnect_timeout == 30.0
    assert settings.postgres_pool_close_timeout == 5.0
    assert "secret with spaces" not in repr(settings)
    backend = get_database_backend(settings)
    assert backend.name == "postgresql"


def test_xaciona_prefixed_postgresql_settings_take_precedence():
    settings = load_database_settings(
        {
            "DATABASE_BACKEND": "sqlite",
            "XACIONA_DB_BACKEND": "postgresql",
            "DATABASE_PORT": "5432",
            "XACIONA_DB_PORT": "6432",
            "DATABASE_POOL_MAX": "10",
            "XACIONA_DB_POOL_MAX": "15",
        }
    )
    assert settings.backend == "postgresql"
    assert settings.postgres_port == 6432
    assert settings.postgres_pool_max_size == 15


@pytest.mark.parametrize(
    "values, message",
    [
        ({"DATABASE_PORT": "zero"}, "DATABASE_PORT"),
        ({"DATABASE_PORT": "65536"}, "DATABASE_PORT"),
        ({"DATABASE_POOL_MIN": "-1"}, "DATABASE_POOL_MIN"),
        ({"DATABASE_POOL_MAX": "0"}, "DATABASE_POOL_MAX"),
        ({"DATABASE_POOL_MIN": "5", "DATABASE_POOL_MAX": "4"}, "cannot be greater"),
        ({"DATABASE_POOL_TIMEOUT": "nan"}, "DATABASE_POOL_TIMEOUT"),
        ({"DATABASE_POOL_TIMEOUT": "0"}, "DATABASE_POOL_TIMEOUT"),
        ({"DATABASE_POOL_TIMEOUT": "301"}, "DATABASE_POOL_TIMEOUT"),
        ({"DATABASE_SSL_MODE": "unsafe"}, "DATABASE_SSL_MODE"),
        ({"DATABASE_NAME": "   "}, "DATABASE_NAME"),
    ],
)
def test_invalid_postgresql_settings_are_rejected(values, message):
    with pytest.raises(DatabaseConfigurationError, match=message):
        load_database_settings({"DATABASE_BACKEND": "postgresql", **values})


def test_sqlite_timeout_can_be_configured():
    settings = load_database_settings({"XACIONA_DB_TIMEOUT": "27.5"})
    assert settings.sqlite_timeout == 27.5


@pytest.mark.parametrize("timeout", ["abc", "nan", "inf", "-1", "300.1"])
def test_invalid_sqlite_timeout_is_rejected(timeout):
    with pytest.raises(DatabaseConfigurationError, match="XACIONA_DB_TIMEOUT"):
        load_database_settings({"XACIONA_DB_TIMEOUT": timeout})


def test_database_settings_are_immutable(tmp_path):
    settings = load_database_settings({"XACIONACHAT_DATA": str(tmp_path)})
    with pytest.raises((AttributeError, TypeError)):
        settings.backend = "postgresql"


def test_application_config_exposes_central_database_settings():
    from app import config as app_config

    assert app_config.DATABASE_BACKEND == app_config.DATABASE_SETTINGS.backend
    assert app_config.DATABASE_TIMEOUT == app_config.DATABASE_SETTINGS.sqlite_timeout
    assert app_config.DATA_DIR == app_config.DATABASE_SETTINGS.data_dir
    assert app_config.DB_PATH == app_config.DATABASE_SETTINGS.sqlite_path


def test_sqlite_connection_uses_centralized_timeout(tmp_path, monkeypatch):
    import sqlite3
    from app import db as db_module
    from app.database.backends import sqlite as sqlite_backend_module

    captured = {}
    real_connect = sqlite3.connect

    def recording_connect(*args, **kwargs):
        captured["database"] = args[0] if args else kwargs.get("database")
        captured.update(kwargs)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "timeout-test.db")
    monkeypatch.setattr(db_module, "DATABASE_TIMEOUT", 23.5)
    monkeypatch.setattr(sqlite_backend_module.sqlite3, "connect", recording_connect)

    connection = db_module._connect()
    try:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        connection.close()

    assert captured["timeout"] == 23.5
    assert captured["database"] == tmp_path / "timeout-test.db"
