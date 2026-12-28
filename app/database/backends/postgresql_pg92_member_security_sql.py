"""PG-9.2 forward-only scoped member-security operations."""

PG92_MEMBER_SECURITY_SQL = r"""
CREATE OR REPLACE FUNCTION xaciona.pg9_member_change_password(
    p_user_id BIGINT,
    p_password_hash TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg92$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 member operations are restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;
    IF p_user_id IS NULL OR p_user_id < 1
       OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%'
       OR length(p_password_hash) NOT BETWEEN 1 AND 1024 THEN
        RAISE EXCEPTION 'PG-9 password-change arguments failed validation' USING ERRCODE = '22023';
    END IF;

    UPDATE xaciona.users
       SET password_hash = p_password_hash
     WHERE id = p_user_id
       AND is_active = 1
       AND totp_enabled = 1
       AND totp_secret_enc IS NOT NULL;
    RETURN FOUND;
END;
$pg92$;

CREATE OR REPLACE FUNCTION xaciona.pg9_member_begin_totp_enrollment(
    p_user_id BIGINT,
    p_pending_secret_enc BYTEA,
    p_expected_password_hash TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg92$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 member operations are restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;
    IF p_user_id IS NULL OR p_user_id < 1
       OR p_pending_secret_enc IS NULL OR octet_length(p_pending_secret_enc) NOT BETWEEN 1 AND 4096
       OR p_expected_password_hash IS NULL OR p_expected_password_hash NOT LIKE '$argon2id$%'
       OR length(p_expected_password_hash) NOT BETWEEN 1 AND 1024 THEN
        RAISE EXCEPTION 'PG-9 TOTP enrollment arguments failed validation' USING ERRCODE = '22023';
    END IF;

    UPDATE xaciona.users
       SET totp_enabled = 0,
           totp_secret_enc = NULL,
           totp_last_counter = -1,
           totp_pending_secret_enc = p_pending_secret_enc
     WHERE id = p_user_id
       AND is_active = 1
       AND password_hash = p_expected_password_hash
       AND NOT (totp_enabled = 1 AND totp_secret_enc IS NOT NULL);
    RETURN FOUND;
END;
$pg92$;

CREATE OR REPLACE FUNCTION xaciona.pg9_member_complete_totp_enrollment(
    p_user_id BIGINT,
    p_expected_pending_secret_enc BYTEA,
    p_last_counter BIGINT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg92$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 member operations are restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;
    IF p_user_id IS NULL OR p_user_id < 1
       OR p_expected_pending_secret_enc IS NULL
       OR octet_length(p_expected_pending_secret_enc) NOT BETWEEN 1 AND 4096
       OR p_last_counter IS NULL OR p_last_counter < 0 THEN
        RAISE EXCEPTION 'PG-9 TOTP activation arguments failed validation' USING ERRCODE = '22023';
    END IF;

    UPDATE xaciona.users
       SET totp_enabled = 1,
           totp_secret_enc = totp_pending_secret_enc,
           totp_pending_secret_enc = NULL,
           totp_last_counter = p_last_counter
     WHERE id = p_user_id
       AND is_active = 1
       AND totp_enabled = 0
       AND totp_pending_secret_enc = p_expected_pending_secret_enc;
    RETURN FOUND;
END;
$pg92$;

CREATE OR REPLACE FUNCTION xaciona.pg9_member_disable_totp(p_user_id BIGINT)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg92$
DECLARE
    v_target xaciona.users%ROWTYPE;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 member operations are restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;
    IF p_user_id IS NULL OR p_user_id < 1 THEN
        RAISE EXCEPTION 'PG-9 TOTP disable arguments failed validation' USING ERRCODE = '22023';
    END IF;

    SELECT * INTO v_target
      FROM xaciona.users
     WHERE id = p_user_id
     FOR UPDATE;
    IF NOT FOUND OR v_target.is_active <> 1 THEN
        RETURN 'not_found';
    END IF;
    IF v_target.is_admin = 1 THEN
        RETURN 'administrator_must_keep_totp';
    END IF;
    IF v_target.totp_enabled <> 1 THEN
        RETURN 'already_disabled';
    END IF;

    UPDATE xaciona.users
       SET totp_enabled = 0,
           totp_secret_enc = NULL,
           totp_pending_secret_enc = NULL,
           totp_last_counter = -1
     WHERE id = p_user_id;
    RETURN CASE WHEN FOUND THEN 'disabled' ELSE 'not_found' END;
END;
$pg92$;

CREATE OR REPLACE FUNCTION xaciona.pg9_member_tombstone_account(
    p_user_id BIGINT,
    p_tombstone_username TEXT,
    p_password_hash TEXT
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
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 member operations are restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;
    IF p_user_id IS NULL OR p_user_id < 1
       OR p_tombstone_username IS NULL
       OR p_tombstone_username !~ '^deleted_[0-9]+_[0-9a-f]{10}$'
       OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%'
       OR length(p_password_hash) NOT BETWEEN 1 AND 1024 THEN
        RAISE EXCEPTION 'PG-9 self-deletion arguments failed validation' USING ERRCODE = '22023';
    END IF;

    PERFORM pg_catalog.pg_advisory_xact_lock(1480667981, 1330538835);
    SELECT * INTO v_target
      FROM xaciona.users
     WHERE id = p_user_id
     FOR UPDATE;
    IF NOT FOUND OR v_target.is_active <> 1 THEN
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

    UPDATE xaciona.users
       SET username = p_tombstone_username,
           display_name = 'Deleted User',
           bio = '',
           avatar_mime = NULL,
           avatar_blob = NULL,
           password_hash = p_password_hash,
           is_admin = 0,
           is_active = 0,
           deactivated_until = NULL,
           totp_enabled = 0,
           totp_secret_enc = NULL,
           totp_pending_secret_enc = NULL,
           totp_last_counter = -1
     WHERE id = p_user_id;
    RETURN CASE WHEN FOUND THEN 'tombstoned' ELSE 'not_found' END;
END;
$pg92$;

REVOKE ALL ON FUNCTION xaciona.pg9_member_change_password(BIGINT,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_member_change_password(BIGINT,TEXT) FROM xaciona_app;
REVOKE ALL ON FUNCTION xaciona.pg9_member_begin_totp_enrollment(BIGINT,BYTEA,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_member_begin_totp_enrollment(BIGINT,BYTEA,TEXT) FROM xaciona_app;
REVOKE ALL ON FUNCTION xaciona.pg9_member_complete_totp_enrollment(BIGINT,BYTEA,BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_member_complete_totp_enrollment(BIGINT,BYTEA,BIGINT) FROM xaciona_app;
REVOKE ALL ON FUNCTION xaciona.pg9_member_disable_totp(BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_member_disable_totp(BIGINT) FROM xaciona_app;
REVOKE ALL ON FUNCTION xaciona.pg9_member_tombstone_account(BIGINT,TEXT,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_member_tombstone_account(BIGINT,TEXT,TEXT) FROM xaciona_app;

GRANT EXECUTE ON FUNCTION xaciona.pg9_member_change_password(BIGINT,TEXT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_member_begin_totp_enrollment(BIGINT,BYTEA,TEXT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_member_complete_totp_enrollment(BIGINT,BYTEA,BIGINT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_member_disable_totp(BIGINT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_member_tombstone_account(BIGINT,TEXT,TEXT) TO xaciona_app;
"""
