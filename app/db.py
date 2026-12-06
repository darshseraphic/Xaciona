import sqlite3
import secrets
from contextlib import contextmanager

from .config import DATA_DIR, DB_PATH, FILES_DIR, TMP_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  display_name TEXT NOT NULL,
  bio TEXT NOT NULL DEFAULT '',
  avatar_mime TEXT,
  avatar_blob BLOB,
  password_hash TEXT NOT NULL,
  is_admin INTEGER NOT NULL DEFAULT 0,
  is_active INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL,
  username_updated_at INTEGER NOT NULL DEFAULT 0,
  deactivated_until INTEGER,
  totp_enabled INTEGER NOT NULL DEFAULT 0,
  totp_secret_enc BLOB,
  totp_pending_secret_enc BLOB,
  totp_last_counter INTEGER NOT NULL DEFAULT -1
);
CREATE TABLE IF NOT EXISTS join_requests (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  display_name TEXT NOT NULL,
  bio TEXT NOT NULL DEFAULT '',
  avatar_mime TEXT,
  avatar_blob BLOB,
  request_token_hash TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','denied','approved')),
  denied_count INTEGER NOT NULL DEFAULT 0,
  data_purged INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_join_requests_status ON join_requests(status, created_at);
CREATE TABLE IF NOT EXISTS login_challenges (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  session_id TEXT,
  last_seen_at INTEGER NOT NULL DEFAULT 0,
  user_agent TEXT NOT NULL DEFAULT '',
  ip_address TEXT NOT NULL DEFAULT '',
  csrf_token_hash TEXT
);
CREATE TABLE IF NOT EXISTS groups (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK (kind IN ('chat','announcement','dm')),
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at INTEGER NOT NULL,
  disappearing_seconds INTEGER NOT NULL DEFAULT 0,
  bio TEXT NOT NULL DEFAULT '',
  avatar_mime TEXT,
  avatar_blob BLOB
);
CREATE TABLE IF NOT EXISTS members (
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK (role IN ('admin','member','readonly')),
  PRIMARY KEY (group_id, user_id)
);
CREATE TABLE IF NOT EXISTS conversation_user_state (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  archived_at INTEGER,
  pinned_at INTEGER,
  favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0,1)),
  manual_unread INTEGER NOT NULL DEFAULT 0 CHECK (manual_unread IN (0,1)),
  last_read_message_id INTEGER NOT NULL DEFAULT 0,
  hidden_at INTEGER,
  updated_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, group_id)
);
CREATE INDEX IF NOT EXISTS idx_conversation_state_user_archive
  ON conversation_user_state(user_id, archived_at, hidden_at);
CREATE INDEX IF NOT EXISTS idx_conversation_state_user_pin
  ON conversation_user_state(user_id, pinned_at);
CREATE TABLE IF NOT EXISTS group_member_events (
  id INTEGER PRIMARY KEY,
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  username_snapshot TEXT NOT NULL,
  event_type TEXT NOT NULL CHECK (event_type IN ('member_left','member_removed')),
  created_at INTEGER NOT NULL,
  actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  actor_username_snapshot TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_group_member_events_group_created
  ON group_member_events(group_id, created_at DESC);
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY,
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  uploader_id INTEGER NOT NULL REFERENCES users(id),
  name TEXT NOT NULL,
  size INTEGER NOT NULL,
  mime TEXT NOT NULL,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  body TEXT NOT NULL DEFAULT '',
  file_id TEXT REFERENCES files(id) ON DELETE SET NULL,
  created_at INTEGER NOT NULL,
  expires_at INTEGER,
  attachment_deleted_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  attachment_deleted_by_username TEXT,
  attachment_deleted_at INTEGER,
  attachment_deletion_source TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_group ON messages(group_id, id);
CREATE TABLE IF NOT EXISTS message_reactions (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  emoji TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (message_id, user_id, emoji)
);
CREATE TABLE IF NOT EXISTS polls (
  id INTEGER PRIMARY KEY,
  message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE,
  question TEXT NOT NULL,
  allow_multiple INTEGER NOT NULL DEFAULT 0 CHECK (allow_multiple IN (0,1)),
  anonymous_vote INTEGER NOT NULL DEFAULT 0 CHECK (anonymous_vote IN (0,1)),
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS poll_options (
  id INTEGER PRIMARY KEY,
  poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
  label TEXT NOT NULL,
  position INTEGER NOT NULL,
  UNIQUE (poll_id, position)
);
CREATE TABLE IF NOT EXISTS poll_votes (
  poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
  option_id INTEGER NOT NULL REFERENCES poll_options(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (option_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_poll_options_poll ON poll_options(poll_id, position);
CREATE INDEX IF NOT EXISTS idx_poll_votes_poll ON poll_votes(poll_id);
CREATE TABLE IF NOT EXISTS message_stars (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS message_reports (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS message_user_deletions (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  deleted_at INTEGER NOT NULL,
  PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS message_user_hidden (
  message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  hidden_at INTEGER NOT NULL,
  PRIMARY KEY (message_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_message_user_hidden_user_message
  ON message_user_hidden(user_id, message_id);
CREATE TABLE IF NOT EXISTS user_settings (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  show_activity INTEGER NOT NULL DEFAULT 1,
  avatar_visibility TEXT NOT NULL DEFAULT 'everyone',
  about_visibility TEXT NOT NULL DEFAULT 'everyone',
  activity_visibility TEXT NOT NULL DEFAULT 'everyone',
  default_disappearing_seconds INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS privacy_exceptions (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  setting TEXT NOT NULL CHECK (setting IN ('avatar_visibility','about_visibility','activity_visibility')),
  excluded_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  PRIMARY KEY (user_id, setting, excluded_user_id)
);
CREATE TABLE IF NOT EXISTS blocked_users (
  blocker_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  blocked_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (blocker_id, blocked_id),
  CHECK (blocker_id != blocked_id)
);
CREATE TABLE IF NOT EXISTS uploads (
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  size INTEGER NOT NULL,
  received INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS file_upload_approval_requests (
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  size INTEGER NOT NULL CHECK (size >= 0),
  extension TEXT NOT NULL,
  declared_mime TEXT NOT NULL DEFAULT '',
  reason_code TEXT NOT NULL,
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','expired','consumed')),
  created_at INTEGER NOT NULL,
  request_expires_at INTEGER NOT NULL,
  decided_at INTEGER,
  decided_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  decision_note TEXT,
  upload_expires_at INTEGER,
  consumed_at INTEGER,
  upload_id TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_file_upload_approvals_status_created
  ON file_upload_approval_requests(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_file_upload_approvals_user_created
  ON file_upload_approval_requests(user_id, created_at DESC);
CREATE TABLE IF NOT EXISTS server_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL,
  updated_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS rate_limit_buckets (
  scope TEXT NOT NULL,
  key_hash TEXT NOT NULL,
  tokens REAL NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL,
  window_started_at INTEGER NOT NULL DEFAULT 0,
  counter INTEGER NOT NULL DEFAULT 0,
  consecutive_failures INTEGER NOT NULL DEFAULT 0,
  blocked_until INTEGER NOT NULL DEFAULT 0,
  penalty_level INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (scope, key_hash)
);
CREATE INDEX IF NOT EXISTS idx_rate_limit_updated ON rate_limit_buckets(updated_at);
CREATE INDEX IF NOT EXISTS idx_rate_limit_blocked ON rate_limit_buckets(blocked_until);
CREATE TABLE IF NOT EXISTS security_events (
  id INTEGER PRIMARY KEY,
  created_at INTEGER NOT NULL,
  scope TEXT NOT NULL,
  event_type TEXT NOT NULL,
  key_fingerprint TEXT NOT NULL,
  source_hint TEXT NOT NULL DEFAULT 'unknown',
  retry_after INTEGER NOT NULL DEFAULT 0,
  actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_security_events_created ON security_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_security_events_scope_created ON security_events(scope, created_at DESC);
CREATE TABLE IF NOT EXISTS totp_recovery_codes (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL UNIQUE,
  created_at INTEGER NOT NULL,
  used_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_totp_recovery_user_used ON totp_recovery_codes(user_id, used_at);
CREATE TABLE IF NOT EXISTS security_verification_grants (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  session_id TEXT NOT NULL,
  action_scope TEXT NOT NULL,
  issued_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  consumed_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_security_grants_user_session ON security_verification_grants(user_id, session_id);
CREATE INDEX IF NOT EXISTS idx_security_grants_expiry ON security_verification_grants(expires_at);
CREATE TABLE IF NOT EXISTS security_audit_events (
  id INTEGER PRIMARY KEY,
  created_at INTEGER NOT NULL,
  actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  target_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  event_type TEXT NOT NULL,
  action_scope TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL CHECK (result IN ('success','failure','denied','revoked')),
  source_hint TEXT NOT NULL DEFAULT 'unknown',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  severity TEXT NOT NULL DEFAULT 'informational',
  correlation_id TEXT,
  session_fingerprint TEXT,
  resource_type TEXT,
  resource_id TEXT,
  reason_code TEXT,
  actor_username TEXT,
  target_username TEXT,
  actor_id_snapshot INTEGER,
  target_id_snapshot INTEGER,
  previous_hash TEXT,
  event_hash TEXT
);
-- Audit-event indexes are created after the additive migrations in init_db().
-- Existing installations may have security_audit_events without Layer 6 columns
-- such as severity, so creating these indexes in SCHEMA would fail before the
-- migration code gets a chance to add those columns.
CREATE TABLE IF NOT EXISTS security_audit_checkpoints (
  id INTEGER PRIMARY KEY,
  created_at INTEGER NOT NULL,
  kind TEXT NOT NULL,
  last_event_id INTEGER NOT NULL,
  chain_head TEXT NOT NULL,
  legacy_digest TEXT,
  previous_checkpoint_hash TEXT,
  checkpoint_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_security_audit_checkpoints_created ON security_audit_checkpoints(created_at DESC);
CREATE TABLE IF NOT EXISTS security_audit_chain_state (
  id INTEGER PRIMARY KEY CHECK (id=1),
  last_event_id INTEGER NOT NULL,
  chain_head TEXT NOT NULL,
  state_mac TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS security_audit_alerts (
  id INTEGER PRIMARY KEY,
  created_at INTEGER NOT NULL,
  severity TEXT NOT NULL CHECK (severity IN ('high','critical')),
  title TEXT NOT NULL,
  event_id INTEGER REFERENCES security_audit_events(id) ON DELETE SET NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged')),
  acknowledged_at INTEGER,
  acknowledged_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_security_audit_alerts_status_created ON security_audit_alerts(status, created_at DESC);
CREATE TABLE IF NOT EXISTS security_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    for d in (DATA_DIR, FILES_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
    conn = _connect()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    # Forward-only, non-destructive migrations for existing Xaciona databases.
    poll_columns = {row[1] for row in conn.execute("PRAGMA table_info(polls)").fetchall()}
    if "anonymous_vote" not in poll_columns:
        conn.execute("ALTER TABLE polls ADD COLUMN anonymous_vote INTEGER NOT NULL DEFAULT 0 CHECK (anonymous_vote IN (0,1))")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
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
    join_columns = {row[1] for row in conn.execute("PRAGMA table_info(join_requests)").fetchall()}
    if "data_purged" not in join_columns:
        conn.execute("ALTER TABLE join_requests ADD COLUMN data_purged INTEGER NOT NULL DEFAULT 0")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(groups)").fetchall()}
    group_migrations = (
        ("disappearing_seconds", "ALTER TABLE groups ADD COLUMN disappearing_seconds INTEGER NOT NULL DEFAULT 0"),
        ("bio", "ALTER TABLE groups ADD COLUMN bio TEXT NOT NULL DEFAULT ''"),
        ("avatar_mime", "ALTER TABLE groups ADD COLUMN avatar_mime TEXT"),
        ("avatar_blob", "ALTER TABLE groups ADD COLUMN avatar_blob BLOB"),
    )
    for column, statement in group_migrations:
        if column not in columns:
            conn.execute(statement)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if "expires_at" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN expires_at INTEGER")
    message_columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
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
    columns = {row[1] for row in conn.execute("PRAGMA table_info(user_settings)").fetchall()}
    if "default_disappearing_seconds" not in columns:
        conn.execute("ALTER TABLE user_settings ADD COLUMN default_disappearing_seconds INTEGER NOT NULL DEFAULT 0")
    # Session metadata migration. Existing authentication token hashes and expiry
    # timestamps are preserved; only an opaque management ID and descriptive
    # metadata columns are added.
    session_columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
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
    audit_columns = {row[1] for row in conn.execute("PRAGMA table_info(security_audit_events)").fetchall()}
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
    conn.commit()
    conn.close()
