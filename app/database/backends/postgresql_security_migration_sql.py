"""Immutable SQL fragments for the already-applied PG-7 forward migrations.

Do not edit these SQL strings after deployment: their SHA-256 values are
recorded in the PostgreSQL migration ledger. Add new migrations instead.
"""

PG7_SECURITY_FUNCTIONS_SQL = r"""
CREATE OR REPLACE FUNCTION xaciona.pg7_lock_audit_chain_state()
RETURNS TABLE(id BIGINT, last_event_id BIGINT, chain_head TEXT, state_mac TEXT, updated_at BIGINT)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 audit chain state access is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    RETURN QUERY
    SELECT s.id, s.last_event_id, s.chain_head, s.state_mac, s.updated_at
      FROM xaciona.security_audit_chain_state AS s
     WHERE s.id = 1
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'XACIONA audit chain state is not initialized' USING ERRCODE = '55000';
    END IF;
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_append_audit_event(
    p_id BIGINT, p_created_at BIGINT, p_actor_user_id BIGINT, p_target_user_id BIGINT,
    p_event_type TEXT, p_action_scope TEXT, p_result TEXT, p_source_hint TEXT,
    p_metadata_json TEXT, p_severity TEXT, p_correlation_id TEXT, p_session_fingerprint TEXT,
    p_resource_type TEXT, p_resource_id TEXT, p_reason_code TEXT, p_actor_username TEXT,
    p_target_username TEXT, p_actor_id_snapshot BIGINT, p_target_id_snapshot BIGINT,
    p_previous_hash TEXT, p_event_hash TEXT, p_new_state_mac TEXT,
    p_new_state_updated_at BIGINT, p_alert_required BOOLEAN, p_alert_title TEXT,
    p_alert_details_json TEXT
)
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
DECLARE
    v_state xaciona.security_audit_chain_state%ROWTYPE;
    v_max_id BIGINT;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 audit append is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    IF p_result NOT IN ('success','failure','denied','revoked')
       OR p_severity NOT IN ('informational','low','medium','high','critical')
       OR p_event_type IS NULL OR length(p_event_type) > 120
       OR p_action_scope IS NULL OR length(p_action_scope) > 160
       OR p_source_hint IS NULL OR length(p_source_hint) > 80
       OR p_metadata_json IS NULL OR octet_length(p_metadata_json) > 8192
       OR p_previous_hash !~ '^[0-9a-f]{64}$'
       OR p_event_hash !~ '^[0-9a-f]{64}$'
       OR p_new_state_mac !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'PG-7 audit append arguments failed validation' USING ERRCODE = '22023';
    END IF;
    PERFORM p_metadata_json::jsonb;
    SELECT * INTO v_state FROM xaciona.security_audit_chain_state WHERE id=1 FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'XACIONA audit chain state is not initialized' USING ERRCODE = '55000';
    END IF;
    SELECT COALESCE(MAX(id),0) INTO v_max_id FROM xaciona.security_audit_events;
    IF p_id <> GREATEST(v_state.last_event_id + 1, v_max_id + 1)
       OR p_previous_hash <> v_state.chain_head THEN
        RAISE EXCEPTION 'PG-7 audit chain predecessor or event ID changed concurrently' USING ERRCODE = '40001';
    END IF;
    IF p_actor_id_snapshot IS DISTINCT FROM p_actor_user_id
       OR p_target_id_snapshot IS DISTINCT FROM p_target_user_id THEN
        RAISE EXCEPTION 'PG-7 audit actor/target snapshot mismatch' USING ERRCODE = '22023';
    END IF;
    INSERT INTO xaciona.security_audit_events (
        id,created_at,actor_user_id,target_user_id,event_type,action_scope,result,source_hint,
        metadata_json,severity,correlation_id,session_fingerprint,resource_type,resource_id,
        reason_code,actor_username,target_username,actor_id_snapshot,target_id_snapshot,
        previous_hash,event_hash
    ) VALUES (
        p_id,p_created_at,p_actor_user_id,p_target_user_id,p_event_type,p_action_scope,p_result,p_source_hint,
        p_metadata_json,p_severity,p_correlation_id,p_session_fingerprint,p_resource_type,p_resource_id,
        p_reason_code,p_actor_username,p_target_username,p_actor_id_snapshot,p_target_id_snapshot,
        p_previous_hash,p_event_hash
    );
    UPDATE xaciona.security_audit_chain_state
       SET last_event_id=p_id, chain_head=p_event_hash, state_mac=p_new_state_mac,
           updated_at=p_new_state_updated_at
     WHERE id=1;
    IF p_alert_required THEN
        IF p_severity NOT IN ('high','critical') OR p_alert_title IS NULL
           OR length(p_alert_title) NOT BETWEEN 1 AND 180
           OR p_alert_details_json IS NULL OR octet_length(p_alert_details_json) > 2048 THEN
            RAISE EXCEPTION 'PG-7 audit alert arguments failed validation' USING ERRCODE = '22023';
        END IF;
        IF jsonb_typeof(p_alert_details_json::jsonb) <> 'object' THEN
            RAISE EXCEPTION 'PG-7 audit alert details must be a JSON object' USING ERRCODE = '22023';
        END IF;
        INSERT INTO xaciona.security_audit_alerts
            (created_at,severity,title,event_id,status,details_json)
        VALUES (p_created_at,p_severity,p_alert_title,p_id,'open',p_alert_details_json);
    END IF;
    RETURN p_id;
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_next_audit_checkpoint_id()
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 checkpoint allocation is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    RETURN nextval(pg_get_serial_sequence('xaciona.security_audit_checkpoints','id'));
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_archive_audit_prefix(
    p_now BIGINT, p_checkpoint_id BIGINT, p_checkpoint_event_id BIGINT,
    p_chain_head TEXT, p_legacy_digest TEXT, p_previous_checkpoint_hash TEXT,
    p_checkpoint_hash TEXT, p_delete_through_event_id BIGINT
)
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
DECLARE
    v_latest xaciona.security_audit_checkpoints%ROWTYPE;
    v_state xaciona.security_audit_chain_state%ROWTYPE;
    v_cutoff BIGINT;
    v_deleted BIGINT;
    v_event_hash TEXT;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 audit retention is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    IF p_checkpoint_id IS NULL OR p_checkpoint_id < 1
       OR p_checkpoint_event_id < 0 OR p_delete_through_event_id < 0
       OR p_chain_head !~ '^[0-9a-f]{64}$'
       OR p_checkpoint_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'PG-7 audit checkpoint arguments failed validation' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_state FROM xaciona.security_audit_chain_state WHERE id=1 FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Audit chain state is missing' USING ERRCODE = '55000'; END IF;
    SELECT * INTO v_latest FROM xaciona.security_audit_checkpoints ORDER BY id DESC LIMIT 1 FOR UPDATE;
    IF NOT FOUND OR v_latest.checkpoint_hash <> p_previous_checkpoint_hash THEN
        RAISE EXCEPTION 'Audit checkpoint predecessor changed concurrently' USING ERRCODE = '40001';
    END IF;
    IF p_checkpoint_id <= v_latest.id OR p_checkpoint_event_id > v_state.last_event_id THEN
        RAISE EXCEPTION 'Audit checkpoint sequence is invalid' USING ERRCODE = '22023';
    END IF;
    IF p_checkpoint_event_id = p_delete_through_event_id THEN
        SELECT event_hash INTO v_event_hash FROM xaciona.security_audit_events WHERE id=p_checkpoint_event_id;
        IF v_event_hash IS NULL OR v_event_hash <> p_chain_head THEN
            RAISE EXCEPTION 'Retention checkpoint does not match the event hash' USING ERRCODE = '22023';
        END IF;
    ELSIF NOT (v_latest.kind='layer6_migration_baseline'
               AND p_checkpoint_event_id=v_latest.last_event_id
               AND p_chain_head=v_latest.chain_head
               AND p_delete_through_event_id <= v_latest.last_event_id) THEN
        RAISE EXCEPTION 'Only a complete legacy baseline prefix may use a separate checkpoint high-water mark' USING ERRCODE = '22023';
    END IF;
    v_cutoff := p_now - 31536000;
    IF EXISTS (
        SELECT 1 FROM xaciona.security_audit_events
         WHERE id <= p_delete_through_event_id AND created_at >= v_cutoff
    ) THEN
        RAISE EXCEPTION 'Audit retention attempted to delete non-expired rows' USING ERRCODE = '22023';
    END IF;
    INSERT INTO xaciona.security_audit_checkpoints
        (id,created_at,kind,last_event_id,chain_head,legacy_digest,previous_checkpoint_hash,checkpoint_hash)
    VALUES (p_checkpoint_id,p_now,'retention',p_checkpoint_event_id,p_chain_head,p_legacy_digest,
            p_previous_checkpoint_hash,p_checkpoint_hash);
    DELETE FROM xaciona.security_audit_events WHERE id <= p_delete_through_event_id;
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted;
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_record_audit_integrity_alert(
    p_created_at BIGINT, p_title TEXT, p_details_json TEXT
)
RETURNS BIGINT
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
DECLARE v_id BIGINT;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 audit alert creation is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    IF p_title IS NULL OR length(p_title) NOT BETWEEN 1 AND 180
       OR substring(p_title from 1 for length('Audit integrity verification failed:')) <> 'Audit integrity verification failed:'
       OR p_details_json IS NULL OR octet_length(p_details_json) > 2048
       OR jsonb_typeof(p_details_json::jsonb) <> 'object' THEN
        RAISE EXCEPTION 'PG-7 audit alert details failed validation' USING ERRCODE = '22023';
    END IF;
    SELECT id INTO v_id FROM xaciona.security_audit_alerts
     WHERE status='open' AND title=p_title ORDER BY id LIMIT 1;
    IF v_id IS NULL THEN
        INSERT INTO xaciona.security_audit_alerts
            (created_at,severity,title,event_id,status,details_json)
        VALUES (p_created_at,'critical',p_title,NULL,'open',p_details_json)
        RETURNING id INTO v_id;
    END IF;
    RETURN v_id;
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_ack_audit_alert(
    p_alert_id BIGINT, p_acknowledged_at BIGINT, p_actor_user_id BIGINT
)
RETURNS BOOLEAN
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
DECLARE v_count BIGINT;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 audit alert acknowledgement is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    IF p_acknowledged_at IS NULL OR p_acknowledged_at < 0
       OR p_actor_user_id IS NULL
       OR NOT EXISTS (SELECT 1 FROM xaciona.users WHERE id=p_actor_user_id) THEN
        RAISE EXCEPTION 'PG-7 audit acknowledgement actor or timestamp is invalid' USING ERRCODE = '22023';
    END IF;
    UPDATE xaciona.security_audit_alerts
       SET status='acknowledged', acknowledged_at=p_acknowledged_at,
           acknowledged_by_user_id=p_actor_user_id
     WHERE id=p_alert_id AND status='open';
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count = 1;
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_set_rate_limit_cleanup_at(p_value TEXT, p_updated_at BIGINT)
RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 cleanup marker update is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    IF p_value IS NULL OR p_value !~ '^[0-9]{1,12}$' OR p_updated_at IS NULL OR p_updated_at < 0 THEN
        RAISE EXCEPTION 'Invalid rate-limit cleanup marker' USING ERRCODE = '22023';
    END IF;
    INSERT INTO xaciona.server_settings(key,value,updated_at,updated_by_user_id)
    VALUES ('rate_limit_last_cleanup_at',p_value,p_updated_at,NULL)
    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=EXCLUDED.updated_at,updated_by_user_id=NULL;
END;
$pg7$;

CREATE OR REPLACE FUNCTION xaciona.pg7_set_storage_limit_gb(
    p_value TEXT, p_updated_at BIGINT, p_updated_by_user_id BIGINT
)
RETURNS VOID
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, xaciona
AS $pg7$
DECLARE v_value BIGINT;
BEGIN
    IF session_user <> 'xaciona_app' THEN
        RAISE EXCEPTION 'PG-7 storage setting update is restricted to the application role' USING ERRCODE = '42501';
    END IF;
    IF p_value IS NULL OR p_value !~ '^[0-9]{1,7}$' OR p_updated_at IS NULL OR p_updated_at < 0 THEN
        RAISE EXCEPTION 'Invalid storage quota setting' USING ERRCODE = '22023';
    END IF;
    v_value := p_value::BIGINT;
    IF v_value < 1 OR v_value > 1048576 THEN
        RAISE EXCEPTION 'Storage quota is outside allowed bounds' USING ERRCODE = '22023';
    END IF;
    INSERT INTO xaciona.server_settings(key,value,updated_at,updated_by_user_id)
    VALUES ('storage_limit_gb',p_value,p_updated_at,p_updated_by_user_id)
    ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=EXCLUDED.updated_at,
        updated_by_user_id=EXCLUDED.updated_by_user_id;
END;
$pg7$;

-- Table privileges are intentionally asymmetric. Historical audit rows are
-- read-only for xaciona_app; all writes pass through the functions above.
REVOKE ALL PRIVILEGES ON TABLE xaciona.security_audit_events,
    xaciona.security_audit_checkpoints, xaciona.security_audit_chain_state,
    xaciona.security_audit_alerts, xaciona.security_state FROM xaciona_app;
GRANT SELECT ON TABLE xaciona.security_audit_events, xaciona.security_audit_checkpoints,
    xaciona.security_audit_chain_state, xaciona.security_audit_alerts, xaciona.security_state
    TO xaciona_app;

REVOKE ALL PRIVILEGES ON TABLE xaciona.security_events FROM xaciona_app;
GRANT SELECT, INSERT, DELETE ON TABLE xaciona.security_events TO xaciona_app;
GRANT USAGE ON SEQUENCE xaciona.security_events_id_seq TO xaciona_app;

REVOKE ALL PRIVILEGES ON TABLE xaciona.totp_recovery_codes FROM xaciona_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.totp_recovery_codes TO xaciona_app;
GRANT USAGE ON SEQUENCE xaciona.totp_recovery_codes_id_seq TO xaciona_app;

REVOKE ALL PRIVILEGES ON TABLE xaciona.security_verification_grants FROM xaciona_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.security_verification_grants TO xaciona_app;

REVOKE ALL PRIVILEGES ON TABLE xaciona.server_settings FROM xaciona_app;
REVOKE SELECT (key, value, updated_at, updated_by_user_id) ON TABLE xaciona.server_settings FROM xaciona_app;
GRANT SELECT (key, value) ON TABLE xaciona.server_settings TO xaciona_app;

REVOKE ALL PRIVILEGES ON SEQUENCE xaciona.security_audit_events_id_seq,
    xaciona.security_audit_checkpoints_id_seq, xaciona.security_audit_alerts_id_seq
    FROM xaciona_app;

REVOKE ALL ON FUNCTION xaciona.pg7_lock_audit_chain_state() FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_append_audit_event(BIGINT,BIGINT,BIGINT,BIGINT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,BIGINT,BIGINT,TEXT,TEXT,TEXT,BIGINT,BOOLEAN,TEXT,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_next_audit_checkpoint_id() FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_archive_audit_prefix(BIGINT,BIGINT,BIGINT,TEXT,TEXT,TEXT,TEXT,BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_record_audit_integrity_alert(BIGINT,TEXT,TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_ack_audit_alert(BIGINT,BIGINT,BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_set_rate_limit_cleanup_at(TEXT,BIGINT) FROM PUBLIC;
REVOKE ALL ON FUNCTION xaciona.pg7_set_storage_limit_gb(TEXT,BIGINT,BIGINT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION xaciona.pg7_lock_audit_chain_state() TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_append_audit_event(BIGINT,BIGINT,BIGINT,BIGINT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,TEXT,BIGINT,BIGINT,TEXT,TEXT,TEXT,BIGINT,BOOLEAN,TEXT,TEXT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_next_audit_checkpoint_id() TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_archive_audit_prefix(BIGINT,BIGINT,BIGINT,TEXT,TEXT,TEXT,TEXT,BIGINT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_record_audit_integrity_alert(BIGINT,TEXT,TEXT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_ack_audit_alert(BIGINT,BIGINT,BIGINT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_set_rate_limit_cleanup_at(TEXT,BIGINT) TO xaciona_app;
GRANT EXECUTE ON FUNCTION xaciona.pg7_set_storage_limit_gb(TEXT,BIGINT,BIGINT) TO xaciona_app;
"""

PG7_AUTH_RUNTIME_PRIVILEGES_SQL = r"""
-- users: the application must read password hashes and encrypted TOTP fields
-- to authenticate accounts. It must not be able to create/delete users or
-- change identity, credentials, role flags, or encrypted factor material from
-- this PG-7 runtime path. Column UPDATE is limited to account reactivation and
-- the TOTP replay counter.
-- REVOKE ALL on a table also clears any column-level grants for that role.
REVOKE ALL PRIVILEGES ON TABLE xaciona.users FROM xaciona_app;
GRANT SELECT ON TABLE xaciona.users TO xaciona_app;
GRANT UPDATE (is_active, deactivated_until, totp_last_counter)
    ON TABLE xaciona.users TO xaciona_app;

-- Authentication challenges and server sessions are short-lived runtime state.
-- They contain only opaque hashes and lifecycle timestamps; the application
-- needs CRUD for challenge issuance/consumption and session create/touch/expire.
REVOKE ALL PRIVILEGES ON TABLE xaciona.login_challenges FROM xaciona_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.login_challenges TO xaciona_app;

REVOKE ALL PRIVILEGES ON TABLE xaciona.sessions FROM xaciona_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE xaciona.sessions TO xaciona_app;
"""
