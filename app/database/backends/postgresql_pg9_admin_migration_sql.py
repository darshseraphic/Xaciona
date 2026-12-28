"""Forward-only PG-9.1 remediation for narrowly scoped administrator account operations.

The application role receives EXECUTE on four SECURITY DEFINER functions, not
broad INSERT/UPDATE/DELETE privileges on xaciona.users.  The existing PG-7
migration SQL is immutable and is not modified here.
"""

PG9_ADMIN_ACCOUNT_OPERATIONS_SQL = r"""
CREATE OR REPLACE FUNCTION xaciona.pg9_require_admin_actor(p_actor_user_id BIGINT)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg9$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-9 administrator operations are restricted to xaciona_app'
            USING ERRCODE = '42501';
    END IF;
    IF p_actor_user_id IS NULL OR p_actor_user_id < 1 THEN
        RAISE EXCEPTION 'PG-9 administrator actor is invalid' USING ERRCODE = '42501';
    END IF;
    PERFORM 1
      FROM xaciona.users AS actor
     WHERE actor.id = p_actor_user_id
       AND actor.is_admin = 1
       AND actor.is_active = 1
       AND actor.totp_enabled = 1
       AND actor.totp_secret_enc IS NOT NULL
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PG-9 operation requires an active, TOTP-enrolled administrator'
            USING ERRCODE = '42501';
    END IF;
END;
$pg9$;

CREATE OR REPLACE FUNCTION xaciona.pg9_create_member_for_admin(
    p_actor_user_id BIGINT,
    p_username TEXT,
    p_display_name TEXT,
    p_password_hash TEXT,
    p_created_at BIGINT,
    p_bio TEXT,
    p_avatar_mime TEXT,
    p_avatar_blob BYTEA
)
RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg9$
DECLARE
    v_id BIGINT;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(1480667981, 1330538835);
    PERFORM xaciona.pg9_require_admin_actor(p_actor_user_id);

    IF p_username IS NULL OR p_username !~ '^[A-Za-z0-9._-]{3,32}$'
       OR p_display_name IS NULL OR length(btrim(p_display_name)) NOT BETWEEN 1 AND 60
       OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%'
       OR length(p_password_hash) NOT BETWEEN 1 AND 1024
       OR p_created_at IS NULL OR p_created_at < 0
       OR COALESCE(length(p_bio), 0) > 30
       OR ((p_avatar_mime IS NULL) <> (p_avatar_blob IS NULL))
       OR (p_avatar_mime IS NOT NULL AND p_avatar_mime NOT IN
           ('image/png', 'image/jpeg', 'image/gif', 'image/webp'))
       OR (p_avatar_blob IS NOT NULL AND octet_length(p_avatar_blob) > 31457280) THEN
        RAISE EXCEPTION 'PG-9 member creation arguments failed validation' USING ERRCODE = '22023';
    END IF;

    INSERT INTO xaciona.users (
        username, display_name, password_hash, is_admin, is_active, created_at,
        bio, avatar_mime, avatar_blob
    ) VALUES (
        p_username, btrim(p_display_name), p_password_hash, 0, 1, p_created_at,
        COALESCE(p_bio, ''), p_avatar_mime, p_avatar_blob
    ) RETURNING id INTO v_id;
    RETURN v_id;
END;
$pg9$;

CREATE OR REPLACE FUNCTION xaciona.pg9_admin_update_account(
    p_actor_user_id BIGINT,
    p_target_user_id BIGINT,
    p_display_name TEXT,
    p_is_admin INTEGER,
    p_is_active INTEGER
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg9$
DECLARE
    v_target xaciona.users%ROWTYPE;
    v_active_admin_count BIGINT;
    v_next_is_admin BIGINT;
    v_next_is_active BIGINT;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(1480667981, 1330538835);
    PERFORM xaciona.pg9_require_admin_actor(p_actor_user_id);

    IF p_target_user_id IS NULL OR p_target_user_id < 1
       OR (p_is_admin IS NOT NULL AND p_is_admin NOT IN (0, 1))
       OR (p_is_active IS NOT NULL AND p_is_active NOT IN (0, 1))
       OR (p_display_name IS NOT NULL AND length(btrim(p_display_name)) NOT BETWEEN 1 AND 60) THEN
        RAISE EXCEPTION 'PG-9 administrator account update arguments failed validation' USING ERRCODE = '22023';
    END IF;
    IF p_target_user_id = p_actor_user_id THEN
        IF p_is_admin = 0 OR p_is_active = 0 THEN
            RETURN 'self_demotion_or_deactivation_forbidden';
        END IF;
    END IF;

    SELECT * INTO v_target
      FROM xaciona.users
     WHERE id = p_target_user_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'not_found';
    END IF;

    IF p_is_admin = 1 AND NOT (v_target.totp_enabled = 1 AND v_target.totp_secret_enc IS NOT NULL) THEN
        RETURN 'target_totp_required';
    END IF;

    v_next_is_admin := COALESCE(p_is_admin::BIGINT, v_target.is_admin);
    v_next_is_active := COALESCE(p_is_active::BIGINT, v_target.is_active);
    IF v_target.is_admin = 1 AND v_target.is_active = 1
       AND NOT (v_next_is_admin = 1 AND v_next_is_active = 1) THEN
        SELECT count(*) INTO v_active_admin_count
          FROM xaciona.users
         WHERE is_admin = 1 AND is_active = 1;
        IF v_active_admin_count <= 1 THEN
            RETURN 'last_active_admin';
        END IF;
    END IF;

    UPDATE xaciona.users
       SET display_name = COALESCE(btrim(p_display_name), display_name),
           is_admin = v_next_is_admin,
           is_active = v_next_is_active,
           deactivated_until = CASE WHEN p_is_active IS NOT NULL THEN NULL ELSE deactivated_until END
     WHERE id = p_target_user_id;
    RETURN 'updated';
END;
$pg9$;

CREATE OR REPLACE FUNCTION xaciona.pg9_admin_reset_account_password(
    p_actor_user_id BIGINT,
    p_target_user_id BIGINT,
    p_password_hash TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg9$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(1480667981, 1330538835);
    PERFORM xaciona.pg9_require_admin_actor(p_actor_user_id);
    IF p_target_user_id IS NULL OR p_target_user_id < 1 OR p_target_user_id = p_actor_user_id
       OR p_password_hash IS NULL OR p_password_hash NOT LIKE '$argon2id$%'
       OR length(p_password_hash) NOT BETWEEN 1 AND 1024 THEN
        RAISE EXCEPTION 'PG-9 administrator password reset arguments failed validation' USING ERRCODE = '22023';
    END IF;
    UPDATE xaciona.users SET password_hash = p_password_hash WHERE id = p_target_user_id;
    RETURN FOUND;
END;
$pg9$;

CREATE OR REPLACE FUNCTION xaciona.pg9_admin_delete_account(
    p_actor_user_id BIGINT,
    p_target_user_id BIGINT
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, xaciona
SET row_security = off
AS $pg9$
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

    DELETE FROM xaciona.users WHERE id = p_target_user_id;
    RETURN CASE WHEN FOUND THEN 'deleted' ELSE 'not_found' END;
END;
$pg9$;

-- Do not expose the internal actor validator.  Application code retains the
-- password/TOTP step-up checks; these functions provide a narrow SQL boundary.
REVOKE ALL ON FUNCTION xaciona.pg9_require_admin_actor(BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_require_admin_actor(BIGINT) FROM xaciona_app;

REVOKE ALL ON FUNCTION xaciona.pg9_create_member_for_admin(BIGINT,TEXT,TEXT,TEXT,BIGINT,TEXT,TEXT,BYTEA) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_admin_update_account(BIGINT,BIGINT,TEXT,INTEGER,INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_admin_reset_account_password(BIGINT,BIGINT,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg9_admin_delete_account(BIGINT,BIGINT) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION xaciona.pg9_create_member_for_admin(BIGINT,TEXT,TEXT,TEXT,BIGINT,TEXT,TEXT,BYTEA) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_admin_update_account(BIGINT,BIGINT,TEXT,INTEGER,INTEGER) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_admin_reset_account_password(BIGINT,BIGINT,TEXT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg9_admin_delete_account(BIGINT,BIGINT) TO xaciona_app;
"""
