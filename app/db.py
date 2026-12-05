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
  ip_address TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS groups (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK (kind IN ('chat','announcement','dm')),
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at INTEGER NOT NULL,
  disappearing_seconds INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS members (
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK (role IN ('admin','member','readonly')),
  PRIMARY KEY (group_id, user_id)
);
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
  metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_security_audit_created ON security_audit_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_security_audit_actor_created ON security_audit_events(actor_user_id, created_at DESC);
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
    if "disappearing_seconds" not in columns:
        conn.execute("ALTER TABLE groups ADD COLUMN disappearing_seconds INTEGER NOT NULL DEFAULT 0")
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
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_created ON security_audit_events(created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_security_audit_actor_created ON security_audit_events(actor_user_id,created_at DESC)")
    conn.commit()
    conn.close()
