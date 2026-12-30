from types import SimpleNamespace
import sqlite3

import pytest

from tools.database_migration.pg7_rehearsal_evidence import compare_table
from tools.database_migration.pg7_rehearsal_target import permits_disposable_port
from tools.database_migration.pg7_hardening import _accepted_migration_state


def settings(**changes):
    values = dict(postgres_port=43210, postgres_host="127.0.0.1",
                  postgres_database="xaciona_pg42_rehearsal_123456abcdef_test",
                  postgres_ssl_mode="verify-full", postgres_ssl_root_cert="synthetic.crt")
    values.update(changes)
    return SimpleNamespace(**values)


def test_disposable_port_requires_explicit_verified_local_tls(monkeypatch):
    monkeypatch.delenv("XACIONA_PG7_DISPOSABLE_PORT", raising=False)
    assert not permits_disposable_port(settings())
    monkeypatch.setenv("XACIONA_PG7_DISPOSABLE_PORT", "43210")
    assert permits_disposable_port(settings())
    for change in ({"postgres_host": "localhost"}, {"postgres_host": "192.0.2.1"},
                   {"postgres_port": 43211}, {"postgres_database": "xaciona_pg42_staging_test"},
                   {"postgres_ssl_mode": "require"}, {"postgres_ssl_root_cert": ""}):
        assert not permits_disposable_port(settings(**change))
    monkeypatch.setenv("XACIONA_PG7_DISPOSABLE_PORT", "9" * 5000)
    assert not permits_disposable_port(settings())


def test_strict_comparison_detects_changed_missing_and_duplicate_rows():
    def connection():
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        return conn

    source, target = connection(), connection()
    try:
        target.execute("ATTACH DATABASE ':memory:' AS xaciona")
        source.execute("CREATE TABLE sample (id INTEGER, value TEXT)")
        target.execute("CREATE TABLE xaciona.sample (id INTEGER, value TEXT)")
        source.executemany("INSERT INTO sample VALUES (?,?)", [(1, "a"), (2, "b")])
        target.executemany("INSERT INTO xaciona.sample VALUES (?,?)", [(1, "a"), (2, "b")])
        compare = lambda: compare_table(source, target, "sample", ("id", "value"), ("id",))
        assert compare()["all_fields_match"]
        target.execute("UPDATE xaciona.sample SET value='changed' WHERE id=2")
        assert not compare()["all_fields_match"]
        target.execute("DELETE FROM xaciona.sample WHERE id=2")
        assert compare()["target_rows"] == 1
        target.execute("INSERT INTO xaciona.sample VALUES (1,'a')")
        assert compare()["target_duplicate_keys"] == 1
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize("current,pending,expected", [
    ("0002", ["0003", "0004"], True), ("0003", ["0004"], True),
    ("0002", ["0003", "0004", "0005"], False), ("0008", [], False),
])
def test_pg76_authorizes_only_its_reviewed_boundary(current, pending, expected):
    assert _accepted_migration_state(current, pending) is expected
