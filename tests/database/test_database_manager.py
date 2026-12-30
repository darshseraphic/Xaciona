from __future__ import annotations

from app.database.manager import (
    close_database_backend,
    database_health_check,
    database_pool_diagnostics,
    get_database_backend,
)
from app.database.config import load_database_settings


def test_manager_returns_cached_sqlite_backend_for_same_settings(tmp_path):
    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path)})
    first = get_database_backend(settings)
    second = get_database_backend(settings)
    assert first is second
    assert first.name == "sqlite"
    close_database_backend(settings)


def test_manager_uses_separate_backend_instances_for_different_settings(tmp_path):
    first_settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path / "one")})
    second_settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path / "two")})
    first = get_database_backend(first_settings)
    second = get_database_backend(second_settings)
    assert first is not second
    assert first.database_path != second.database_path
    close_database_backend(first_settings)
    close_database_backend(second_settings)


def test_manager_health_check_uses_selected_backend(tmp_path):
    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path)})
    backend = get_database_backend(settings)
    connection = backend.connect()
    connection.close()
    assert database_health_check(settings) is True
    close_database_backend(settings)


def test_close_all_backend_instances_is_safe():
    close_database_backend()


def test_manager_pool_diagnostics_reports_sqlite_as_not_applicable(tmp_path):
    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path)})
    diagnostics = database_pool_diagnostics(settings)
    assert diagnostics["backend"] == "sqlite"
    assert diagnostics["pool_initialized"] is False
    assert diagnostics["pool_stats_available"] is False
    assert diagnostics["reason"] == "connection_pool_not_used_by_this_backend"
    close_database_backend(settings)
