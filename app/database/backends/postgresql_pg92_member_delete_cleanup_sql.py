"""PG-9.2 forward-only scoped member self-deletion cleanup for PostgreSQL."""

PG92_MEMBER_DELETE_CLEANUP_SQL = r"""
CREATE OR REPLACE FUNCTION xaciona.pg9_member_delete_account(
    p_user_id BIGINT,
    p_tombstone_username TEXT,
    p_password_hash TEXT
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg92_delete$
DECLARE
    v_outcome TEXT;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 member account deletion is restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;

    -- Keep the established tombstone validation, row lock, advisory lock,
    -- and last-active-administrator protection in the immutable 0007 function.
    -- This wrapper adds the dependent-row cleanup that the application role
    -- is intentionally not allowed to perform directly.
    v_outcome := xaciona.pg9_member_tombstone_account(
        p_user_id, p_tombstone_username, p_password_hash
    );
    IF v_outcome <> 'tombstoned' THEN
        RETURN v_outcome;
    END IF;

    DELETE FROM xaciona.security_verification_grants WHERE user_id = p_user_id;
    DELETE FROM xaciona.totp_recovery_codes WHERE user_id = p_user_id;
    DELETE FROM xaciona.sessions WHERE user_id = p_user_id;
    DELETE FROM xaciona.login_challenges WHERE user_id = p_user_id;
    DELETE FROM xaciona.user_settings WHERE user_id = p_user_id;
    DELETE FROM xaciona.privacy_exceptions
     WHERE user_id = p_user_id OR excluded_user_id = p_user_id;
    DELETE FROM xaciona.blocked_users
     WHERE blocker_id = p_user_id OR blocked_id = p_user_id;
    DELETE FROM xaciona.uploads WHERE user_id = p_user_id;

    RETURN 'tombstoned';
END;
$pg92_delete$;

REVOKE ALL ON FUNCTION xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT) FROM xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT) TO xaciona_app;
"""
