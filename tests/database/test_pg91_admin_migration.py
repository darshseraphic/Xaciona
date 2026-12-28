from __future__ import annotations

import re
from pathlib import Path

from app.database.backends.postgresql_pg9_admin_migration_sql import PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
from app.database.backends.postgresql_migrations import (
    POSTGRESQL_MIGRATIONS,
    _PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM,
    _PG7_SECURITY_FUNCTIONS_CHECKSUM,
    _PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM,
    _postgresql_migration_checksum,
)
from scripts.database.pg9_admin_permissions_migration import (
    ALLOWED_HOSTS,
    EXPECTED_CURRENT,
    EXPECTED_PENDING,
    TARGET_DATABASE_RE,
)


def test_pg91_migration_remains_immutable_before_pg92_forward_migrations():
    versions = [item.version for item in POSTGRESQL_MIGRATIONS]
    assert versions[:5] == ["0001", "0002", "0003", "0004", "0005"]
    assert versions[5:] == ["0006", "0007", "0008"]
    migration = next(item for item in POSTGRESQL_MIGRATIONS if item.version == "0005")
    assert migration.name == "pg91_scoped_administrator_account_operations"
    assert migration.transactional is True
    assert migration.checksum == _PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM
    assert len(migration.checksum or "") == 64


def test_pg7_migration_checksums_remain_unchanged():
    by_version = {item.version: item for item in POSTGRESQL_MIGRATIONS}
    assert by_version["0003"].checksum == _PG7_SECURITY_FUNCTIONS_CHECKSUM == (
        "eee28c0ffc920e7acef49e5483c2a3b27f1ca5eb30a07dcee4cb101d8e1f268b"
    )
    assert by_version["0004"].checksum == _PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM == (
        "5b83b4da2be87ca29a7b3bb93cfb41f381f27e57f7d675e6120c49da8c34d5f2"
    )
    assert _postgresql_migration_checksum(by_version["0005"]) == _PG9_ADMIN_ACCOUNT_OPERATIONS_CHECKSUM


def test_migration_has_fixed_search_path_role_guard_and_limited_function_grants():
    sql = PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert sql.count("SECURITY DEFINER") == 5
    assert sql.count("SET search_path = pg_catalog, xaciona") == 5
    assert "SET row_security = off" in sql
    assert "FOR SHARE;" in sql
    assert "session_user <> 'xaciona_app'" in sql
    assert "PERFORM xaciona.pg9_require_admin_actor(p_actor_user_id)" in sql
    assert "GRANT INSERT ON TABLE xaciona.users" not in sql
    assert "GRANT UPDATE ON TABLE xaciona.users" not in sql
    assert "GRANT DELETE ON TABLE xaciona.users" not in sql
    assert "USAGE ON SEQUENCE" not in sql
    assert "REVOKE ALL ON FUNCTION xaciona.pg9_require_admin_actor(BIGINT) FROM PUBLIC" in sql
    assert "REVOKE ALL ON FUNCTION xaciona.pg9_require_admin_actor(BIGINT) FROM xaciona_app" in sql


def test_member_creation_is_forced_to_create_a_non_admin_active_member():
    sql = PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    body = sql.split("CREATE OR REPLACE FUNCTION xaciona.pg9_create_member_for_admin", 1)[1]
    body = body.split("$pg9$;", 1)[0]
    assert "p_is_admin" not in body
    assert "p_avatar_mime" in body and "p_avatar_blob" in body
    assert "p_password_hash NOT LIKE '$argon2id$%'" in body
    assert "VALUES (\n        p_username, btrim(p_display_name), p_password_hash, 0, 1" in body


def test_account_update_protects_totp_enrollment_and_last_active_admin():
    sql = PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "p_is_admin = 1 AND NOT (v_target.totp_enabled = 1 AND v_target.totp_secret_enc IS NOT NULL)" in sql
    assert "IF v_active_admin_count <= 1 THEN" in sql
    assert "self_demotion_or_deactivation_forbidden" in sql
    assert "last_active_admin" in sql


def test_reset_and_delete_functions_restrict_actor_and_target():
    sql = PG9_ADMIN_ACCOUNT_OPERATIONS_SQL
    assert "p_target_user_id = p_actor_user_id" in sql
    assert "pg9_admin_reset_account_password" in sql
    assert "pg9_admin_delete_account" in sql
    assert "DELETE FROM xaciona.users WHERE id = p_target_user_id" in sql
    assert sql.count("p_password_hash NOT LIKE '$argon2id$%'") == 2


def test_migration_cli_refuses_nonlocal_or_nonstaging_targets():
    assert TARGET_DATABASE_RE.fullmatch("xaciona_pg42_test")
    assert not TARGET_DATABASE_RE.fullmatch("xaciona")
    assert not TARGET_DATABASE_RE.fullmatch("xaciona_production")
    assert ALLOWED_HOSTS == frozenset({"127.0.0.1", "localhost"})
    assert EXPECTED_CURRENT == "0004"
    assert EXPECTED_PENDING == ("0005",)


def test_admin_routes_use_scoped_postgresql_functions_and_keep_sqlite_paths():
    root = Path(__file__).resolve().parents[2]
    admin_accounts = (root / "app/routes/admin_accounts.py").read_text(encoding="utf-8")
    admin_join = (root / "app/routes/admin_join_requests.py").read_text(encoding="utf-8")
    chat_services = (root / "app/chat_services.py").read_text(encoding="utf-8")
    assert "pg9_admin_update_account" in admin_accounts
    assert "pg9_admin_reset_account_password" in admin_accounts
    assert "pg9_admin_delete_account" in admin_accounts
    assert "pg9_create_member_for_admin" in admin_join
    assert "pg9_create_member_for_admin" in chat_services
    pg_join_branch = admin_join.split(
        'if core.get_database_backend().name == "postgresql":', 1
    )[1].split("                else:", 1)[0]
    sqlite_join_branch = admin_join.split("                else:", 1)[1]
    assert "SELECT xaciona.pg9_create_member_for_admin" in pg_join_branch
    assert 'int(admin["id"])' in pg_join_branch
    assert 'row["password_hash"]' in pg_join_branch
    assert "INSERT INTO users" not in pg_join_branch
    assert "INSERT INTO users" in sqlite_join_branch
    assert 'actor_user_id=int(admin["id"])' in admin_accounts
    assert 'if core.get_database_backend().name == "postgresql":' in admin_accounts
    assert 'else:\n            # SQLite keeps its existing direct-SQL cleanup behavior.' in admin_accounts
