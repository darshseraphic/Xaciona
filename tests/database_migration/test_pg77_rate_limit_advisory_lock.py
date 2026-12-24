"""Regression tests for PostgreSQL rate-limit advisory-lock key encoding."""
from __future__ import annotations

from app import rate_limit


class _PostgreSQLBackend:
    name = "postgresql"


class _Connection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, sql: str, parameters=()):
        self.calls.append((sql, tuple(parameters)))
        return object()


def test_postgresql_rate_limit_lock_parameter_contains_no_nul(monkeypatch):
    monkeypatch.setattr(rate_limit, "get_database_backend", lambda: _PostgreSQLBackend())
    connection = _Connection()

    rate_limit._lock_rate_limit_bucket(connection, "login_source", "a" * 64)

    assert len(connection.calls) == 1
    sql, parameters = connection.calls[0]
    assert sql == "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))"
    assert len(parameters) == 1
    lock_key = parameters[0]
    assert isinstance(lock_key, str)
    assert "\\x00" not in lock_key
    assert "\\0" not in lock_key
    assert lock_key == f"xaciona-rate-limit-v1:{'login_source'.encode('utf-8').hex()}:{'a' * 64}"


def test_postgresql_rate_limit_lock_key_is_deterministic_and_scope_specific(monkeypatch):
    monkeypatch.setattr(rate_limit, "get_database_backend", lambda: _PostgreSQLBackend())
    first = _Connection()
    second = _Connection()
    third = _Connection()

    rate_limit._lock_rate_limit_bucket(first, "login_source", "b" * 64)
    rate_limit._lock_rate_limit_bucket(second, "login_source", "b" * 64)
    rate_limit._lock_rate_limit_bucket(third, "totp_source", "b" * 64)

    first_key = first.calls[0][1][0]
    second_key = second.calls[0][1][0]
    third_key = third.calls[0][1][0]

    assert first_key == second_key
    assert first_key != third_key
    assert all("\\x00" not in key and "\\0" not in key for key in (first_key, third_key))


def test_non_postgresql_backend_does_not_issue_advisory_lock(monkeypatch):
    class _SQLiteBackend:
        name = "sqlite"

    monkeypatch.setattr(rate_limit, "get_database_backend", lambda: _SQLiteBackend())
    connection = _Connection()

    rate_limit._lock_rate_limit_bucket(connection, "login_source", "c" * 64)

    assert connection.calls == []
