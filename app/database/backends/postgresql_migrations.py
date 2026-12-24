"""Versioned, forward-only PostgreSQL migrations for XACIONA.

PG-3.4 starts from the PG-3.3 schema that has already been deployed. Migration
0001 records that verified schema as the baseline; it does not recreate tables
or import application rows. Future schema changes must be appended as new
PostgreSQLMigration entries and must never edit an applied migration.

The runner is deliberately migrator-only. It verifies session_user is
xaciona_migrator and uses SET LOCAL ROLE xaciona_owner inside the transaction.
The normal xaciona_app role must never run DDL or write the migration ledger.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from ..config import load_database_settings
from ..contracts import DatabaseConnection, DatabaseMigrationStatus
from ..errors import DatabaseInitializationError, DatabaseMigrationError
from .postgresql_schema import SCHEMA_SQL

MIGRATION_TABLE = "xaciona_schema_migrations"
MIGRATOR_ROLE = "xaciona_migrator"
OWNER_ROLE = "xaciona_owner"
_REQUIRED_LEDGER_COLUMNS = frozenset({
    "version", "name", "checksum", "applied_at", "execution_time_ms",
})
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,63}$")
_LOCK_KEY_1 = 1480667977  # ASCII-like stable namespace: XACI
_LOCK_KEY_2 = 1330538832  # ASCII-like stable namespace: ONAP


@dataclass(frozen=True, slots=True)
class PostgreSQLMigration:
    version: str
    name: str
    apply: Callable[[DatabaseConnection, Any], None]
    checksum: str | None = None
    transactional: bool = True


@dataclass(frozen=True, slots=True)
class PostgreSQLMigrationRecord:
    version: str
    name: str
    checksum: str
    applied_at: str
    execution_time_ms: int


@dataclass(frozen=True, slots=True)
class PostgreSQLMigrationStatus:
    applied: tuple[PostgreSQLMigrationRecord, ...]
    pending: tuple[PostgreSQLMigration, ...]
    current_version: str | None

    @property
    def is_up_to_date(self) -> bool:
        return not self.pending


def _verify_pg33_baseline(connection: DatabaseConnection, backend: Any) -> None:
    """Record PG-3.3 only after its full table/column/index inventory validates."""
    validation = backend.validate_application_schema(connection)
    if not validation.is_valid:
        details: list[str] = []
        if validation.missing_tables:
            details.append("missing tables: " + ", ".join(validation.missing_tables))
        if validation.missing_columns:
            details.append(
                "missing columns: "
                + ", ".join(f"{table}.{column}" for table, column in validation.missing_columns)
            )
        if validation.missing_indexes:
            details.append("missing indexes: " + ", ".join(validation.missing_indexes))
        raise DatabaseMigrationError(
            "PG-3.3 schema validation failed; refusing to record the baseline. " + "; ".join(details)
        )


_PG33_BASELINE_CHECKSUM = hashlib.sha256(SCHEMA_SQL.encode("utf-8")).hexdigest()


def _apply_pg6_file_poll_workload_indexes(connection: DatabaseConnection, backend: Any) -> None:
    """Add selective indexes for high-volume file lookups and upload lifecycle queries.

    This is an additive forward-only migration. Existing PG-3.3 baseline DDL and
    its checksum remain immutable. PG-6 runs it transactionally on the isolated
    staging database before importing file metadata and blob references.
    """
    statements = (
        "CREATE INDEX IF NOT EXISTS idx_files_group_id ON xaciona.files (group_id)",
        "CREATE INDEX IF NOT EXISTS idx_files_uploader_id ON xaciona.files (uploader_id)",
        "CREATE INDEX IF NOT EXISTS idx_uploads_user_created ON xaciona.uploads (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_uploads_created ON xaciona.uploads (created_at)",
        "CREATE INDEX IF NOT EXISTS idx_poll_votes_poll_user ON xaciona.poll_votes (poll_id, user_id)",
    )
    for statement in statements:
        connection.execute(statement)


PG6_REQUIRED_INDEXES = (
    "idx_files_group_id",
    "idx_files_uploader_id",
    "idx_uploads_user_created",
    "idx_uploads_created",
    "idx_poll_votes_poll_user",
)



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


def _apply_pg7_security_hardening(connection: DatabaseConnection, backend: Any) -> None:
    """Install controlled audit/setting functions and least-privilege runtime grants."""
    connection.execute_script(PG7_SECURITY_FUNCTIONS_SQL)

_PG7_SECURITY_FUNCTIONS_CHECKSUM = hashlib.sha256(PG7_SECURITY_FUNCTIONS_SQL.encode("utf-8")).hexdigest()


# PG-7.7 demonstrated that the earlier PG-4 provisioning grants were only
# sufficient for read-only account preflight. Real application authentication
# also needs to read users, create/consume login challenges, and create/touch/
# expire sessions. Keep this as a new forward-only migration: 0003 is already
# deployed and its checksum must remain immutable.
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

_PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM = hashlib.sha256(
    PG7_AUTH_RUNTIME_PRIVILEGES_SQL.encode("utf-8")
).hexdigest()


def _apply_pg7_auth_runtime_privileges(connection: DatabaseConnection, backend: Any) -> None:
    """Grant only the account/session privileges required by PG-7.7 runtime."""
    connection.execute_script(PG7_AUTH_RUNTIME_PRIVILEGES_SQL)


POSTGRESQL_MIGRATIONS: tuple[PostgreSQLMigration, ...] = (
    PostgreSQLMigration(
        version="0001",
        name="postgresql_pg33_application_schema_baseline",
        apply=_verify_pg33_baseline,
        checksum=_PG33_BASELINE_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0002",
        name="pg6_file_poll_workload_indexes",
        apply=_apply_pg6_file_poll_workload_indexes,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0003",
        name="pg7_security_audit_runtime_hardening",
        apply=_apply_pg7_security_hardening,
        checksum=_PG7_SECURITY_FUNCTIONS_CHECKSUM,
        transactional=True,
    ),
    PostgreSQLMigration(
        version="0004",
        name="pg7_authentication_runtime_privileges",
        apply=_apply_pg7_auth_runtime_privileges,
        checksum=_PG7_AUTH_RUNTIME_PRIVILEGES_CHECKSUM,
        transactional=True,
    ),
)


def _postgresql_migration_checksum(migration: PostgreSQLMigration) -> str:
    if migration.checksum:
        return migration.checksum
    try:
        source = inspect.getsource(migration.apply)
    except (OSError, TypeError):
        source = (
            f"{getattr(migration.apply, '__module__', '')}:"
            f"{getattr(migration.apply, '__qualname__', type(migration.apply).__name__)}"
        )
    material = f"{migration.version}\0{migration.name}\0{source}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _validate_registry(migrations: Sequence[PostgreSQLMigration]) -> None:
    versions = [migration.version for migration in migrations]
    if len(versions) != len(set(versions)):
        raise DatabaseMigrationError("PostgreSQL migration registry contains duplicate versions.")
    if versions != sorted(versions):
        raise DatabaseMigrationError("PostgreSQL migrations must be registered in ascending version order.")
    for migration in migrations:
        if not _VERSION_RE.fullmatch(migration.version):
            raise DatabaseMigrationError(f"Invalid PostgreSQL migration version {migration.version!r}.")
        if not migration.name.strip() or not callable(migration.apply):
            raise DatabaseMigrationError(
                f"PostgreSQL migration {migration.version!r} needs a name and callable apply function."
            )
        if not migration.transactional:
            raise DatabaseMigrationError(
                f"PostgreSQL migration {migration.version!r} is marked non-transactional, "
                "but this runner currently supports transactional migrations only."
            )


def _require_migrator_role(connection: DatabaseConnection) -> None:
    """Require the dedicated login and switch to owner for this transaction."""
    identity = connection.execute("SELECT session_user, current_user").fetchone()
    if identity is None:
        raise DatabaseMigrationError("Could not determine the PostgreSQL migration session identity.")
    session_user = str(identity[0])
    current_user = str(identity[1])
    if session_user != MIGRATOR_ROLE or current_user not in {MIGRATOR_ROLE, OWNER_ROLE}:
        raise DatabaseMigrationError(
            "PostgreSQL schema migrations must connect as xaciona_migrator; "
            "the normal xaciona_app role is not allowed to run migrations."
        )
    if current_user != OWNER_ROLE:
        connection.execute("SET LOCAL ROLE xaciona_owner")
    effective = connection.execute("SELECT session_user, current_user").fetchone()
    if effective is None or str(effective[0]) != MIGRATOR_ROLE or str(effective[1]) != OWNER_ROLE:
        raise DatabaseMigrationError("Could not assume xaciona_owner for the migration transaction.")


def _validate_ledger(backend: Any, connection: DatabaseConnection) -> None:
    columns = backend.table_columns(connection, MIGRATION_TABLE)
    if not columns:
        raise DatabaseMigrationError(
            "The PG-3.3 migration ledger is missing. Apply and validate the PG-3.3 schema before PG-3.4."
        )
    missing = sorted(_REQUIRED_LEDGER_COLUMNS - columns)
    if missing:
        raise DatabaseMigrationError(
            "The PostgreSQL migration ledger has an incompatible shape; missing columns: "
            + ", ".join(missing)
        )


def _read_records(connection: DatabaseConnection) -> tuple[PostgreSQLMigrationRecord, ...]:
    rows = connection.execute(
        "SELECT version, name, checksum, applied_at, execution_time_ms "
        + "FROM " + MIGRATION_TABLE + " ORDER BY version"
    ).fetchall()
    return tuple(
        PostgreSQLMigrationRecord(
            version=str(row["version"]),
            name=str(row["name"]),
            checksum=str(row["checksum"]),
            applied_at=str(row["applied_at"]),
            execution_time_ms=int(row["execution_time_ms"]),
        )
        for row in rows
    )


def postgresql_migration_status(
    connection: DatabaseConnection,
    backend: Any,
    migrations: Sequence[PostgreSQLMigration] = POSTGRESQL_MIGRATIONS,
) -> PostgreSQLMigrationStatus:
    """Read migration history; this method never creates or changes schema."""
    registry = tuple(migrations)
    _validate_registry(registry)
    # xaciona_migrator is NOINHERIT and receives managed-schema privileges
    # only through SET ROLE xaciona_owner. Establish that transaction-local
    # role before checking current_schema(); otherwise PostgreSQL may skip the
    # xaciona schema in search_path and resolve current_schema() to public.
    _require_migrator_role(connection)
    backend.prepare_database(connection)
    _validate_ledger(backend, connection)
    records = _read_records(connection)
    applied_by_version = {record.version: record for record in records}
    known_by_version = {migration.version: migration for migration in registry}
    unknown = sorted(set(applied_by_version) - set(known_by_version))
    if unknown:
        raise DatabaseMigrationError(
            "The database contains PostgreSQL migrations unknown to this XACIONA build: "
            + ", ".join(unknown)
            + ". Upgrade the application or restore a compatible backup."
        )

    pending: list[PostgreSQLMigration] = []
    for migration in registry:
        record = applied_by_version.get(migration.version)
        if record is None:
            pending.append(migration)
            continue
        expected = _postgresql_migration_checksum(migration)
        if record.name != migration.name or record.checksum != expected:
            raise DatabaseMigrationError(
                f"Applied PostgreSQL migration {migration.version} ({migration.name}) does not match "
                "the migration code/schema checksum in this build. Never edit an applied migration; "
                "add a new version instead."
            )

    ordered = tuple(sorted(records, key=lambda record: record.version))
    return PostgreSQLMigrationStatus(
        applied=ordered,
        pending=tuple(pending),
        current_version=ordered[-1].version if ordered else None,
    )


def _record_postgresql_migration(
    connection: DatabaseConnection,
    migration: PostgreSQLMigration,
    execution_time_ms: int,
) -> None:
    connection.execute(
        "INSERT INTO " + MIGRATION_TABLE + " (version, name, checksum, execution_time_ms) "
        + "VALUES (?, ?, ?, ?)",
        (
            migration.version,
            migration.name,
            _postgresql_migration_checksum(migration),
            max(0, int(execution_time_ms)),
        ),
    )


def initialize_postgresql_schema_and_migrations(
    connection: DatabaseConnection,
    backend: Any,
    migrations: Sequence[PostgreSQLMigration] = POSTGRESQL_MIGRATIONS,
) -> PostgreSQLMigrationStatus:
    """Apply pending PostgreSQL migrations once, atomically and under a DB lock.

    The caller owns the surrounding connection transaction. PostgreSQL
    transaction-level advisory locking serializes concurrent migration runners.
    The PG-3.3 baseline is a validation-and-ledger operation, not a second DDL
    deployment, so existing application rows are never touched.
    """
    registry = tuple(migrations)
    _validate_registry(registry)
    # The migrator role is NOINHERIT. Its access to schema xaciona is granted
    # through its permitted SET ROLE relationship to xaciona_owner. Switch
    # roles first so current_schema() resolves to xaciona during validation.
    _require_migrator_role(connection)
    backend.prepare_database(connection)
    _validate_ledger(backend, connection)
    connection.execute("SELECT pg_advisory_xact_lock(?, ?)", (_LOCK_KEY_1, _LOCK_KEY_2))

    status = postgresql_migration_status_after_role_set(connection, backend, registry)
    pending_versions = {migration.version for migration in status.pending}

    for migration in registry:
        if migration.version not in pending_versions:
            continue
        started = time.perf_counter()
        savepoint = "xaciona_pg_mig_" + hashlib.sha256(
            migration.version.encode("utf-8")
        ).hexdigest()[:12]
        connection.execute("SAVEPOINT " + savepoint)
        try:
            migration.apply(connection, backend)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            _record_postgresql_migration(connection, migration, elapsed_ms)
            connection.execute("RELEASE SAVEPOINT " + savepoint)
        except BaseException:
            try:
                connection.execute("ROLLBACK TO SAVEPOINT " + savepoint)
                connection.execute("RELEASE SAVEPOINT " + savepoint)
            except Exception:
                pass
            raise

    return postgresql_migration_status_after_role_set(connection, backend, registry)


def postgresql_migration_status_after_role_set(
    connection: DatabaseConnection,
    backend: Any,
    migrations: Sequence[PostgreSQLMigration],
) -> PostgreSQLMigrationStatus:
    """Internal status check after SET LOCAL ROLE has already succeeded."""
    _validate_ledger(backend, connection)
    registry = tuple(migrations)
    _validate_registry(registry)
    records = _read_records(connection)
    applied_by_version = {record.version: record for record in records}
    known_by_version = {migration.version: migration for migration in registry}
    unknown = sorted(set(applied_by_version) - set(known_by_version))
    if unknown:
        raise DatabaseMigrationError(
            "The database contains PostgreSQL migrations unknown to this XACIONA build: "
            + ", ".join(unknown)
        )
    pending: list[PostgreSQLMigration] = []
    for migration in registry:
        record = applied_by_version.get(migration.version)
        if record is None:
            pending.append(migration)
        elif record.name != migration.name or record.checksum != _postgresql_migration_checksum(migration):
            raise DatabaseMigrationError(
                f"Applied PostgreSQL migration {migration.version} ({migration.name}) checksum mismatch."
            )
    ordered = tuple(sorted(records, key=lambda record: record.version))
    return PostgreSQLMigrationStatus(ordered, tuple(pending), ordered[-1].version if ordered else None)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI used by the Windows DPAPI wrapper; prints sanitized JSON only."""
    parser = argparse.ArgumentParser(description="Apply XACIONA PostgreSQL versioned migrations")
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable result")
    args = parser.parse_args(argv)
    try:
        settings = load_database_settings()
        if settings.backend != "postgresql":
            raise DatabaseInitializationError("Set XACIONA_DB_BACKEND=postgresql for the migration runner.")
        if settings.postgres_user != MIGRATOR_ROLE:
            raise DatabaseInitializationError("The migration runner must connect as xaciona_migrator.")
        from .postgresql import PostgreSQLBackend

        backend = PostgreSQLBackend(settings)
        with backend.transaction() as connection:
            status = initialize_postgresql_schema_and_migrations(connection, backend)
        result = {
            "Status": "UpToDate" if status.is_up_to_date else "Pending",
            "Database": settings.postgres_database,
            "Schema": "xaciona",
            "CurrentVersion": status.current_version,
            "AppliedVersions": [record.version for record in status.applied],
            "PendingVersions": [migration.version for migration in status.pending],
            "SchemaBaselineChecksum": _PG33_BASELINE_CHECKSUM,
            "ApplicationRowsImported": False,
            "SQLiteChanged": False,
        }
        print(json.dumps(result, indent=2))
        return 0 if status.is_up_to_date else 2
    except Exception as exc:
        print(json.dumps({"Status": "Failed", "ErrorType": type(exc).__name__, "Error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - exercised by the installed CLI
    raise SystemExit(main())


__all__ = [
    "PostgreSQLMigration",
    "PostgreSQLMigrationRecord",
    "PostgreSQLMigrationStatus",
    "POSTGRESQL_MIGRATIONS",
    "PG6_REQUIRED_INDEXES",
    "postgresql_migration_status",
    "initialize_postgresql_schema_and_migrations",
]
