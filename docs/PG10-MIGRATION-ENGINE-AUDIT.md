# PG-10 migration engine inventory

This inventory combines the initialized synthetic SQLite schema, the live disposable PostgreSQL catalog and the phase implementations. Production schema drift remains to be checked against an authorized copy.

All mapped columns are listed below. The phase tools preserve identifiers and timestamps. PG-4 excludes expired sessions and login challenges at the recorded cutoff. PG-5 inserts message references in dependency order. PG-6 streams file payloads separately. PG-7 requires the original key material and its verification reports. The PG-10 setting copy never overwrites a conflicting value.

## blocked_users

- Source `SQLite.blocked_users` → destination `xaciona.blocked_users` using PG-5.
- Columns and transformation input `blocker_id`, `blocked_id`, `created_at`.
- Source primary key `blocker_id`, `blocked_id`. Migration ordering/key `blocker_id`, `blocked_id`. Identifiers are preserved.
- Source foreign keys blocked_id → users.id; blocker_id → users.id. Destination FOREIGN KEY (blocked_id) REFERENCES users(id) ON DELETE CASCADE; FOREIGN KEY (blocker_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_blocked_users_1. Destination unique/primary indexes blocked_users_pkey.
- Destination indexes blocked_users_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## conversation_user_state

- Source `SQLite.conversation_user_state` → destination `xaciona.conversation_user_state` using PG-5.
- Columns and transformation input `user_id`, `group_id`, `archived_at`, `pinned_at`, `favorite`, `manual_unread`, `last_read_message_id`, `hidden_at`, `updated_at`.
- Source primary key `user_id`, `group_id`. Migration ordering/key `user_id`, `group_id`. Identifiers are preserved.
- Source foreign keys group_id → groups.id; user_id → users.id. Destination FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_conversation_user_state_1. Destination unique/primary indexes conversation_user_state_pkey.
- Destination indexes conversation_user_state_pkey, idx_conversation_state_user_archive, idx_conversation_state_user_pin. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## file_upload_approval_requests

- Source `SQLite.file_upload_approval_requests` → destination `xaciona.file_upload_approval_requests` using PG-6.
- Columns and transformation input `id`, `user_id`, `group_id`, `name`, `size`, `extension`, `declared_mime`, `reason_code`, `reason`, `status`, `created_at`, `request_expires_at`, `decided_at`, `decided_by_user_id`, `decision_note`, `upload_expires_at`, `consumed_at`, `upload_id`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys decided_by_user_id → users.id; group_id → groups.id; user_id → users.id. Destination FOREIGN KEY (decided_by_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_file_upload_approval_requests_2, sqlite_autoindex_file_upload_approval_requests_1. Destination unique/primary indexes file_upload_approval_requests_pkey, file_upload_approval_requests_upload_id_key.
- Destination indexes file_upload_approval_requests_pkey, file_upload_approval_requests_upload_id_key, idx_file_upload_approvals_status_created, idx_file_upload_approvals_user_created. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-6 metadata, payload hashes and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## files

- Source `SQLite.files` → destination `xaciona.files` using PG-6.
- Columns and transformation input `id`, `group_id`, `uploader_id`, `name`, `size`, `mime`, `created_at`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys uploader_id → users.id; group_id → groups.id. Destination FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (uploader_id) REFERENCES users(id).
- Source unique indexes sqlite_autoindex_files_1. Destination unique/primary indexes files_pkey.
- Destination indexes files_pkey, idx_files_group_id, idx_files_uploader_id. Check definitions against the catalog report before cutover.
- Binary columns none. File payloads reside in separate storage and require PG-6 verification.
- No additional cryptographic transformation identified.
- Verification PG-6 metadata, payload hashes and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## group_member_events

- Source `SQLite.group_member_events` → destination `xaciona.group_member_events` using PG-5.
- Columns and transformation input `id`, `group_id`, `user_id`, `username_snapshot`, `event_type`, `created_at`, `actor_user_id`, `actor_username_snapshot`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys actor_user_id → users.id; user_id → users.id; group_id → groups.id. Destination FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL.
- Source unique indexes none. Destination unique/primary indexes group_member_events_pkey.
- Destination indexes group_member_events_pkey, idx_group_member_events_group_created. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## groups

- Source `SQLite.groups` → destination `xaciona.groups` using PG-5.
- Columns and transformation input `id`, `name`, `kind`, `created_by`, `created_at`, `disappearing_seconds`, `bio`, `avatar_mime`, `avatar_blob`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys created_by → users.id. Destination FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL.
- Source unique indexes sqlite_autoindex_groups_1. Destination unique/primary indexes groups_name_key, groups_pkey.
- Destination indexes groups_name_key, groups_pkey. Check definitions against the catalog report before cutover.
- Binary columns avatar_blob. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## join_requests

- Source `SQLite.join_requests` → destination `xaciona.join_requests` using PG-4.3–4.6.
- Columns and transformation input `id`, `username`, `password_hash`, `display_name`, `bio`, `avatar_mime`, `avatar_blob`, `request_token_hash`, `status`, `denied_count`, `data_purged`, `created_at`, `updated_at`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys none. Destination none.
- Source unique indexes sqlite_autoindex_join_requests_2, sqlite_autoindex_join_requests_1. Destination unique/primary indexes join_requests_pkey, join_requests_request_token_hash_key, uq_join_requests_username_ci.
- Destination indexes idx_join_requests_status, join_requests_pkey, join_requests_request_token_hash_key, uq_join_requests_username_ci. Check definitions against the catalog report before cutover.
- Binary columns avatar_blob. Binary columns are copied as bytes.
- Preserve password hashes and TOTP ciphertext; verify with the original TOTP key.
- Verification PG-4 source/target digests and account checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## login_challenges

- Source `SQLite.login_challenges` → destination `xaciona.login_challenges` using PG-4.3–4.6.
- Columns and transformation input `token_hash`, `user_id`, `created_at`, `expires_at`, `attempts`.
- Source primary key `token_hash`. Migration ordering/key `token_hash`. Identifiers are preserved.
- Source foreign keys user_id → users.id. Destination FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_login_challenges_1. Destination unique/primary indexes login_challenges_pkey.
- Destination indexes login_challenges_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Preserve token hashes; never export raw tokens.
- Verification PG-4 source/target digests and account checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## members

- Source `SQLite.members` → destination `xaciona.members` using PG-5.
- Columns and transformation input `group_id`, `user_id`, `role`.
- Source primary key `group_id`, `user_id`. Migration ordering/key `group_id`, `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id; group_id → groups.id. Destination FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_members_1. Destination unique/primary indexes members_pkey.
- Destination indexes members_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## message_reactions

- Source `SQLite.message_reactions` → destination `xaciona.message_reactions` using PG-5.
- Columns and transformation input `message_id`, `user_id`, `emoji`, `created_at`.
- Source primary key `message_id`, `user_id`, `emoji`. Migration ordering/key `message_id`, `user_id`, `emoji`. Identifiers are preserved.
- Source foreign keys user_id → users.id; message_id → messages.id. Destination FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_message_reactions_1. Destination unique/primary indexes message_reactions_pkey.
- Destination indexes message_reactions_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## message_reports

- Source `SQLite.message_reports` → destination `xaciona.message_reports` using PG-5.
- Columns and transformation input `message_id`, `user_id`, `created_at`.
- Source primary key `message_id`, `user_id`. Migration ordering/key `message_id`, `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id; message_id → messages.id. Destination FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_message_reports_1. Destination unique/primary indexes message_reports_pkey.
- Destination indexes message_reports_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## message_stars

- Source `SQLite.message_stars` → destination `xaciona.message_stars` using PG-5.
- Columns and transformation input `message_id`, `user_id`, `created_at`.
- Source primary key `message_id`, `user_id`. Migration ordering/key `message_id`, `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id; message_id → messages.id. Destination FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_message_stars_1. Destination unique/primary indexes message_stars_pkey.
- Destination indexes message_stars_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## message_user_deletions

- Source `SQLite.message_user_deletions` → destination `xaciona.message_user_deletions` using PG-5.
- Columns and transformation input `message_id`, `user_id`, `deleted_at`.
- Source primary key `message_id`, `user_id`. Migration ordering/key `message_id`, `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id; message_id → messages.id. Destination FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_message_user_deletions_1. Destination unique/primary indexes message_user_deletions_pkey.
- Destination indexes message_user_deletions_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## message_user_hidden

- Source `SQLite.message_user_hidden` → destination `xaciona.message_user_hidden` using PG-5.
- Columns and transformation input `message_id`, `user_id`, `hidden_at`.
- Source primary key `message_id`, `user_id`. Migration ordering/key `message_id`, `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id; message_id → messages.id. Destination FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_message_user_hidden_1. Destination unique/primary indexes message_user_hidden_pkey.
- Destination indexes idx_message_user_hidden_user_message, message_user_hidden_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## messages

- Source `SQLite.messages` → destination `xaciona.messages` using PG-5.
- Columns and transformation input `id`, `group_id`, `user_id`, `body`, `file_id`, `created_at`, `expires_at`, `reply_to_id`, `forwarded_from_id`, `pinned_at`, `pinned_by_id`, `moderation_label`, `attachment_name`, `attachment_mime`, `deleted_by_user_id`, `deleted_for_everyone`, `attachment_deleted_by_user_id`, `attachment_deleted_by_username`, `attachment_deleted_at`, `attachment_deletion_source`, `message_deleted_at`, `message_deleted_by_user_id`, `message_deleted_by_username`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys message_deleted_by_user_id → users.id; deleted_by_user_id → users.id; pinned_by_id → users.id; reply_to_id → messages.id; attachment_deleted_by_user_id → users.id; file_id → files.id; user_id → users.id; group_id → groups.id. Destination FOREIGN KEY (attachment_deleted_by_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (deleted_by_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (file_id) REFERENCES files(id) ON DELETE SET NULL; FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (message_deleted_by_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (pinned_by_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (reply_to_id) REFERENCES messages(id) ON DELETE SET NULL; FOREIGN KEY (user_id) REFERENCES users(id).
- Source unique indexes none. Destination unique/primary indexes messages_pkey.
- Destination indexes idx_messages_group, messages_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-5 digests, foreign-key and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## poll_options

- Source `SQLite.poll_options` → destination `xaciona.poll_options` using PG-6.
- Columns and transformation input `id`, `poll_id`, `label`, `position`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys poll_id → polls.id. Destination FOREIGN KEY (poll_id) REFERENCES polls(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_poll_options_1. Destination unique/primary indexes poll_options_pkey, poll_options_poll_id_position_key.
- Destination indexes idx_poll_options_poll, poll_options_pkey, poll_options_poll_id_position_key. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-6 metadata, payload hashes and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## poll_votes

- Source `SQLite.poll_votes` → destination `xaciona.poll_votes` using PG-6.
- Columns and transformation input `poll_id`, `option_id`, `user_id`, `created_at`.
- Source primary key `option_id`, `user_id`. Migration ordering/key `poll_id`, `option_id`, `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id; option_id → poll_options.id; poll_id → polls.id. Destination FOREIGN KEY (option_id) REFERENCES poll_options(id) ON DELETE CASCADE; FOREIGN KEY (poll_id) REFERENCES polls(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_poll_votes_1. Destination unique/primary indexes poll_votes_pkey.
- Destination indexes idx_poll_votes_poll, idx_poll_votes_poll_user, poll_votes_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-6 metadata, payload hashes and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## polls

- Source `SQLite.polls` → destination `xaciona.polls` using PG-6.
- Columns and transformation input `id`, `message_id`, `question`, `allow_multiple`, `anonymous_vote`, `created_at`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys message_id → messages.id. Destination FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_polls_1. Destination unique/primary indexes polls_message_id_key, polls_pkey.
- Destination indexes polls_message_id_key, polls_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-6 metadata, payload hashes and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## privacy_exceptions

- Source `SQLite.privacy_exceptions` → destination `xaciona.privacy_exceptions` using PG-4.3–4.6.
- Columns and transformation input `user_id`, `setting`, `excluded_user_id`.
- Source primary key `user_id`, `setting`, `excluded_user_id`. Migration ordering/key `user_id`, `setting`, `excluded_user_id`. Identifiers are preserved.
- Source foreign keys excluded_user_id → users.id; user_id → users.id. Destination FOREIGN KEY (excluded_user_id) REFERENCES users(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_privacy_exceptions_1. Destination unique/primary indexes privacy_exceptions_pkey.
- Destination indexes privacy_exceptions_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-4 source/target digests and account checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## rate_limit_buckets

- Source `SQLite.rate_limit_buckets` → destination `xaciona.rate_limit_buckets` using PG-7.
- Columns and transformation input `scope`, `key_hash`, `tokens`, `updated_at`, `window_started_at`, `counter`, `consecutive_failures`, `blocked_until`, `penalty_level`.
- Source primary key `scope`, `key_hash`. Migration ordering/key `scope`, `key_hash`. Identifiers are preserved.
- Source foreign keys none. Destination none.
- Source unique indexes sqlite_autoindex_rate_limit_buckets_1. Destination unique/primary indexes rate_limit_buckets_pkey.
- Destination indexes idx_rate_limit_blocked, idx_rate_limit_updated, rate_limit_buckets_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify rate-limit key continuity and scoped markers.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_audit_alerts

- Source `SQLite.security_audit_alerts` → destination `xaciona.security_audit_alerts` using PG-7.
- Columns and transformation input `id`, `created_at`, `severity`, `title`, `event_id`, `status`, `acknowledged_at`, `acknowledged_by_user_id`, `details_json`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys acknowledged_by_user_id → users.id; event_id → security_audit_events.id. Destination FOREIGN KEY (acknowledged_by_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (event_id) REFERENCES security_audit_events(id) ON DELETE SET NULL.
- Source unique indexes none. Destination unique/primary indexes security_audit_alerts_pkey.
- Destination indexes idx_security_audit_alerts_status_created, security_audit_alerts_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify key markers and audit-chain continuity with the original audit key.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_audit_chain_state

- Source `SQLite.security_audit_chain_state` → destination `xaciona.security_audit_chain_state` using PG-7.
- Columns and transformation input `id`, `last_event_id`, `chain_head`, `state_mac`, `updated_at`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys none. Destination none.
- Source unique indexes none. Destination unique/primary indexes security_audit_chain_state_pkey.
- Destination indexes security_audit_chain_state_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify key markers and audit-chain continuity with the original audit key.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_audit_checkpoints

- Source `SQLite.security_audit_checkpoints` → destination `xaciona.security_audit_checkpoints` using PG-7.
- Columns and transformation input `id`, `created_at`, `kind`, `last_event_id`, `chain_head`, `legacy_digest`, `previous_checkpoint_hash`, `checkpoint_hash`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys none. Destination none.
- Source unique indexes none. Destination unique/primary indexes security_audit_checkpoints_pkey.
- Destination indexes idx_security_audit_checkpoints_created, security_audit_checkpoints_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify key markers and audit-chain continuity with the original audit key.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_audit_events

- Source `SQLite.security_audit_events` → destination `xaciona.security_audit_events` using PG-7.
- Columns and transformation input `id`, `created_at`, `actor_user_id`, `target_user_id`, `event_type`, `action_scope`, `result`, `source_hint`, `metadata_json`, `severity`, `correlation_id`, `session_fingerprint`, `resource_type`, `resource_id`, `reason_code`, `actor_username`, `target_username`, `actor_id_snapshot`, `target_id_snapshot`, `previous_hash`, `event_hash`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys target_user_id → users.id; actor_user_id → users.id. Destination FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL; FOREIGN KEY (target_user_id) REFERENCES users(id) ON DELETE SET NULL.
- Source unique indexes none. Destination unique/primary indexes security_audit_events_pkey.
- Destination indexes idx_security_audit_actor_created, idx_security_audit_created, idx_security_audit_severity_created, idx_security_audit_type_created, security_audit_events_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify key markers and audit-chain continuity with the original audit key.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_events

- Source `SQLite.security_events` → destination `xaciona.security_events` using PG-7.
- Columns and transformation input `id`, `created_at`, `scope`, `event_type`, `key_fingerprint`, `source_hint`, `retry_after`, `actor_user_id`, `metadata_json`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys actor_user_id → users.id. Destination FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL.
- Source unique indexes none. Destination unique/primary indexes security_events_pkey.
- Destination indexes idx_security_events_created, idx_security_events_scope_created, security_events_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_state

- Source `SQLite.security_state` → destination `xaciona.security_state` using PG-7.
- Columns and transformation input `key`, `value`, `updated_at`.
- Source primary key `key`. Migration ordering/key `key`. Identifiers are preserved.
- Source foreign keys none. Destination none.
- Source unique indexes sqlite_autoindex_security_state_1. Destination unique/primary indexes security_state_pkey.
- Destination indexes security_state_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify key markers and audit-chain continuity with the original audit key.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## security_verification_grants

- Source `SQLite.security_verification_grants` → destination `xaciona.security_verification_grants` using PG-7.
- Columns and transformation input `token_hash`, `user_id`, `session_id`, `action_scope`, `issued_at`, `expires_at`, `consumed_at`.
- Source primary key `token_hash`. Migration ordering/key `token_hash`. Identifiers are preserved.
- Source foreign keys user_id → users.id. Destination FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_security_verification_grants_1. Destination unique/primary indexes security_verification_grants_pkey.
- Destination indexes idx_security_grants_expiry, idx_security_grants_user_session, security_verification_grants_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Preserve token hashes; never export raw tokens.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## server_settings

- Source `SQLite.server_settings` → destination `xaciona.server_settings` using PG-7 scoped keys / PG-10 storage limit.
- Columns and transformation input `key`, `value`, `updated_at`, `updated_by_user_id`.
- Source primary key `key`. Migration ordering/key `key`. Identifiers are preserved.
- Source foreign keys updated_by_user_id → users.id. Destination FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE SET NULL.
- Source unique indexes sqlite_autoindex_server_settings_1. Destination unique/primary indexes server_settings_pkey.
- Destination indexes server_settings_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Verify rate-limit key continuity and scoped markers.
- Verification PG-10 conflict-safe copy and strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## sessions

- Source `SQLite.sessions` → destination `xaciona.sessions` using PG-4.3–4.6.
- Columns and transformation input `token_hash`, `user_id`, `created_at`, `expires_at`, `session_id`, `last_seen_at`, `user_agent`, `ip_address`, `csrf_token_hash`.
- Source primary key `token_hash`. Migration ordering/key `token_hash`. Identifiers are preserved.
- Source foreign keys user_id → users.id. Destination FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes idx_sessions_session_id, sqlite_autoindex_sessions_1. Destination unique/primary indexes sessions_pkey, idx_sessions_session_id.
- Destination indexes idx_sessions_expiry, idx_sessions_session_id, idx_sessions_user_expiry, sessions_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Preserve token hashes; never export raw tokens.
- Verification PG-4 source/target digests and account checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## totp_recovery_codes

- Source `SQLite.totp_recovery_codes` → destination `xaciona.totp_recovery_codes` using PG-7.
- Columns and transformation input `id`, `user_id`, `code_hash`, `created_at`, `used_at`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys user_id → users.id. Destination FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_totp_recovery_codes_1. Destination unique/primary indexes totp_recovery_codes_code_hash_key, totp_recovery_codes_pkey.
- Destination indexes idx_totp_recovery_user_used, totp_recovery_codes_code_hash_key, totp_recovery_codes_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- Preserve token hashes; never export raw tokens.
- Verification PG-7 security verification and PG-10 strict comparison, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## uploads

- Source `SQLite.uploads` → destination `xaciona.uploads` using PG-6.
- Columns and transformation input `id`, `user_id`, `group_id`, `name`, `size`, `received`, `created_at`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys group_id → groups.id; user_id → users.id. Destination FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE; FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes sqlite_autoindex_uploads_1. Destination unique/primary indexes uploads_pkey.
- Destination indexes idx_uploads_created, idx_uploads_user_created, uploads_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. File payloads reside in separate storage and require PG-6 verification.
- No additional cryptographic transformation identified.
- Verification PG-6 metadata, payload hashes and runtime checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## user_settings

- Source `SQLite.user_settings` → destination `xaciona.user_settings` using PG-4.3–4.6.
- Columns and transformation input `user_id`, `show_activity`, `avatar_visibility`, `about_visibility`, `activity_visibility`, `default_disappearing_seconds`.
- Source primary key `user_id`. Migration ordering/key `user_id`. Identifiers are preserved.
- Source foreign keys user_id → users.id. Destination FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE.
- Source unique indexes none. Destination unique/primary indexes user_settings_pkey.
- Destination indexes user_settings_pkey. Check definitions against the catalog report before cutover.
- Binary columns none. Binary columns are copied as bytes.
- No additional cryptographic transformation identified.
- Verification PG-4 source/target digests and account checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## users

- Source `SQLite.users` → destination `xaciona.users` using PG-4.2.
- Columns and transformation input `id`, `username`, `display_name`, `bio`, `avatar_mime`, `avatar_blob`, `password_hash`, `is_admin`, `is_active`, `created_at`, `username_updated_at`, `deactivated_until`, `totp_enabled`, `totp_secret_enc`, `totp_pending_secret_enc`, `totp_last_counter`.
- Source primary key `id`. Migration ordering/key `id`. Identifiers are preserved.
- Source foreign keys none. Destination none.
- Source unique indexes sqlite_autoindex_users_1. Destination unique/primary indexes users_pkey, uq_users_username_ci.
- Destination indexes uq_users_username_ci, users_pkey. Check definitions against the catalog report before cutover.
- Binary columns avatar_blob, totp_secret_enc, totp_pending_secret_enc. Binary columns are copied as bytes.
- Preserve password hashes and TOTP ciphertext; verify with the original TOTP key.
- Verification PG-4 source/target digests and account checks, plus PG-10 strict row comparison.
- Acceptance remains conditional on representative data and operator-approved evidence.

## xaciona_schema_migrations

- SQLite history is not copied. PostgreSQL maintains its own forward-only ledger, verified against its registry.
