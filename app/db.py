import sqlite3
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
  deactivated_until INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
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
  expires_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_messages_group ON messages(group_id, id);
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
    columns = {row[1] for row in conn.execute("PRAGMA table_info(groups)").fetchall()}
    if "disappearing_seconds" not in columns:
        conn.execute("ALTER TABLE groups ADD COLUMN disappearing_seconds INTEGER NOT NULL DEFAULT 0")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
    if "expires_at" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN expires_at INTEGER")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(user_settings)").fetchall()}
    if "default_disappearing_seconds" not in columns:
        conn.execute("ALTER TABLE user_settings ADD COLUMN default_disappearing_seconds INTEGER NOT NULL DEFAULT 0")
    conn.execute("INSERT OR IGNORE INTO user_settings (user_id) SELECT id FROM users")
    conn.commit()
    conn.close()
