from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.database.pg8_connection_lifecycle_acceptance as acceptance


class _Result:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _ReadOnlyConnection:
    def __init__(self):
        self.statements = []
        self.rolled_back = False
        self.closed = False

    def execute(self, sql):
        self.statements.append(sql)
        if sql == "SHOW transaction_read_only":
            return _Result(("on",))
        if sql == "SELECT current_database(), current_user, current_schema()":
            return _Result(("xaciona_pg42_test", "xaciona_app", "xaciona"))
        if sql == "SELECT 1":
            return _Result((1,))
        return _Result(None)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class _Pool:
    closed = False

    def get_stats(self):
        return {"pool_size": 2, "requests_waiting": 0, "pool_name": "do-not-report"}


class _Backend:
    def __init__(self, settings):
        self.settings = settings
        self._pool = _Pool()
        self.connections = []
        self.commits = 0
        self.rollbacks = 0
        self.health = True

    @contextmanager
    def transaction(self):
        connection = _ReadOnlyConnection()
        self.connections.append(connection)
        try:
            yield connection
        except BaseException:
            connection.rollback()
            self.rollbacks += 1
            raise
        else:
            self.commits += 1

    def connect(self):
        connection = _ReadOnlyConnection()
        self.connections.append(connection)
        return connection

    def health_check(self):
        return self.health

    def close(self):
        self._pool.closed = True
        self._pool = None


def _settings(**overrides):
    values = {
        "backend": "postgresql",
        "postgres_host": "127.0.0.1",
        "postgres_port": 5432,
        "postgres_database": "xaciona_pg42_test",
        "postgres_user": "xaciona_app",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_read_only_lifecycle_acceptance_report_passes_and_sanitizes_pool_stats(tmp_path, monkeypatch):
    settings = _settings()
    backend_instances = []

    monkeypatch.setattr(acceptance, "load_database_settings", lambda: settings)

    def backend_factory(resolved):
        backend = _Backend(resolved)
        backend_instances.append(backend)
        return backend

    monkeypatch.setattr(acceptance, "PostgreSQLBackend", backend_factory)
    report_path = tmp_path / "lifecycle.json"

    report = acceptance.run_acceptance(report_path=report_path)

    assert report["status"] == "passed"
    assert all(report["checks"].values())
    assert report["safety"]["transactions_confirmed_read_only"] is True
    assert report["safety"]["application_data_writes_performed"] is False
    assert report["safety"]["schema_or_migration_changes_performed"] is False
    assert report["pool_stats_before_shutdown"] == {"pool_size": 2, "requests_waiting": 0}
    assert report_path.is_file()
    assert backend_instances[0].commits == 2
    assert backend_instances[0].rollbacks == 1
    assert backend_instances[0]._pool is None


def test_acceptance_refuses_nonlocal_host_before_opening_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: _settings(postgres_host="db.example.test"))
    backend_called = False

    def backend_factory(settings):
        nonlocal backend_called
        backend_called = True
        raise AssertionError("backend must not be constructed for a remote host")

    monkeypatch.setattr(acceptance, "PostgreSQLBackend", backend_factory)
    with pytest.raises(RuntimeError, match="local staging"):
        acceptance.run_acceptance(report_path=tmp_path / "blocked.json")
    assert backend_called is False


@pytest.mark.parametrize("database", ["production", "xaciona_test", "xaciona_pg42"])
def test_acceptance_refuses_nonstaging_database_names(tmp_path, monkeypatch, database):
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: _settings(postgres_database=database))
    with pytest.raises(RuntimeError, match="dedicated xaciona_pg"):
        acceptance.run_acceptance(report_path=tmp_path / "blocked.json")


def test_acceptance_requires_runtime_role(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "load_database_settings", lambda: _settings(postgres_user="xaciona_migrator"))
    with pytest.raises(RuntimeError, match="xaciona_app"):
        acceptance.run_acceptance(report_path=tmp_path / "blocked.json")
