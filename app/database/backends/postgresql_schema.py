"""PG-3.3 schema metadata and read-only validation helpers.

The DDL lives in the adjacent postgresql_schema.sql file so it can also be
applied by the dedicated PostgreSQL migration role using psql.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import DatabaseInitializationError

SCHEMA_SQL = Path(__file__).with_name("postgresql_schema.sql").read_text(encoding="utf-8")

# Required table/column shape derived from the delivered SQLite schema, its
# additive baseline upgrades, and the supplied populated officechat.db.
REQUIRED_TABLE_COLUMNS: dict[str, frozenset[str]] = {
    'blocked_users': frozenset(('blocked_id', 'blocker_id', 'created_at')),
    'conversation_user_state': frozenset(('archived_at', 'favorite', 'group_id', 'hidden_at', 'last_read_message_id', 'manual_unread', 'pinned_at', 'updated_at', 'user_id')),
    'file_upload_approval_requests': frozenset(('consumed_at', 'created_at', 'decided_at', 'decided_by_user_id', 'decision_note', 'declared_mime', 'extension', 'group_id', 'id', 'name', 'reason', 'reason_code', 'request_expires_at', 'size', 'status', 'upload_expires_at', 'upload_id', 'user_id')),
    'files': frozenset(('created_at', 'group_id', 'id', 'mime', 'name', 'size', 'uploader_id')),
    'group_member_events': frozenset(('actor_user_id', 'actor_username_snapshot', 'created_at', 'event_type', 'group_id', 'id', 'user_id', 'username_snapshot')),
    'groups': frozenset(('avatar_blob', 'avatar_mime', 'bio', 'created_at', 'created_by', 'disappearing_seconds', 'id', 'kind', 'name')),
    'join_requests': frozenset(('avatar_blob', 'avatar_mime', 'bio', 'created_at', 'data_purged', 'denied_count', 'display_name', 'id', 'password_hash', 'request_token_hash', 'status', 'updated_at', 'username')),
    'login_challenges': frozenset(('attempts', 'created_at', 'expires_at', 'token_hash', 'user_id')),
    'members': frozenset(('group_id', 'role', 'user_id')),
    'message_reactions': frozenset(('created_at', 'emoji', 'message_id', 'user_id')),
    'message_reports': frozenset(('created_at', 'message_id', 'user_id')),
    'message_stars': frozenset(('created_at', 'message_id', 'user_id')),
    'message_user_deletions': frozenset(('deleted_at', 'message_id', 'user_id')),
    'message_user_hidden': frozenset(('hidden_at', 'message_id', 'user_id')),
    'messages': frozenset(('attachment_deleted_at', 'attachment_deleted_by_user_id', 'attachment_deleted_by_username', 'attachment_deletion_source', 'attachment_mime', 'attachment_name', 'body', 'created_at', 'deleted_by_user_id', 'deleted_for_everyone', 'expires_at', 'file_id', 'forwarded_from_id', 'group_id', 'id', 'message_deleted_at', 'message_deleted_by_user_id', 'message_deleted_by_username', 'moderation_label', 'pinned_at', 'pinned_by_id', 'reply_to_id', 'user_id')),
    'poll_options': frozenset(('id', 'label', 'poll_id', 'position')),
    'poll_votes': frozenset(('created_at', 'option_id', 'poll_id', 'user_id')),
    'polls': frozenset(('allow_multiple', 'anonymous_vote', 'created_at', 'id', 'message_id', 'question')),
    'privacy_exceptions': frozenset(('excluded_user_id', 'setting', 'user_id')),
    'rate_limit_buckets': frozenset(('blocked_until', 'consecutive_failures', 'counter', 'key_hash', 'penalty_level', 'scope', 'tokens', 'updated_at', 'window_started_at')),
    'security_audit_alerts': frozenset(('acknowledged_at', 'acknowledged_by_user_id', 'created_at', 'details_json', 'event_id', 'id', 'severity', 'status', 'title')),
    'security_audit_chain_state': frozenset(('chain_head', 'id', 'last_event_id', 'state_mac', 'updated_at')),
    'security_audit_checkpoints': frozenset(('chain_head', 'checkpoint_hash', 'created_at', 'id', 'kind', 'last_event_id', 'legacy_digest', 'previous_checkpoint_hash')),
    'security_audit_events': frozenset(('action_scope', 'actor_id_snapshot', 'actor_user_id', 'actor_username', 'correlation_id', 'created_at', 'event_hash', 'event_type', 'id', 'metadata_json', 'previous_hash', 'reason_code', 'resource_id', 'resource_type', 'result', 'session_fingerprint', 'severity', 'source_hint', 'target_id_snapshot', 'target_user_id', 'target_username')),
    'security_events': frozenset(('actor_user_id', 'created_at', 'event_type', 'id', 'key_fingerprint', 'metadata_json', 'retry_after', 'scope', 'source_hint')),
    'security_state': frozenset(('key', 'updated_at', 'value')),
    'security_verification_grants': frozenset(('action_scope', 'consumed_at', 'expires_at', 'issued_at', 'session_id', 'token_hash', 'user_id')),
    'server_settings': frozenset(('key', 'updated_at', 'updated_by_user_id', 'value')),
    'sessions': frozenset(('created_at', 'csrf_token_hash', 'expires_at', 'ip_address', 'last_seen_at', 'session_id', 'token_hash', 'user_agent', 'user_id')),
    'totp_recovery_codes': frozenset(('code_hash', 'created_at', 'id', 'used_at', 'user_id')),
    'uploads': frozenset(('created_at', 'group_id', 'id', 'name', 'received', 'size', 'user_id')),
    'user_settings': frozenset(('about_visibility', 'activity_visibility', 'avatar_visibility', 'default_disappearing_seconds', 'show_activity', 'user_id')),
    'users': frozenset(('avatar_blob', 'avatar_mime', 'bio', 'created_at', 'deactivated_until', 'display_name', 'id', 'is_active', 'is_admin', 'password_hash', 'totp_enabled', 'totp_last_counter', 'totp_pending_secret_enc', 'totp_secret_enc', 'username', 'username_updated_at')),
    'xaciona_schema_migrations': frozenset(('applied_at', 'checksum', 'execution_time_ms', 'name', 'version')),
}

REQUIRED_INDEXES = frozenset({
    'idx_conversation_state_user_archive',
    'idx_conversation_state_user_pin',
    'idx_file_upload_approvals_status_created',
    'idx_file_upload_approvals_user_created',
    'idx_group_member_events_group_created',
    'idx_join_requests_status',
    'idx_message_user_hidden_user_message',
    'idx_messages_group',
    'idx_poll_options_poll',
    'idx_poll_votes_poll',
    'idx_rate_limit_blocked',
    'idx_rate_limit_updated',
    'idx_security_audit_actor_created',
    'idx_security_audit_alerts_status_created',
    'idx_security_audit_checkpoints_created',
    'idx_security_audit_created',
    'idx_security_audit_severity_created',
    'idx_security_audit_type_created',
    'idx_security_events_created',
    'idx_security_events_scope_created',
    'idx_security_grants_expiry',
    'idx_security_grants_user_session',
    'idx_sessions_expiry',
    'idx_sessions_session_id',
    'idx_sessions_user_expiry',
    'idx_totp_recovery_user_used',
    'uq_join_requests_username_ci',
    'uq_users_username_ci',
})


@dataclass(frozen=True, slots=True)
class PostgreSQLSchemaValidation:
    """Read-only result describing whether the managed schema is complete."""

    missing_tables: tuple[str, ...]
    missing_columns: tuple[tuple[str, str], ...]
    missing_indexes: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return not (self.missing_tables or self.missing_columns or self.missing_indexes)


def validate_postgresql_schema(connection: Any) -> PostgreSQLSchemaValidation:
    """Inspect the current schema without changing any database objects."""
    # Use PostgreSQL's system catalogs instead of information_schema. The
    # runtime xaciona_app role is intentionally denied SELECT on
    # xaciona_schema_migrations, but must still be able to validate that the
    # managed ledger table has the expected shape. pg_catalog metadata is
    # readable without granting access to application data or the ledger rows.
    column_rows = connection.execute(
        "SELECT relation.relname AS table_name, attribute.attname AS column_name "
        "FROM pg_catalog.pg_class AS relation "
        "JOIN pg_catalog.pg_namespace AS namespace "
        "ON namespace.oid = relation.relnamespace "
        "JOIN pg_catalog.pg_attribute AS attribute "
        "ON attribute.attrelid = relation.oid "
        "WHERE namespace.nspname = current_schema() "
        "AND relation.relkind IN ('r', 'p') "
        "AND attribute.attnum > 0 AND NOT attribute.attisdropped"
    ).fetchall()
    columns_by_table: dict[str, set[str]] = {}
    for row in column_rows:
        columns_by_table.setdefault(str(row["table_name"]), set()).add(str(row["column_name"]))

    missing_tables = tuple(sorted(set(REQUIRED_TABLE_COLUMNS) - set(columns_by_table)))
    missing_columns = tuple(
        (table, column)
        for table, required_columns in sorted(REQUIRED_TABLE_COLUMNS.items())
        if table in columns_by_table
        for column in sorted(required_columns - columns_by_table[table])
    )

    index_rows = connection.execute(
        "SELECT index_relation.relname AS indexname "
        "FROM pg_catalog.pg_index AS index_entry "
        "JOIN pg_catalog.pg_class AS table_relation "
        "ON table_relation.oid = index_entry.indrelid "
        "JOIN pg_catalog.pg_namespace AS namespace "
        "ON namespace.oid = table_relation.relnamespace "
        "JOIN pg_catalog.pg_class AS index_relation "
        "ON index_relation.oid = index_entry.indexrelid "
        "WHERE namespace.nspname = current_schema() "
        "AND index_entry.indisvalid"
    ).fetchall()
    present_indexes = {str(row["indexname"]) for row in index_rows}
    missing_indexes = tuple(sorted(REQUIRED_INDEXES - present_indexes))

    return PostgreSQLSchemaValidation(
        missing_tables=missing_tables,
        missing_columns=missing_columns,
        missing_indexes=missing_indexes,
    )


def assert_postgresql_schema(connection: Any) -> PostgreSQLSchemaValidation:
    """Raise an initialization diagnostic if any required PG-3.3 object is absent."""
    result = validate_postgresql_schema(connection)
    if result.is_valid:
        return result
    details: list[str] = []
    if result.missing_tables:
        details.append("missing tables: " + ", ".join(result.missing_tables))
    if result.missing_columns:
        details.append("missing columns: " + ", ".join(
            f"{table}.{column}" for table, column in result.missing_columns
        ))
    if result.missing_indexes:
        details.append("missing indexes: " + ", ".join(result.missing_indexes))
    raise DatabaseInitializationError(
        "The PostgreSQL xaciona schema is incomplete (" + "; ".join(details) + "). "
        "Apply app/database/backends/postgresql_schema.sql using the "
        "xaciona_migrator role with SET ROLE xaciona_owner."
    )


__all__ = [
    "SCHEMA_SQL",
    "REQUIRED_TABLE_COLUMNS",
    "REQUIRED_INDEXES",
    "PostgreSQLSchemaValidation",
    "validate_postgresql_schema",
    "assert_postgresql_schema",
]
