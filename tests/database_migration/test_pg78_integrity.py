from __future__ import annotations

import pytest

from tools.database_migration.pg7_integrity import PG78Error, _count_run_audit_events


class _CountSpy:
    def __init__(self, count: int):
        self.count = count
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, statement: str, parameters: tuple[object, ...]):
        self.calls.append((statement, parameters))
        return self

    def fetchone(self):
        return (self.count,)


def test_pg78_counts_only_the_current_unique_audit_scope_and_new_event_ids():
    connection = _CountSpy(16)
    scope = "pg7.8.concurrent.audit.0123456789abcdef"

    assert _count_run_audit_events(connection, audit_scope=scope, before_event_id=100) == 16
    assert connection.calls == [(
        "SELECT COUNT(*) FROM security_audit_events WHERE action_scope=? AND id>?",
        (scope, 100),
    )]


def test_pg78_rejects_non_run_scopes_and_invalid_start_ids():
    connection = _CountSpy(0)
    with pytest.raises(PG78Error):
        _count_run_audit_events(connection, audit_scope="pg7.8.concurrent.audit", before_event_id=0)
    with pytest.raises(PG78Error):
        _count_run_audit_events(connection, audit_scope="pg7.8.concurrent.audit.run", before_event_id=-1)
    assert connection.calls == []
