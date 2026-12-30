from __future__ import annotations

import pytest

from app.database.config import load_database_settings
from app.database.errors import DatabaseConfigurationError


def _pg_settings(**overrides):
    values = {
        "XACIONA_DB_BACKEND": "postgresql",
        "XACIONA_DB_HOST": "127.0.0.1",
        "XACIONA_DB_USER": "xaciona_app",
        "XACIONA_DB_PASSWORD": "test-only",
    }
    values.update({key: str(value) for key, value in overrides.items()})
    return load_database_settings(values)


def test_legacy_pool_defaults_are_preserved():
    settings = _pg_settings()
    assert settings.postgres_pool_min_size == 2
    assert settings.postgres_pool_max_size == 10
    assert settings.postgres_pool_timeout == 10.0
    assert settings.postgres_connect_timeout == 10
    assert settings.postgres_pool_reconnect_timeout == 30.0
    assert settings.postgres_pool_close_timeout == 5.0
    assert settings.postgres_pool_max_waiting == 20
    assert settings.postgres_pool_max_lifetime == 3600.0
    assert settings.postgres_pool_max_idle == 600.0


def test_default_max_waiting_tracks_pool_max_without_changing_old_behavior():
    settings = _pg_settings(XACIONA_DB_POOL_MAX=13)
    assert settings.postgres_pool_max_waiting == 26


def test_explicit_pool_tuning_values_are_loaded():
    settings = _pg_settings(
        XACIONA_DB_POOL_MIN=3,
        XACIONA_DB_POOL_MAX=12,
        XACIONA_DB_POOL_TIMEOUT=7.5,
        XACIONA_DB_POOL_MAX_WAITING=18,
        XACIONA_DB_CONNECT_TIMEOUT=21,
        XACIONA_DB_POOL_RECONNECT_TIMEOUT=45.5,
        XACIONA_DB_POOL_CLOSE_TIMEOUT=9.5,
    )
    assert settings.postgres_pool_min_size == 3
    assert settings.postgres_pool_max_size == 12
    assert settings.postgres_pool_timeout == 7.5
    assert settings.postgres_pool_max_waiting == 18
    assert settings.postgres_connect_timeout == 21
    assert settings.postgres_pool_reconnect_timeout == 45.5
    assert settings.postgres_pool_close_timeout == 9.5


def test_standard_aliases_are_supported_and_xaciona_names_take_precedence():
    settings = _pg_settings(
        DATABASE_POOL_MAX_WAITING=14,
        XACIONA_DB_POOL_MAX_WAITING=16,
        DATABASE_CONNECT_TIMEOUT=12,
        XACIONA_DB_CONNECT_TIMEOUT=15,
        DATABASE_POOL_RECONNECT_TIMEOUT=22.5,
        XACIONA_DB_POOL_RECONNECT_TIMEOUT=35.5,
        DATABASE_POOL_CLOSE_TIMEOUT=4.0,
        XACIONA_DB_POOL_CLOSE_TIMEOUT=6.0,
        DATABASE_POOL_MAX_LIFETIME=4000,
        XACIONA_DB_POOL_MAX_LIFETIME=7200,
        DATABASE_POOL_MAX_IDLE=400,
        XACIONA_DB_POOL_MAX_IDLE=300,
    )
    assert settings.postgres_pool_max_waiting == 16
    assert settings.postgres_connect_timeout == 15
    assert settings.postgres_pool_reconnect_timeout == 35.5
    assert settings.postgres_pool_close_timeout == 6.0
    assert settings.postgres_pool_max_lifetime == 7200.0
    assert settings.postgres_pool_max_idle == 300.0


@pytest.mark.parametrize(
    "name,value,match",
    [
        ("XACIONA_DB_POOL_MAX_WAITING", "0", "DATABASE_POOL_MAX_WAITING"),
        ("XACIONA_DB_POOL_MAX_WAITING", "10001", "DATABASE_POOL_MAX_WAITING"),
        ("XACIONA_DB_POOL_MAX_WAITING", "many", "DATABASE_POOL_MAX_WAITING"),
        ("XACIONA_DB_CONNECT_TIMEOUT", "0", "DATABASE_CONNECT_TIMEOUT"),
        ("XACIONA_DB_CONNECT_TIMEOUT", "301", "DATABASE_CONNECT_TIMEOUT"),
        ("XACIONA_DB_CONNECT_TIMEOUT", "5.5", "DATABASE_CONNECT_TIMEOUT"),
        ("XACIONA_DB_POOL_RECONNECT_TIMEOUT", "0", "DATABASE_POOL_RECONNECT_TIMEOUT"),
        ("XACIONA_DB_POOL_RECONNECT_TIMEOUT", "nan", "DATABASE_POOL_RECONNECT_TIMEOUT"),
        ("XACIONA_DB_POOL_RECONNECT_TIMEOUT", "301", "DATABASE_POOL_RECONNECT_TIMEOUT"),
        ("XACIONA_DB_POOL_CLOSE_TIMEOUT", "0", "DATABASE_POOL_CLOSE_TIMEOUT"),
        ("XACIONA_DB_POOL_CLOSE_TIMEOUT", "inf", "DATABASE_POOL_CLOSE_TIMEOUT"),
        ("XACIONA_DB_POOL_CLOSE_TIMEOUT", "301", "DATABASE_POOL_CLOSE_TIMEOUT"),
        ("XACIONA_DB_POOL_MAX_LIFETIME", "0", "DATABASE_POOL_MAX_LIFETIME"),
        ("XACIONA_DB_POOL_MAX_LIFETIME", "604801", "DATABASE_POOL_MAX_LIFETIME"),
        ("XACIONA_DB_POOL_MAX_IDLE", "0", "DATABASE_POOL_MAX_IDLE"),
        ("XACIONA_DB_POOL_MAX_IDLE", "86401", "DATABASE_POOL_MAX_IDLE"),
    ],
)
def test_invalid_pool_tuning_values_are_rejected(name, value, match):
    with pytest.raises(DatabaseConfigurationError, match=match):
        _pg_settings(**{name: value})


def test_process_connection_budget_is_explicit_and_excludes_other_roles():
    settings = _pg_settings(XACIONA_DB_POOL_MAX=12)
    assert settings.estimated_postgres_pool_connection_budget() == 12
    assert settings.estimated_postgres_pool_connection_budget(3) == 36


@pytest.mark.parametrize("process_count", [0, -1, 1.5, True, "2"])
def test_connection_budget_requires_a_positive_integer_process_count(process_count):
    settings = _pg_settings()
    with pytest.raises(ValueError, match="positive integer"):
        settings.estimated_postgres_pool_connection_budget(process_count)


def test_sqlite_settings_cannot_be_mistaken_for_a_postgresql_pool_budget():
    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite"})
    with pytest.raises(ValueError, match="requires the PostgreSQL backend"):
        settings.estimated_postgres_pool_connection_budget()


def test_pool_idle_timeout_cannot_exceed_connection_lifetime():
    with pytest.raises(DatabaseConfigurationError, match="MAX_IDLE cannot be greater"):
        _pg_settings(
            XACIONA_DB_POOL_MAX_LIFETIME=600,
            XACIONA_DB_POOL_MAX_IDLE=601,
        )
