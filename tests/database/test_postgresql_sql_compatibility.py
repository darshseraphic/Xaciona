from __future__ import annotations

from types import SimpleNamespace

from app import main as core
from app.routes.audit import _filters


def test_postgresql_audit_search_uses_ascii_casefold_and_c_collation(monkeypatch):
    monkeypatch.setattr(core, "get_database_backend", lambda: SimpleNamespace(name="postgresql"))
    where, values = _filters(
        severity=None, event_type=None, result=None, actor_user_id=None, target_user_id=None,
        start=None, end=None, search="Admin%_Ä",
    )
    assert where.count("translate(") == 10
    assert where.count('COLLATE "C" LIKE') == 5
    assert "ILIKE" not in where
    assert values == [r"%Admin\%\_Ä%"] * 5


def test_sqlite_audit_search_keeps_native_like_clause(monkeypatch):
    monkeypatch.setattr(core, "get_database_backend", lambda: SimpleNamespace(name="sqlite"))
    where, values = _filters(
        severity=None, event_type=None, result=None, actor_user_id=None, target_user_id=None,
        start=None, end=None, search="Admin",
    )
    assert "event_type LIKE ?" in where
    assert "translate(" not in where
    assert values == ["%Admin%"] * 5
