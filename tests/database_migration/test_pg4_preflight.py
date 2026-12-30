from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.database.backends.sqlite_schema import SCHEMA
from tools.database_migration.pg4_preflight import run_preflight, _write_report


NOW = 1_800_000_000


def make_source(path: Path) -> Path:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA)
        connection.execute(
            "INSERT INTO security_state(key,value,updated_at) VALUES('bootstrap_completed','1',?)",
            (NOW,),
        )
        connection.commit()
    finally:
        connection.close()
    return path


def add_user(connection: sqlite3.Connection, *, user_id: int = 1, username: str = "test-account") -> None:
    connection.execute(
        "INSERT INTO users(id,username,display_name,bio,password_hash,is_admin,is_active,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (user_id, username, "Test Display", "Bio", "$argon2id$test-only-hash", 0, 1, NOW - 100),
    )


def test_empty_current_schema_passes_without_writing_source(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    before = source.read_bytes()

    report = run_preflight(sqlite_path=source, now_epoch=NOW)

    assert report["phase"] == "PG-4.1"
    assert report["status"] == "passed"
    assert report["source_preflight"]["schema"]["status"] == "passed"
    assert report["source_preflight"]["inventory"]["users"]["total"] == 0
    assert report["writes_performed"] is False
    assert report["cutover_authorized"] is False
    assert source.read_bytes() == before


def test_account_inventory_is_count_only_and_does_not_leak_secrets(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    connection = sqlite3.connect(source)
    try:
        add_user(connection, username="private-user-name")
        connection.execute(
            "INSERT INTO sessions(token_hash,user_id,created_at,expires_at,session_id,last_seen_at,"
            "user_agent,ip_address,csrf_token_hash) VALUES(?,?,?,?,?,?,?,?,?)",
            ("private-session-hash", 1, NOW - 20, NOW + 100, "private-session-id", NOW,
             "private-user-agent", "192.0.2.10", "private-csrf-hash"),
        )
        connection.execute(
            "INSERT INTO login_challenges(token_hash,user_id,created_at,expires_at,attempts) "
            "VALUES(?,?,?,?,?)",
            ("private-challenge-hash", 1, NOW - 10, NOW + 100, 1),
        )
        connection.execute(
            "INSERT INTO user_settings(user_id) VALUES(1)"
        )
        connection.commit()
    finally:
        connection.close()

    report = run_preflight(sqlite_path=source, now_epoch=NOW)
    encoded = json.dumps(report)

    assert report["status"] == "passed"
    inventory = report["source_preflight"]["inventory"]
    assert inventory["users"]["total"] == 1
    assert inventory["sessions"]["unexpired"] == 1
    assert inventory["login_challenges"]["unexpired"] == 1
    assert inventory["account_preferences"]["user_settings"] == 1
    for forbidden in (
        "private-user-name", "$argon2id$test-only-hash", "private-session-hash",
        "private-challenge-hash", "private-user-agent", "192.0.2.10",
        "private-csrf-hash", "private-session-id",
    ):
        assert forbidden not in encoded


def test_expired_sessions_and_challenges_are_counted_not_changed(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    connection = sqlite3.connect(source)
    try:
        add_user(connection)
        connection.execute(
            "INSERT INTO sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
            ("expired-session-hash", 1, NOW - 200, NOW - 100),
        )
        connection.execute(
            "INSERT INTO login_challenges(token_hash,user_id,created_at,expires_at,attempts) VALUES(?,?,?,?,?)",
            ("expired-challenge-hash", 1, NOW - 200, NOW - 100, 2),
        )
        connection.commit()
    finally:
        connection.close()

    before = source.read_bytes()
    report = run_preflight(sqlite_path=source, now_epoch=NOW)
    after = source.read_bytes()

    assert report["status"] == "passed"
    assert report["source_preflight"]["inventory"]["sessions"]["expired"] == 1
    assert report["source_preflight"]["inventory"]["login_challenges"]["expired"] == 1
    assert before == after


def test_missing_required_table_blocks_preflight(tmp_path: Path) -> None:
    source = tmp_path / "old.db"
    connection = sqlite3.connect(source)
    connection.execute("CREATE TABLE users(id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()

    report = run_preflight(sqlite_path=source, now_epoch=NOW)

    assert report["status"] == "blocked"
    assert report["source_preflight"]["schema"]["status"] == "failed"
    assert "users" in report["source_preflight"]["schema"]["missing_columns"]
    assert report["writes_performed"] is False


def test_foreign_key_violations_block_preflight(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    connection = sqlite3.connect(source)
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "INSERT INTO sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
            ("orphan-session-hash", 999, NOW - 10, NOW + 100),
        )
        connection.commit()
    finally:
        connection.close()

    report = run_preflight(sqlite_path=source, now_epoch=NOW)

    assert report["status"] == "blocked"
    assert report["source_preflight"]["foreign_keys"]["status"] == "failed"
    assert report["source_preflight"]["checks"]["orphan_sessions"] == 1


def test_bootstrap_marker_must_be_completed_when_accounts_exist(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    connection = sqlite3.connect(source)
    try:
        add_user(connection)
        connection.execute("UPDATE security_state SET value='0' WHERE key='bootstrap_completed'")
        connection.commit()
    finally:
        connection.close()

    report = run_preflight(sqlite_path=source, now_epoch=NOW)

    assert report["status"] == "blocked"
    assert any(issue["code"] == "bootstrap_marker_not_completed" for issue in report["issues"])


def test_existing_totp_key_is_validated_without_reporting_seed(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    key = Fernet.generate_key()
    fernet = Fernet(key)
    encrypted = fernet.encrypt(b"JBSWY3DPEHPK3PXP")
    connection = sqlite3.connect(source)
    try:
        add_user(connection)
        connection.execute(
            "UPDATE users SET totp_enabled=1,totp_secret_enc=?,totp_last_counter=42 WHERE id=1",
            (encrypted,),
        )
        connection.commit()
    finally:
        connection.close()
    key_path = tmp_path / "totp.key"
    key_path.write_bytes(key)
    key_path.chmod(0o600)

    report = run_preflight(sqlite_path=source, totp_key_path=key_path, now_epoch=NOW)
    encoded = json.dumps(report)

    assert report["status"] == "passed"
    assert report["source_preflight"]["totp_key"]["status"] == "valid"
    assert report["source_preflight"]["totp_key"]["encrypted_values_checked"] == 1
    assert "JBSWY3DPEHPK3PXP" not in encoded
    assert encrypted.decode("ascii") not in encoded
    assert key.decode("ascii") not in encoded


def test_wrong_totp_key_blocks_preflight(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    connection = sqlite3.connect(source)
    try:
        add_user(connection)
        connection.execute(
            "UPDATE users SET totp_enabled=1,totp_secret_enc=? WHERE id=1",
            (Fernet(Fernet.generate_key()).encrypt(b"JBSWY3DPEHPK3PXP"),),
        )
        connection.commit()
    finally:
        connection.close()
    key_path = tmp_path / "totp.key"
    key_path.write_bytes(Fernet.generate_key())
    key_path.chmod(0o600)

    report = run_preflight(sqlite_path=source, totp_key_path=key_path, now_epoch=NOW)

    assert report["status"] == "blocked"
    assert report["source_preflight"]["totp_key"]["status"] == "failed"


def test_purged_join_request_with_residual_data_blocks_preflight(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    connection = sqlite3.connect(source)
    try:
        connection.execute(
            "INSERT INTO join_requests(username,password_hash,display_name,request_token_hash,status,"
            "denied_count,data_purged,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("purged-request", "residual-password-hash", "Should Not Exist", "token-hash", "denied", 3, 1, NOW, NOW),
        )
        connection.commit()
    finally:
        connection.close()

    report = run_preflight(sqlite_path=source, now_epoch=NOW)

    assert report["status"] == "blocked"
    assert report["source_preflight"]["checks"]["purged_requests_with_residual_data"] == 1


def test_read_only_uri_refuses_symlink(tmp_path: Path) -> None:
    source = make_source(tmp_path / "officechat.db")
    link = tmp_path / "linked.db"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks are not available in this test environment")

    report = run_preflight(sqlite_path=link, now_epoch=NOW)

    assert report["status"] == "blocked"
    assert "symbolic link" in report["source_preflight"]["error"]


def test_report_writer_refuses_overwrite(tmp_path: Path) -> None:
    destination = tmp_path / "report.json"
    destination.write_text('{"existing": true}\n', encoding="utf-8")
    with pytest.raises(Exception, match="already exists"):
        _write_report(destination, {"safe": True})
    assert json.loads(destination.read_text(encoding="utf-8")) == {"existing": True}

class _FakeCursor:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return tuple(self.rows)


class _FakePostgreSQLConnection:
    def __init__(self, identity: dict[str, object]):
        self.identity = identity
        self.statements: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, parameters=()):
        from app.database.backends.postgresql_schema import REQUIRED_INDEXES, REQUIRED_TABLE_COLUMNS

        self.statements.append(sql)
        if sql == "BEGIN READ ONLY" or sql == "SET LOCAL search_path TO xaciona" or sql == "ROLLBACK":
            return _FakeCursor()
        if "FROM pg_catalog.pg_roles" in sql:
            return _FakeCursor([self.identity])
        if "pg_catalog.pg_attribute" in sql:
            return _FakeCursor([
                {"table_name": table, "column_name": column}
                for table, columns in REQUIRED_TABLE_COLUMNS.items()
                for column in columns
            ])
        if "pg_catalog.pg_index" in sql:
            return _FakeCursor([{"indexname": index} for index in REQUIRED_INDEXES])
        if "has_table_privilege" in sql:
            return _FakeCursor([{
                "users_select": True,
                "join_requests_select": True,
                "sessions_select": True,
                "challenges_select": True,
                "settings_select": True,
                "privacy_select": True,
                "migration_ledger_select": False,
            }])
        raise AssertionError(f"Unexpected PostgreSQL preflight query: {sql}")


def _install_fake_psycopg(monkeypatch, connection: _FakePostgreSQLConnection):
    import sys
    import types

    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda **kwargs: connection
    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()
    fake_psycopg.rows = fake_rows
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)


def test_postgresql_readiness_uses_read_only_transaction_and_restricted_app_role(monkeypatch) -> None:
    import sys
    from types import SimpleNamespace
    from tools.database_migration import pg4_preflight

    connection = _FakePostgreSQLConnection({
        "database_name": "xaciona_pg39_test",
        "role_name": "xaciona_app",
        "is_superuser": False,
        "can_create_database": False,
        "can_create_roles": False,
        "bypasses_rls": False,
        "inherits_roles": False,
        "can_login": True,
        "can_replicate": False,
        "has_role_memberships": False,
        "transaction_read_only": "on",
        "schema_usage": True,
        "schema_create": False,
        "database_create": False,
        "database_temp": False,
    })
    _install_fake_psycopg(monkeypatch, connection)
    options = {}
    def connect(**kwargs):
        options.update(kwargs)
        return connection
    monkeypatch.setattr(sys.modules["psycopg"], "connect", connect)
    monkeypatch.setattr(pg4_preflight, "load_database_settings", lambda: SimpleNamespace(
        postgres_database="xaciona_pg39_test", postgres_host="127.0.0.1", postgres_user="xaciona_app",
        postgres_password="not-reported-test-secret", postgres_port=5432, postgres_ssl_mode="verify-full",
        postgres_ssl_root_cert="synthetic-ca.crt",
    ))

    result = pg4_preflight._inspect_postgresql_readiness()

    assert result["status"] == "passed"
    assert result["transaction_read_only"] is True
    assert result["role_restricted"] is True
    assert result["has_role_memberships"] is False
    assert result["migration_ledger_select_access"] is False
    assert result["schema_create_access"] is False
    assert result["database_create_access"] is False
    assert result["database_temp_access"] is False
    assert result["schema"]["valid"] is True
    assert connection.statements[0] == "BEGIN READ ONLY"
    assert connection.statements[-1] == "ROLLBACK"
    assert options["sslmode"] == "verify-full" and options["gssencmode"] == "disable"
    assert options["sslrootcert"] == "synthetic-ca.crt"
    assert "not-reported-test-secret" not in json.dumps(result)


def test_postgresql_preflight_refuses_non_isolated_database(monkeypatch) -> None:
    from types import SimpleNamespace
    from tools.database_migration import pg4_preflight

    monkeypatch.setattr(pg4_preflight, "load_database_settings", lambda: SimpleNamespace(
        postgres_database="xaciona", postgres_host="127.0.0.1", postgres_user="xaciona_app",
        postgres_password="not-reported-test-secret", postgres_port=5432, postgres_ssl_mode="disable",
    ))

    with pytest.raises(pg4_preflight.PreflightError, match="isolated database"):
        pg4_preflight._inspect_postgresql_readiness()


def test_postgresql_readiness_blocks_app_role_with_role_membership(monkeypatch) -> None:
    from types import SimpleNamespace
    from tools.database_migration import pg4_preflight

    connection = _FakePostgreSQLConnection({
        "database_name": "xaciona_pg39_test",
        "role_name": "xaciona_app",
        "is_superuser": False,
        "can_create_database": False,
        "can_create_roles": False,
        "bypasses_rls": False,
        "inherits_roles": False,
        "can_login": True,
        "can_replicate": False,
        "has_role_memberships": True,
        "transaction_read_only": "on",
        "schema_usage": True,
        "schema_create": False,
        "database_create": False,
        "database_temp": False,
    })
    _install_fake_psycopg(monkeypatch, connection)
    monkeypatch.setattr(pg4_preflight, "load_database_settings", lambda: SimpleNamespace(
        postgres_database="xaciona_pg39_test", postgres_host="127.0.0.1", postgres_user="xaciona_app",
        postgres_password="not-reported-test-secret", postgres_port=5432, postgres_ssl_mode="disable",
    ))

    result = pg4_preflight._inspect_postgresql_readiness()

    assert result["status"] == "blocked"
    assert result["role_restricted"] is False
    assert result["has_role_memberships"] is True
