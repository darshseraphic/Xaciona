import pytest

from tools.database_migration import pg10_runtime_fixture_guard as guard


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class SyntheticConnection:
    def __init__(self, *, identity=None, extra_member=False):
        self.identity = identity or {
            "db": "xaciona_pg42_rehearsal_12345678_test", "session_role": "xaciona_migrator",
            "effective_role": "xaciona_owner", "host": "127.0.0.1", "port": 55432,
            "tls": True, "system_id": "12345", "read_only": "off",
        }
        self.extra_member = extra_member
        self.queries = []

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if "current_database()" in sql:
            return Result([self.identity])
        if sql in ("SET LOCAL ROLE NONE", "SET LOCAL ROLE xaciona_owner"):
            return Result([])
        if "pg_catalog.pg_stat_ssl" in sql:
            return Result([{"tls": self.identity["tls"]}])
        if "FROM xaciona.users" in sql:
            return Result([{"id": {"a": 1, "b": 2, "c": 3}[params[0][-1]], "is_active": 1, "is_admin": 0}])
        if "FROM xaciona.groups" in sql:
            return Result([{"id": 10, "kind": "chat"}])
        if "FROM xaciona.members" in sql:
            if "WHERE user_id IN" in sql:
                return Result([{"group_id": 10, "user_id": 1}, {"group_id": 10, "user_id": 2}])
            rows = [{"user_id": 1, "role": "admin"}, {"user_id": 2, "role": "member"}]
            return Result(rows + ([{"user_id": 4, "role": "member"}] if self.extra_member else []))
        if "FROM xaciona.blocked_users" in sql:
            return Result([{"n": 0}])
        raise AssertionError("Unexpected query")


@pytest.fixture
def representative_env(monkeypatch):
    monkeypatch.setenv("XACIONA_WP6_REPRESENTATIVE", "1")
    monkeypatch.setenv("XACIONA_WP6_SYNTHETIC_FIXTURE", "a" * 24)
    monkeypatch.setenv("XACIONA_WP6_TARGET_SYSTEM_ID", "12345")
    monkeypatch.setenv("XACIONA_WP6_TARGET_PORT", "55432")
    monkeypatch.setenv("XACIONA_WP6_TARGET_DATABASE", "xaciona_pg42_rehearsal_12345678_test")


def test_default_preserves_existing_selector(monkeypatch):
    monkeypatch.delenv("XACIONA_WP6_REPRESENTATIVE", raising=False)
    monkeypatch.delenv("XACIONA_WP6_SYNTHETIC_FIXTURE", raising=False)
    conn = SyntheticConnection()
    assert guard.account_fixture(conn) is None
    assert guard.conversation_fixture(conn) is None
    assert not conn.queries


def test_only_explicit_synthetic_fixture_selected(representative_env):
    conn = SyntheticConnection()
    assert guard.account_fixture(conn) == 1
    assert guard.conversation_fixture(conn) == (10, 1, 2, 3)
    for sql, params in conn.queries:
        if "FROM xaciona.users" in sql:
            assert params[0].startswith("wp6_" + "a" * 24 + "_")
            assert "WHERE username=?" in sql


def test_identity_mismatch_prevents_user_selection(representative_env):
    conn = SyntheticConnection()
    conn.identity["system_id"] = "999"
    with pytest.raises(guard.FixtureGuardError):
        guard.conversation_fixture(conn)
    assert len(conn.queries) == 1


def test_mixed_membership_and_missing_marker_fail_closed(representative_env, monkeypatch):
    with pytest.raises(guard.FixtureGuardError):
        guard.conversation_fixture(SyntheticConnection(extra_member=True))
    monkeypatch.delenv("XACIONA_WP6_SYNTHETIC_FIXTURE")
    conn = SyntheticConnection()
    with pytest.raises(guard.FixtureGuardError):
        guard.account_fixture(conn)
    assert not conn.queries


def test_external_alert_configuration_blocks_probe(representative_env, monkeypatch):
    monkeypatch.setenv("XACIONA_PG94_WARNING_WEBHOOK_URL", "synthetic-placeholder")
    conn = SyntheticConnection()
    with pytest.raises(guard.FixtureGuardError):
        guard.account_fixture(conn)
    assert not conn.queries


def test_unverified_tls_restores_role_and_blocks_fixture(representative_env):
    conn = SyntheticConnection()
    conn.identity["tls"] = False
    with pytest.raises(guard.FixtureGuardError):
        guard.account_fixture(conn)
    assert conn.queries[-1][0] == "SET LOCAL ROLE xaciona_owner"
    assert not any("FROM xaciona.users" in sql for sql, _ in conn.queries)
