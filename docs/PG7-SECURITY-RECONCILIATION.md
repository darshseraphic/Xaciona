# PG-7 security reconciliation

The live run compared every mapped field in primary-key order and checked duplicate keys. Binary values were compared internally. The sanitized report is `security-reconciliation.json` in the ignored WP-5 evidence directory.

| SQLite and PostgreSQL entity | Rows | Apply and verification |
|---|---:|---|
| `rate_limit_buckets` | 3 | PG-7.3, key and counters preserved |
| `security_events` | 1 | PG-7.3, telemetry preserved |
| `totp_recovery_codes` | 3 | PG-7.4, hashes and usage timestamps preserved |
| `security_verification_grants` | 3 | PG-7.4, expired and consumed records preserved |
| `security_audit_events` | 5 | PG-7.5, signed fields preserved |
| `security_audit_checkpoints` | 2 | PG-7.5, predecessor and signatures preserved |
| `security_audit_chain_state` | 1 | PG-7.5, head and MAC preserved |
| `security_audit_alerts` | 3 | PG-7.5, event and acknowledger references preserved |
| `security_state` | 2 | PG-7.2 marker bootstrap and PG-7.5 audit state |
| `server_settings` security keys | 2 | PG-7.2 key marker and PG-7.3 cleanup watermark |
| `users` TOTP fields | 3 | PG-4 user migration, ciphertext and counter preserved |

Each destination is `xaciona.<entity>` with the same name. The exact mapped security columns are defined in `SECURITY_TABLES` in `tools/database_migration/pg7_preflight.py`. The TOTP projection is `id, totp_enabled, totp_secret_enc, totp_pending_secret_enc, totp_last_counter`. The settings projection is `key, value, updated_at, updated_by_user_id` for the two security keys.

The existing [migration inventory](PG10-MIGRATION-ENGINE-AUDIT.md) records source and destination column, constraint and index definitions. The PG-7 apply tools insert only into empty or identical targets and preserve identifiers. PG-4 handles the user ciphertext. No re-encryption or hash replacement occurs. The five historical PG-6 payload exclusions remain documented and unchanged.
