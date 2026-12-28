"""PG-9.2 forward-only account deletion cleanup for PostgreSQL."""

PG92_SCOPED_ACCOUNT_DELETION_SQL = r"""
CREATE OR REPLACE FUNCTION xaciona.pg9_admin_delete_account(
    p_actor_user_id BIGINT,
    p_target_user_id BIGINT
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg92$
DECLARE
    v_target xaciona.users%ROWTYPE;
    v_active_admin_count BIGINT;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(1480667981, 1330538835);
    PERFORM xaciona.pg9_require_admin_actor(p_actor_user_id);

    IF p_target_user_id IS NULL OR p_target_user_id < 1 OR p_target_user_id = p_actor_user_id THEN
        RAISE EXCEPTION 'PG-9 administrator account deletion arguments failed validation' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_target
      FROM xaciona.users
     WHERE id = p_target_user_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'not_found';
    END IF;

    IF v_target.is_admin = 1 AND v_target.is_active = 1 THEN
        SELECT count(*) INTO v_active_admin_count
          FROM xaciona.users
         WHERE is_admin = 1 AND is_active = 1;
        IF v_active_admin_count <= 1 THEN
            RETURN 'last_active_admin';
        END IF;
    END IF;

    -- Registration residue is part of account deletion and must be removed
    -- within the same privileged transaction as the account itself.
    DELETE FROM xaciona.join_requests AS jr
     WHERE lower(jr.username) = lower(v_target.username);

    DELETE FROM xaciona.users WHERE id = p_target_user_id;
    RETURN CASE WHEN FOUND THEN 'deleted' ELSE 'not_found' END;
END;
$pg92$;

REVOKE ALL ON FUNCTION xaciona.pg9_admin_delete_account(BIGINT,BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_admin_delete_account(BIGINT,BIGINT) FROM xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_admin_delete_account(BIGINT,BIGINT) TO xaciona_app;
"""