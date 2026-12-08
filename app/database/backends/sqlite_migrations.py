"""Forward-only migrations for the current SQLite database schema.

These statements intentionally retain their SQLite dialect. PostgreSQL will
receive a separately reviewed schema and migration implementation.
"""
from __future__ import annotations

import hashlib
import inspect
import re
import secrets
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from ..contracts import DatabaseBackend, DatabaseConnection
from ..errors import DatabaseMigrationError
from .sqlite_schema import SCHEMA


def _apply_legacy_sqlite_schema(
    conn: DatabaseConnection,
    backend: DatabaseBackend,
) -> None:
    """Apply the pre-ledger schema and additive migrations idempotently.

    This function is registered as the one-time legacy baseline migration.
    Its column-existence checks and INSERT OR IGNORE operations make it safe
    to retry if startup is interrupted before the baseline is recorded.
    """
    backend.execute_schema_script(conn, SCHEMA)
    # Forward-only, non-destructive migrations for existing Xaciona databases.
    poll_columns = backend.table_columns(conn, "polls")
    if "anonymous_vote" not in poll_columns:
        conn.execute("ALTER TABLE polls ADD COLUMN anonymous_vote INTEGER NOT NULL DEFAULT 0 CHECK (anonymous_vote IN (0,1))")
    columns = backend.table_columns(conn, "users")
    if "bio" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN bio TEXT NOT NULL DEFAULT ''")
    if "avatar_mime" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_mime TEXT")
    if "avatar_blob" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_blob BLOB")
    if "username_updated_at" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN username_updated_at INTEGER NOT NULL DEFAULT 0")
    if "deactivated_until" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN deactivated_until INTEGER")
    if "totp_enabled" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0")
    if "totp_secret_enc" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN totp_secret_enc BLOB")
    if "totp_pending_secret_enc" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN totp_pending_secret_enc BLOB")
    if "totp_last_counter" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN totp_last_counter INTEGER NOT NULL DEFAULT -1")
    join_columns = backend.table_columns(conn, "join_requests")
    if "data_purged" not in join_columns:
        conn.execute("ALTER TABLE join_requests ADD COLUMN data_purged INTEGER NOT NULL DEFAULT 0")
    columns = backend.table_columns(conn, "groups")
    group_migrations = (
        ("disappearing_seconds", "ALTER TABLE groups ADD COLUMN disappearing_seconds INTEGER NOT NULL DEFAULT 0"),
        ("bio", "ALTER TABLE groups ADD COLUMN bio TEXT NOT NULL DEFAULT ''"),
        ("avatar_mime", "ALTER TABLE groups ADD COLUMN avatar_mime TEXT"),
        ("avatar_blob", "ALTER TABLE groups ADD COLUMN avatar_blob BLOB"),
    )
    for column, statement in group_migrations:
        if column not in columns:
            conn.execute(statement)
    columns = backend.table_columns(conn, "messages")
    if "expires_at" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN expires_at INTEGER")
    message_columns = backend.table_columns(conn, "messages")
    message_migrations = (
        ("reply_to_id", "ALTER TABLE messages ADD COLUMN reply_to_id INTEGER REFERENCES messages(id) ON DELETE SET NULL"),
        ("forwarded_from_id", "ALTER TABLE messages ADD COLUMN forwarded_from_id INTEGER"),
        ("pinned_at", "ALTER TABLE messages ADD COLUMN pinned_at INTEGER"),
        ("pinned_by_id", "ALTER TABLE messages ADD COLUMN pinned_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("moderation_label", "ALTER TABLE messages ADD COLUMN moderation_label TEXT"),
        ("attachment_name", "ALTER TABLE messages ADD COLUMN attachment_name TEXT"),
        ("attachment_mime", "ALTER TABLE messages ADD COLUMN attachment_mime TEXT"),
        ("deleted_by_user_id", "ALTER TABLE messages ADD COLUMN deleted_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("attachment_deleted_by_user_id", "ALTER TABLE messages ADD COLUMN attachment_deleted_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("attachment_deleted_by_username", "ALTER TABLE messages ADD COLUMN attachment_deleted_by_username TEXT"),
        ("attachment_deleted_at", "ALTER TABLE messages ADD COLUMN attachment_deleted_at INTEGER"),
        ("attachment_deletion_source", "ALTER TABLE messages ADD COLUMN attachment_deletion_source TEXT"),
        ("message_deleted_at", "ALTER TABLE messages ADD COLUMN message_deleted_at INTEGER"),
        ("message_deleted_by_user_id", "ALTER TABLE messages ADD COLUMN message_deleted_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL"),
        ("message_deleted_by_username", "ALTER TABLE messages ADD COLUMN message_deleted_by_username TEXT"),
    )
    for column, statement in message_migrations:
        if column not in message_columns:
            conn.execute(statement)
    conn.execute("UPDATE messages SET attachment_name=(SELECT name FROM files WHERE files.id=messages.file_id), "
                 "attachment_mime=(SELECT mime FROM files WHERE files.id=messages.file_id) "
                 "WHERE file_id IS NOT NULL AND attachment_name IS NULL")
    # Older builds recorded an attachment-removal actor in deleted_by_user_id.
    # Snapshot that actor's username so historical attribution survives account
    # removal or a later username change.
    conn.execute(
        "UPDATE messages SET "
        "attachment_deleted_by_user_id=COALESCE(attachment_deleted_by_user_id,deleted_by_user_id), "
        "attachment_deleted_by_username=COALESCE(attachment_deleted_by_username, "
        "(SELECT username FROM users WHERE users.id=messages.deleted_by_user_id)), "
        "attachment_deletion_source='user' "
        "WHERE file_id IS NULL AND attachment_name IS NOT NULL "
        "AND deleted_by_user_id IS NOT NULL AND moderation_label IS NULL "
        "AND attachment_deletion_source IS NULL"
    )
    columns = backend.table_columns(conn, "user_settings")
    if "default_disappearing_seconds" not in columns:
        conn.execute("ALTER TABLE user_settings ADD COLUMN default_disappearing_seconds INTEGER NOT NULL DEFAULT 0")
    # Session metadata migration. Existing authentication token hashes and expiry
    # timestamps are preserved; only an opaque management ID and descriptive
    # metadata columns are added.
    session_columns = backend.table_columns(conn, "sessions")
    session_migrations = (
        ("session_id", "ALTER TABLE sessions ADD COLUMN session_id TEXT"),
        ("last_seen_at", "ALTER TABLE sessions ADD COLUMN last_seen_at INTEGER NOT NULL DEFAULT 0"),
        ("user_agent", "ALTER TABLE sessions ADD COLUMN user_agent TEXT NOT NULL DEFAULT ''"),
        ("ip_address", "ALTER TABLE sessions ADD COLUMN ip_address TEXT NOT NULL DEFAULT ''"),
        ("csrf_token_hash", "ALTER TABLE sessions ADD COLUMN csrf_token_hash TEXT"),
    )
    for column, statement in session_migrations:
        if column not in session_columns:
            conn.execute(statement)
    for row in conn.execute("SELECT token_hash,created_at FROM sessions WHERE session_id IS NULL OR session_id='' ").fetchall():
        conn.execute("UPDATE sessions SET session_id=?, last_seen_at=CASE WHEN last_seen_at=0 THEN created_at ELSE last_seen_at END WHERE token_hash=?",
                     (secrets.token_urlsafe(24), row["token_hash"]))
    conn.execute("UPDATE sessions SET last_seen_at=created_at WHERE last_seen_at=0")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_session_id ON sessions(session_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user_expiry ON sessions(user_id, expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at)")

    # Conversation preferences are per-user and survive sessions/devices.
    # Seed existing memberships as already read so rollout does not mark every
    # historical conversation as unread. New memberships are initialized lazily.
    conn.execute(
        "INSERT OR IGNORE INTO conversation_user_state "
        "(user_id,group_id,last_read_message_id,updated_at) "
        "SELECT m.user_id,m.group_id,COALESCE((SELECT MAX(msg.id) FROM messages msg WHERE msg.group_id=m.group_id),0), "
        "CAST(strftime('%s','now') AS INTEGER) FROM members m"
    )
    conn.execute("INSERT OR IGNORE INTO user_settings (user_id) SELECT id FROM users")
    # Default to a 1 GiB configured storage quota. The separate emergency
    # reserve is fixed at 1 GiB and is not part of this selectable limit.
    conn.execute(
        "INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by_user_id) "
        "VALUES ('storage_limit_gb', '1', CAST(strftime('%s','now') AS INTEGER), NULL)"
    )
    # Security Layer 4 uses additive, independently indexed tables. The CREATE
    # TABLE statements above are safe for both fresh and existing databases.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_totp_recovery_user_used ON totp_recovery_codes(user_id,used_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_grants_user_session ON security_verification_grants(user_id,session_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_grants_expiry ON security_verification_grants(expires_at)")
    audit_columns = backend.table_columns(conn, "security_audit_events")
    audit_migrations = (
        ("severity", "ALTER TABLE security_audit_events ADD COLUMN severity TEXT NOT NULL DEFAULT 'informational'"),
        ("correlation_id", "ALTER TABLE security_audit_events ADD COLUMN correlation_id TEXT"),
        ("session_fingerprint", "ALTER TABLE security_audit_events ADD COLUMN session_fingerprint TEXT"),
        ("resource_type", "ALTER TABLE security_audit_events ADD COLUMN resource_type TEXT"),
        ("resource_id", "ALTER TABLE security_audit_events ADD COLUMN resource_id TEXT"),
        ("reason_code", "ALTER TABLE security_audit_events ADD COLUMN reason_code TEXT"),
        ("actor_username", "ALTER TABLE security_audit_events ADD COLUMN actor_username TEXT"),
        ("target_username", "ALTER TABLE security_audit_events ADD COLUMN target_username TEXT"),
        ("actor_id_snapshot", "ALTER TABLE security_audit_events ADD COLUMN actor_id_snapshot INTEGER"),
        ("target_id_snapshot", "ALTER TABLE security_audit_events ADD COLUMN target_id_snapshot INTEGER"),
        ("previous_hash", "ALTER TABLE security_audit_events ADD COLUMN previous_hash TEXT"),
        ("event_hash", "ALTER TABLE security_audit_events ADD COLUMN event_hash TEXT"),
    )
    for column, statement in audit_migrations:
        if column not in audit_columns:
            conn.execute(statement)
    conn.execute("UPDATE security_audit_events SET actor_id_snapshot=actor_user_id WHERE actor_id_snapshot IS NULL AND actor_user_id IS NOT NULL")
    conn.execute("UPDATE security_audit_events SET target_id_snapshot=target_user_id WHERE target_id_snapshot IS NULL AND target_user_id IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_created ON security_audit_events(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_actor_created ON security_audit_events(actor_user_id,created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_severity_created ON security_audit_events(severity,created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_type_created ON security_audit_events(event_type,created_at DESC)")
    # First-run bootstrap is a one-way installation state. Existing installations
    # with any account are considered initialized; deleting users later must not
    # reopen the remote first-administrator endpoint.
    conn.execute(
        "INSERT OR IGNORE INTO security_state (key,value,updated_at) VALUES ('bootstrap_completed','0',CAST(strftime('%s','now') AS INTEGER))"
    )
    if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        conn.execute(
            "UPDATE security_state SET value='1',updated_at=CAST(strftime('%s','now') AS INTEGER) WHERE key='bootstrap_completed' AND value<>'1'"
        )


# A single baseline captures the schema that existed before PG-1 introduced a
# migration ledger. Existing databases are upgraded using the established,
# non-destructive logic exactly once; future changes must be numbered entries.
MIGRATION_TABLE = "xaciona_schema_migrations"
_BASELINE_VERSION = "0001"
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,63}$")


@dataclass(frozen=True, slots=True)
class SQLiteMigration:
    """A forward-only SQLite schema migration.

    ``apply`` must use bound parameters and avoid schema-script APIs. With
    ``transactional=True`` (the default), migration statements and the ledger
    row are protected by one savepoint. Non-transactional migrations are
    reserved for the legacy baseline, whose schema-script operation commits
    internally; that baseline is safe to retry and is recorded only on success.
    """

    version: str
    name: str
    apply: Callable[[DatabaseConnection], None]
    checksum: str | None = None
    transactional: bool = True


@dataclass(frozen=True, slots=True)
class MigrationRecord:
    version: str
    name: str
    checksum: str
    applied_at: str
    execution_time_ms: int


@dataclass(frozen=True, slots=True)
class MigrationStatus:
    applied: tuple[MigrationRecord, ...]
    pending: tuple[SQLiteMigration, ...]
    current_version: str | None

    @property
    def is_up_to_date(self) -> bool:
        return not self.pending


def _migration_checksum(migration: SQLiteMigration) -> str:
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


def _baseline_checksum() -> str:
    """Include both the legacy migration implementation and current schema."""
    try:
        source = inspect.getsource(_apply_legacy_sqlite_schema)
    except (OSError, TypeError):
        source = "xaciona-legacy-sqlite-schema-baseline-v1"
    return hashlib.sha256((source + "\0" + SCHEMA).encode("utf-8")).hexdigest()


def _validate_migration_registry(migrations: Sequence[SQLiteMigration]) -> None:
    versions = [migration.version for migration in migrations]
    if len(versions) != len(set(versions)):
        raise DatabaseMigrationError("SQLite migration registry contains duplicate versions.")
    if versions != sorted(versions):
        raise DatabaseMigrationError("SQLite migrations must be registered in ascending version order.")
    for migration in migrations:
        if not _VERSION_RE.fullmatch(migration.version):
            raise DatabaseMigrationError(
                f"Invalid SQLite migration version {migration.version!r}."
            )
        if not migration.name.strip() or not callable(migration.apply):
            raise DatabaseMigrationError(
                f"SQLite migration {migration.version!r} needs a name and callable apply function."
            )


def _ensure_migration_table(conn: DatabaseConnection) -> None:
    """Create the portable migration ledger without changing user data."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS " + MIGRATION_TABLE + " ("
        "version TEXT PRIMARY KEY, "
        "name TEXT NOT NULL, "
        "checksum TEXT NOT NULL, "
        "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "execution_time_ms INTEGER NOT NULL DEFAULT 0"
        ")"
    )


def _read_migration_records(conn: DatabaseConnection) -> tuple[MigrationRecord, ...]:
    rows = conn.execute(
        "SELECT version, name, checksum, applied_at, execution_time_ms "
        "FROM " + MIGRATION_TABLE + " ORDER BY version"
    ).fetchall()
    return tuple(
        MigrationRecord(
            version=str(row["version"]),
            name=str(row["name"]),
            checksum=str(row["checksum"]),
            applied_at=str(row["applied_at"]),
            execution_time_ms=int(row["execution_time_ms"]),
        )
        for row in rows
    )


def sqlite_migration_status(
    conn: DatabaseConnection,
    migrations: Sequence[SQLiteMigration],
) -> MigrationStatus:
    """Report applied and pending migrations without applying any changes."""
    registry = tuple(migrations)
    _validate_migration_registry(registry)

    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (MIGRATION_TABLE,),
    ).fetchone()
    records = _read_migration_records(conn) if table_exists else ()
    applied_by_version = {record.version: record for record in records}
    known_by_version = {migration.version: migration for migration in registry}
    unknown_versions = sorted(set(applied_by_version) - set(known_by_version))
    if unknown_versions:
        raise DatabaseMigrationError(
            "The database contains migrations unknown to this XACIONA build: "
            + ", ".join(unknown_versions)
            + ". Upgrade the application or restore a compatible database backup."
        )

    pending: list[SQLiteMigration] = []
    for migration in registry:
        record = applied_by_version.get(migration.version)
        if record is None:
            pending.append(migration)
            continue
        expected_checksum = _migration_checksum(migration)
        if record.name != migration.name or record.checksum != expected_checksum:
            raise DatabaseMigrationError(
                f"Applied SQLite migration {migration.version} ({migration.name}) "
                "does not match the migration code in this build. Do not edit an "
                "applied migration; add a new version instead."
            )

    applied = tuple(sorted(records, key=lambda record: record.version))
    current_version = applied[-1].version if applied else None
    return MigrationStatus(applied, tuple(pending), current_version)


def _record_migration(
    conn: DatabaseConnection,
    migration: SQLiteMigration,
    execution_time_ms: int,
) -> None:
    conn.execute(
        "INSERT INTO " + MIGRATION_TABLE + " "
        "(version, name, checksum, execution_time_ms) VALUES (?, ?, ?, ?)",
        (
            migration.version,
            migration.name,
            _migration_checksum(migration),
            max(0, int(execution_time_ms)),
        ),
    )


def apply_sqlite_migrations(
    conn: DatabaseConnection,
    migrations: Sequence[SQLiteMigration],
) -> MigrationStatus:
    """Apply pending SQLite migrations once and return the resulting status.

    Each ordinary migration and its ledger insert run within a savepoint. An
    exception rolls both back, so the migration remains pending and can be
    retried safely at the next startup. The initial legacy baseline is
    intentionally non-transactional because SQLite ``executescript`` commits;
    its DDL and data backfills are idempotent and its ledger row is written only
    after the complete baseline succeeds.
    """
    registry = tuple(migrations)
    _validate_migration_registry(registry)
    _ensure_migration_table(conn)

    status = sqlite_migration_status(conn, registry)
    pending_versions = {migration.version for migration in status.pending}
    for migration in registry:
        if migration.version not in pending_versions:
            continue

        started = time.perf_counter()
        if migration.transactional:
            savepoint = "xaciona_mig_" + hashlib.sha256(
                migration.version.encode("utf-8")
            ).hexdigest()[:12]
            conn.execute("SAVEPOINT " + savepoint)
            try:
                migration.apply(conn)
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                _record_migration(conn, migration, elapsed_ms)
                conn.execute("RELEASE SAVEPOINT " + savepoint)
            except BaseException:
                try:
                    conn.execute("ROLLBACK TO SAVEPOINT " + savepoint)
                    conn.execute("RELEASE SAVEPOINT " + savepoint)
                except Exception:
                    # Keep the original migration exception as the useful cause.
                    pass
                raise
        else:
            migration.apply(conn)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            _record_migration(conn, migration, elapsed_ms)

    return sqlite_migration_status(conn, registry)


# Additional SQLite-only migrations are appended here in ascending version order.
SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = ()


# The backend is a collaborator of the baseline migration for schema-script
# execution and table introspection. Keep the public runner backend-neutral by
# binding it through a small closure inside the initializer.
def _registry_for_backend(backend: DatabaseBackend) -> tuple[SQLiteMigration, ...]:
    baseline = SQLiteMigration(
        version=_BASELINE_VERSION,
        name="legacy_sqlite_schema_baseline",
        apply=lambda connection: _apply_legacy_sqlite_schema(connection, backend),
        checksum=_baseline_checksum(),
        transactional=False,
    )
    return (baseline, *SQLITE_MIGRATIONS)


def get_sqlite_migration_status(
    conn: DatabaseConnection,
    backend: DatabaseBackend,
) -> MigrationStatus:
    """Return the migration status for the active SQLite backend."""
    return sqlite_migration_status(conn, _registry_for_backend(backend))


def initialize_sqlite_schema_and_migrations(
    conn: DatabaseConnection,
    backend: DatabaseBackend,
) -> MigrationStatus:
    """Prepare SQLite and apply the registered versioned migration sequence."""
    backend.prepare_database(conn)
    return apply_sqlite_migrations(conn, _registry_for_backend(backend))
