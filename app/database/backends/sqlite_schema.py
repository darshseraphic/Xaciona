"""Current SQLite schema used by the SQLite backend.

This DDL is intentionally kept separate from the application-facing database
facade. The PostgreSQL backend has an independent schema definition and
migration baseline in the PostgreSQL backend package.
"""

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
