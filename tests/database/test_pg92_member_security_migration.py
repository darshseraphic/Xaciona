from app.database.backends.postgresql_pg92_member_security_sql import PG92_MEMBER_SECURITY_SQL
from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS, _PG92_MEMBER_SECURITY_CHECKSUM


def test_pg92_member_security_is_forward_only_migration_0007():
    by_version = {migration.version: migration for migration in POSTGRESQL_MIGRATIONS}
    migration = by_version["0007"]
    assert migration.name == "pg92_scoped_member_security_operations"
    assert migration.transactional is True
    assert migration.checksum == _PG92_MEMBER_SECURITY_CHECKSUM
    assert len(migration.checksum) == 64
    assert [item.version for item in POSTGRESQL_MIGRATIONS] == ["0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008"]


def test_pg92_member_functions_are_narrow_security_definer_operations():
    sql = PG92_MEMBER_SECURITY_SQL
    names = (
        "pg9_member_change_password",
        "pg9_member_begin_totp_enrollment",
        "pg9_member_complete_totp_enrollment",
        "pg9_member_disable_totp",
        "pg9_member_tombstone_account",
    )
    assert sql.count("SECURITY DEFINER") == 5
    assert sql.count("SET search_path = pg_catalog, xaciona") == 5
    assert sql.count("SET row_security = off") == 5
    assert sql.count("session_user <> 'xaciona_app'") == 5
    for name in names:
        assert f"CREATE OR REPLACE FUNCTION xaciona.{name}" in sql
        assert f"GRANT EXECUTE ON FUNCTION xaciona.{name}" in sql
        assert f"REVOKE ALL ON FUNCTION xaciona.{name}" in sql
    assert "GRANT UPDATE ON TABLE xaciona.users" not in sql
    assert "GRANT DELETE ON TABLE xaciona.users" not in sql


def test_pg92_member_account_cleanup_is_a_new_scoped_forward_only_migration_0008():
    from app.database.backends.postgresql_pg92_member_delete_cleanup_sql import PG92_MEMBER_DELETE_CLEANUP_SQL
    from app.database.backends.postgresql_migrations import _PG92_MEMBER_DELETE_CLEANUP_CHECKSUM

    by_version = {migration.version: migration for migration in POSTGRESQL_MIGRATIONS}
    migration = by_version["0008"]
    assert migration.name == "pg92_scoped_member_account_cleanup"
    assert migration.transactional is True
    assert migration.checksum == _PG92_MEMBER_DELETE_CLEANUP_CHECKSUM
    assert len(migration.checksum) == 64

    sql = PG92_MEMBER_DELETE_CLEANUP_SQL
    assert "CREATE OR REPLACE FUNCTION xaciona.pg9_member_delete_account" in sql
    assert "SECURITY DEFINER" in sql
    assert "SET search_path = pg_catalog, xaciona" in sql
    assert "SET row_security = off" in sql
    assert "session_user <> 'xaciona_app'" in sql
    assert "xaciona.pg9_member_tombstone_account" in sql
    for table in (
        "security_verification_grants", "totp_recovery_codes", "sessions",
        "login_challenges", "user_settings", "privacy_exceptions",
        "blocked_users", "uploads",
    ):
        assert f"DELETE FROM xaciona.{table}" in sql
    assert "GRANT DELETE ON TABLE" not in sql
    assert "GRANT EXECUTE ON FUNCTION xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT) TO xaciona_app" in sql


def test_pg92_member_self_delete_route_uses_scoped_cleanup_and_preserves_sqlite_path():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    route = (root / "app/routes/account_lifecycle.py").read_text(encoding="utf-8")
    start = route.index('if core.get_database_backend().name == "postgresql":', route.index('@router.post("/api/me/delete")'))
    else_at = route.index("\n        else:\n", start)
    end = route.index("\n\n        core._audit_security_event", else_at)
    pg_branch = route[start:else_at]
    sqlite_branch = route[else_at:end]

    assert "xaciona.pg9_member_delete_account(?,?,?)" in pg_branch
    assert "DELETE FROM user_settings" not in pg_branch
    assert "DELETE FROM sessions" not in pg_branch
    assert 'outcome == "last_active_admin"' in pg_branch
    assert 'outcome == "not_found"' in pg_branch
    assert 'outcome != "tombstoned"' in pg_branch
    assert "DELETE FROM user_settings" in sqlite_branch
    assert "DELETE FROM sessions" in sqlite_branch
