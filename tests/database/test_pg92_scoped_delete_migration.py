from app.database.backends.postgresql_pg92_delete_migration_sql import PG92_SCOPED_ACCOUNT_DELETION_SQL
from app.database.backends.postgresql_migrations import POSTGRESQL_MIGRATIONS, _PG92_SCOPED_ACCOUNT_DELETION_CHECKSUM


def test_pg92_scoped_deletion_is_a_forward_only_security_definer_migration():
    by_version = {migration.version: migration for migration in POSTGRESQL_MIGRATIONS}
    migration = by_version["0006"]
    assert migration.name == "pg92_scoped_account_deletion_cleanup"
    assert migration.transactional is True
    assert migration.checksum == _PG92_SCOPED_ACCOUNT_DELETION_CHECKSUM
    assert len(migration.checksum) == 64

    sql = PG92_SCOPED_ACCOUNT_DELETION_SQL
    assert "CREATE OR REPLACE FUNCTION xaciona.pg9_admin_delete_account" in sql
    assert "SECURITY DEFINER" in sql
    assert "SET search_path = pg_catalog, xaciona" in sql
    assert "SET row_security = off" in sql
    assert "PERFORM xaciona.pg9_require_admin_actor(p_actor_user_id)" in sql
    assert "pg_advisory_xact_lock" in sql
    assert "DELETE FROM xaciona.join_requests AS jr" in sql
    assert "lower(jr.username) = lower(v_target.username)" in sql
    assert "DELETE FROM xaciona.users WHERE id = p_target_user_id" in sql
    assert "GRANT EXECUTE ON FUNCTION xaciona.pg9_admin_delete_account(BIGINT,BIGINT) TO xaciona_app" in sql
    assert "GRANT DELETE ON TABLE xaciona.join_requests TO xaciona_app" not in sql


def test_pg92_delete_migration_is_appended_after_immutable_pg91_migration():
    versions = [migration.version for migration in POSTGRESQL_MIGRATIONS]
    assert versions == ["0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008"]
    pg91 = next(migration for migration in POSTGRESQL_MIGRATIONS if migration.version == "0005")
    pg92 = next(migration for migration in POSTGRESQL_MIGRATIONS if migration.version == "0006")
    assert pg91.name == "pg91_scoped_administrator_account_operations"
    assert pg92.name == "pg92_scoped_account_deletion_cleanup"

def test_admin_delete_route_uses_scoped_postgresql_function_and_preserves_sqlite_path():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    route = (root / "app/routes/admin_accounts.py").read_text(encoding="utf-8")
    branch_start = route.index('if core.get_database_backend().name == "postgresql":')
    branch_else = route.index("\n        else:\n", branch_start)
    branch_end = route.index("\n\n        result = {", branch_else)
    pg_branch = route[branch_start:branch_else]
    sqlite_branch = route[branch_else:branch_end]

    assert "xaciona.pg9_admin_delete_account(?,?)" in pg_branch
    assert "DELETE FROM join_requests" not in pg_branch
    assert "DELETE FROM users" not in pg_branch
    assert 'delete_status == "last_active_admin"' in pg_branch
    assert 'delete_status == "not_found"' in pg_branch
    assert 'delete_status != "deleted"' in pg_branch
    assert "DELETE FROM join_requests" in sqlite_branch
    assert "DELETE FROM users" in sqlite_branch
    assert "admin_account_deleted" in pg_branch
    assert "admin_account_deleted" in sqlite_branch
