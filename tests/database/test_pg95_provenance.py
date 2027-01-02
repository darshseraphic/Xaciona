"""Synthetic tests for PG-9.5 provenance capture; no database is contacted."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from scripts.database import pg95_provenance as provenance


@pytest.mark.parametrize("start,end,clean", [
    (("a" * 40, True), ("a" * 40, True), True),
    (("a" * 40, False), ("a" * 40, True), False),
    (("a" * 40, True), ("a" * 40, False), False),
    (("a" * 40, True), ("b" * 40, True), False),
])
def test_git_provenance_requires_same_clean_checkout(monkeypatch, start, end, clean):
    monkeypatch.setattr(provenance, "git_snapshot", lambda: end)
    assert provenance.finish_git_provenance(start) == {"git_commit": start[0], "working_tree_clean": clean}


def test_git_failure_never_marks_clean(monkeypatch):
    def unavailable():
        raise RuntimeError("unavailable")

    monkeypatch.setattr(provenance, "git_snapshot", unavailable)
    assert provenance.finish_git_provenance(("a" * 40, True))["working_tree_clean"] is False


def test_git_snapshot_uses_head_and_untracked_status(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=("a" * 40 + "\n").encode() if args[1] == "rev-parse" else b"?? new.py\n")

    monkeypatch.setattr(provenance.subprocess, "run", run)
    assert provenance.git_snapshot() == ("a" * 40, False)
    assert calls == [["git", "rev-parse", "--verify", "HEAD"],
                     ["git", "status", "--porcelain=v1", "--untracked-files=normal"]]


@pytest.mark.parametrize("row,valid", [
    (("load_test", "18.7", 180007, "654321"), True),
    (("other_test", "18.7", 180007, "654321"), False),
    (("load_test", "17.9", 170009, "654321"), False),
    (("load_test", "18.7", 180007, ""), False),
])
def test_database_provenance_reads_verified_private_connection(monkeypatch, row, valid):
    import psycopg

    class Connection:
        def execute(self, query):
            assert "pg_control_system()" in query
            return self

        def fetchone(self):
            return row

    def connect(**kwargs):
        assert kwargs == {"dbname": "load_test", "sslmode": "verify-full"}
        return nullcontext(Connection())

    monkeypatch.setattr(psycopg, "connect", connect)
    identity = {"database": "load_test", "admin": {"sslmode": "verify-full"}}
    if valid:
        assert provenance.database_provenance(identity) == {
            "database": "load_test", "postgresql_version": "18.7", "system_identifier": "654321"}
    else:
        with pytest.raises(RuntimeError, match="Unexpected private PostgreSQL identity"):
            provenance.database_provenance(identity)
