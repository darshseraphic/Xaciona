from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.database.pg8_health_observability_acceptance as acceptance


class _Result:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _Connection:
    def __init__(self):
        self.statements = []
        self.rolled_back = False
        self.closed = False

    def execute(self, sql):
        self.statements.append(sql)
        if sql == "SHOW transaction_read_only":
            return _Result(("on",))
        if sql == "SELECT 1":
            return _Result((1,))
        return _Result(None)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class _Pool:
    def __init__(self):
        self.closed = False
        self.check_calls = 0

    def check(self):
        self.check_calls += 1

    def get_stats(self):
        return {
            "pool_size": 2,
            "pool_available": 2,
            "requests_waiting": 0,
            "connections_errors": 0,
            "password": "must-not-be-reported",
        }


class _Backend:
    def __init__(self, settings):
        self.settings = settings
        self._pool = _Pool()
        self.connections = []
        self.health = True
        self.closed_pool = None

    def check_pool_connections(self):
        self._pool.check()
        return self.health

    def health_check(self):
        return self.health

    @contextmanager
    def transaction(self):
        connection = _Connection()
        self.connections.append(connection)
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            pass

    def pool_diagnostics(self):
        return {
            "backend": "postgresql",
            "pool_initialized": True,
            "pool_open": True,
            "configuration": {
                "maximum_connection_lifetime_seconds": self.settings.postgres_pool_max_lifetime,
                "maximum_idle_seconds": self.settings.postgres_pool_max_idle,
                "reconnect_timeout_seconds": self.settings.postgres_pool_reconnect_timeout,
                "background_reconnection_enabled": True,
                "checkout_connection_check_enabled": True,
            },
            "pool_stats_available": True,
            "pool_stats": {
                "pool_size": 2,
                "pool_available": 2,
                "requests_waiting": 0,
                "connections_errors": 0,
            },
            "application_metrics": {
                "checkouts": {},
                "queries": {},
                "transactions": {},
                "health_checks": {},
            },
            "recovery": {"reconnect_failure_events": 0, "last_reconnect_failure_utc": None},
        }

    def close(self):
        self._pool.closed = True
        self.closed_pool = self._pool
        self._pool = None


def _settings(**overrides):
    values = {
        "backend": "postgresql",
        "postgres_host": "127.0.0.1",
        "postgres_port": 5432,
        "postgres_database": "xaciona_pg42_test",
        "postgres_user": "xaciona_app",
        "postgres_pool_max_lifetime": 3600.0,
        "postgres_pool_max_idle": 600.0,
        "postgres_pool_reconnect_timeout": 30.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_health_observability_acceptance_passes_and_records_safety(tmp_path, monkeypatch):
    settings = _settings()
    backends = []
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: settings)

    def factory(resolved):
        backend = _Backend(resolved)
        backends.append(backend)
        return backend

    monkeypatch.setattr(acceptance, "PostgreSQLBackend", factory)
    report = acceptance.run_acceptance(report_path=tmp_path / "pg84-85.json")

    assert report["status"] == "passed"
    assert all(report["checks"].values())
    assert report["safety"]["transactions_confirmed_read_only"] is True
    assert report["safety"]["application_data_writes_performed"] is False
    assert report["restart_recovery_simulation_performed"] is False
    assert backends[0].closed_pool.closed is True
    assert backends[0]._pool is None


def test_acceptance_refuses_nonlocal_host_before_backend_creation(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: _settings(postgres_host="remote.example"))
    called = False

    def factory(_settings):
        nonlocal called
        called = True
        raise AssertionError("backend construction must be blocked")

    monkeypatch.setattr(acceptance, "PostgreSQLBackend", factory)
    with pytest.raises(RuntimeError, match="local staging"):
        acceptance.run_acceptance(report_path=tmp_path / "blocked.json")
    assert called is False


@pytest.mark.parametrize("database", ["production", "xaciona_pg42", "xaciona_test"])
def test_acceptance_refuses_nonstaging_database_names(tmp_path, monkeypatch, database):
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: _settings(postgres_database=database))
    with pytest.raises(RuntimeError, match="dedicated xaciona_pg"):
        acceptance.run_acceptance(report_path=tmp_path / "blocked.json")


def test_acceptance_requires_runtime_role(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: _settings(postgres_user="xaciona_migrator"))
    with pytest.raises(RuntimeError, match="xaciona_app"):
        acceptance.run_acceptance(report_path=tmp_path / "blocked.json")


def test_acceptance_fails_when_health_check_fails(tmp_path, monkeypatch):
    settings = _settings()
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: settings)

    class FailedBackend(_Backend):
        def __init__(self, resolved):
            super().__init__(resolved)
            self.health = False

    monkeypatch.setattr(acceptance, "PostgreSQLBackend", FailedBackend)
    report = acceptance.run_acceptance(report_path=tmp_path / "failed.json")
    assert report["status"] == "failed"
    assert report["checks"]["backend_health_check"] is False
    assert report["safety"]["application_data_writes_performed"] is False


def test_diagnostics_secret_keys_are_rejected_by_sanitizer():
    assert acceptance._contains_forbidden_key({"nested": {"session_id": "abc"}}) is True
    assert acceptance._contains_forbidden_key({"pool_stats": {"pool_size": 2}}) is False
